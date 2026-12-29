"""显式启用的 K1 隔离联调。仅在正式闭环测试的临时数据库环境调用。"""
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time


def run_board_probe(host, root, context, manifest, *, family=False, share_question=False):
    import uvicorn
    from app.main import app
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host):
        raise ValueError("SSH 参数必须是已配置的主机别名")

    def ssh(*args, **kwargs):
        return subprocess.run(
            ["ssh", "-o", "BatchMode=yes", host, *args], check=True, **kwargs
        )

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Beside isolated test")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
            .sign(key, hashes.SHA256()))
    certfile, keyfile = root / "cert.pem", root / "key.pem"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=18767, ssl_certfile=str(certfile),
        ssl_keyfile=str(keyfile), log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    remote = None
    tunnel = None
    try:
        for _ in range(100):
            if server.started or not thread.is_alive():
                break
            time.sleep(0.1)
        if not server.started:
            raise RuntimeError("隔离 HTTPS 服务未启动，请检查 18767 端口")
        candidate = ssh("mktemp -d /tmp/beside-p0-XXXXXX", capture_output=True, text=True).stdout.strip()
        if not re.fullmatch(r"/tmp/beside-p0-[A-Za-z0-9]{6}", candidate):
            raise RuntimeError("板端临时目录不符合预期")
        remote = candidate
        tree = os.getenv("BESIDE_P0_SOURCE_TREE", "HEAD")
        if tree != "HEAD" and not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", tree):
            raise ValueError("测试源码须为 Git 树对象")
        # Windows 上测试替换环境变量后，空的 Git 配置值可能消失。
        # 本地归档不需要运行环境注入的 Git 配置。
        git_env = {k: v for k, v in os.environ.items()
                   if not re.fullmatch(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)", k)}
        archive = subprocess.check_output(["git", "archive", tree], env=git_env)
        ssh("tar -x -C " + remote, input=archive)
        subprocess.run(["scp", "-q", str(certfile), host + ":" + remote + "/cert.pem"], check=True)
        name = "family_prepare_probe.py" if family else "formal_closure_probe.py"
        probe = Path(__file__).parent / "hardware" / name
        ssh("cat > " + remote + "/probe.py", input=probe.read_bytes())
        scenario = probe.with_name("reading_scenario.py")
        ssh("cat > " + remote + "/reading_scenario.py", input=scenario.read_bytes())
        tunnel = subprocess.Popen(
            ["ssh", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-N",
             "-R", "127.0.0.1:18767:127.0.0.1:18767", host],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        if tunnel.poll() is not None:
            raise RuntimeError("SSH 回环转发失败")
        try:
            result = ssh(
                "cd " + remote + " && SSL_CERT_FILE=" + remote +
                "/cert.pem python3 -B probe.py --isolated-test",
                input=json.dumps({"token": context["token"], "scope": context["binding_id"],
                                  "voice": manifest["narrationId"], "share_question": share_question}),
                capture_output=True, text=True, encoding="utf-8", timeout=90)
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or "").replace(context["token"], "[redacted]")
            raise RuntimeError("板端探针失败：" + detail) from None
        print(result.stdout, end="")
    finally:
        if tunnel is not None:
            tunnel.terminate()
            tunnel.wait(timeout=5)
        server.should_exit = True
        thread.join(timeout=5)
        if remote is not None:
            ssh("rm -rf -- " + remote)
