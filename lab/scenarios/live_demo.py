"""Run an isolated parent/teacher/K1 demonstration on loopback interfaces."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "software/server"), str(ROOT / "tests")]

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import uvicorn

from content.storypack.compiler.build_sample import build_sample
from app.auth.passwords import hash_password
from app.ai.reader_qa.reviewed_knowledge import publish_reviewed_knowledge
from app.main import app
from app.devices.credentials import issue_device_credential
from datetime import datetime, timedelta, timezone


def verify_k1(host):
    """Check the configured SSH alias before transferring a test archive."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host):
        raise ValueError("K1 参数必须是 SSH 主机别名")
    result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        host, "cat /proc/device-tree/model"], capture_output=True, check=True, timeout=15)
    model = result.stdout.decode("utf8", errors="replace").strip("\x00 \n")
    if "RK3568" not in model or "K1Mini" not in model.replace(" ", ""):
        raise ValueError("SSH 主机型号不是 KICKPI K1 Mini")


def seed(conn, root, password):
    """Create synthetic identities and a published sample in a fresh schema."""
    archive = root / "sample.zip"
    build_sample(output_path=archive)
    assets = root / "assets"
    assets.mkdir()
    with zipfile.ZipFile(archive) as z:
        raw = z.read("manifest.json")
        manifest = json.loads(raw)
        for asset in manifest["assets"]:
            (assets / asset["sha256"]).write_bytes(z.read(asset["path"]))
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    digest = hashlib.sha256(raw).hexdigest()
    conn.execute("""INSERT INTO story_packs(id,book_id,edition_id,revision,manifest_key)
        VALUES ('demo-pack',%s,%s,%s,%s)""",
        (manifest["bookId"], manifest["editionId"], manifest["packRevision"], digest))
    conn.execute("""INSERT INTO story_pack_publications
        (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
        VALUES ('demo-pack',%s,%s,'public','synthetic-demo',now()+interval '1 day')""", (raw, digest))
    first = manifest["segments"][0]
    publish_reviewed_knowledge(conn, entry_id="demo-knowledge", pack_id="demo-pack",
        segment_id=first["segmentId"], segment_text=first["text"], quote="水面上",
        answer="纸船落在水面上。", questions=["纸船落在哪里"], review_reference="synthetic-demo")
    second = manifest["segments"][1]
    publish_reviewed_knowledge(conn, entry_id="demo-knowledge-second", pack_id="demo-pack",
        segment_id=second["segmentId"], segment_text=second["text"], quote="荷叶旁边",
        answer=second["text"], questions=["纸船漂向哪里", "纸船飘向哪里"], review_reference="synthetic-demo")
    pw = hash_password(password)
    for role in ("parent", "teacher"):
        conn.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (role, "demo-" + role))
        conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (role, role, pw.salt, pw.password_digest))
    conn.execute("INSERT INTO families(id,label) VALUES ('family','演示家庭')")
    conn.execute("INSERT INTO children(id,family_id,nickname) VALUES ('child','family','演示孩子')")
    conn.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('member','family','parent')")
    conn.execute("INSERT INTO child_access VALUES ('member','child','family','guardian')")
    conn.execute("INSERT INTO classrooms(id,name) VALUES ('class','纸船演示班')")
    conn.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','teacher','class','lead')")
    conn.execute("INSERT INTO enrollments VALUES ('enrollment','child','class','active')")
    for purpose in ("task_feedback", "question_text"):
        conn.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
            VALUES (%s,'enrollment','child','class',%s,'parent')""", ("grant-" + purpose, purpose))
    conn.execute("INSERT INTO devices(id,bootstrap_ref,state) VALUES ('device','demo-factory','ready')")
    conn.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('binding','device','family')")
    conn.execute("""INSERT INTO device_profiles(id,binding_id,child_id,family_id)
        VALUES ('profile','binding','child','family')""")
    token = issue_device_credential(conn, "device", "binding",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=2))
    return {"token": token, "binding_id": "binding", "child_id": "child"}, manifest, assets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--k1", help="已核实的 SSH 主机别名，启用 K1 阅读探针")
    args = parser.parse_args()
    base = os.environ.get("BESIDE_TEST_DATABASE_URL", "")
    options = conninfo_to_dict(base) if base else {}
    if options.get("host") not in ("127.0.0.1", "localhost", "::1"):
        parser.error("BESIDE_TEST_DATABASE_URL 必须指向本机隔离 PostgreSQL")
    schema = "beside_demo_" + uuid.uuid4().hex
    password = secrets.token_urlsafe(15)
    with TemporaryDirectory(prefix="beside-live-demo-") as directory, psycopg.connect(base, autocommit=True) as admin:
        root = Path(directory)
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        server = None
        thread = None
        try:
            admin.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            for migration in sorted((ROOT / "software/server/db").glob("*.sql")):
                admin.execute(migration.read_text(encoding="utf8"), prepare=False)
            context, manifest, assets = seed(admin, root, password)
            os.environ["DATABASE_URL"] = make_conninfo(base, options="-csearch_path=" + schema)
            os.environ["BESIDE_ASSET_STORE"] = str(assets)
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=18766,
                log_level="error", access_log=False))
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            for _ in range(100):
                if server.started or not thread.is_alive():
                    break
                time.sleep(0.1)
            if not server.started:
                raise RuntimeError("演示服务未启动，请检查 18766 端口")
            print("服务已启动，鸿蒙地址 http://127.0.0.1:8000（需 hdc 反向转发至 18766）", flush=True)
            print("家长 demo-parent，教师 demo-teacher，临时密码 " + password, flush=True)
            print("教师发布任务后输入 read 运行 K1 模拟外设阅读，status 查看统计，quit 退出。", flush=True)
            while True:
                try:
                    command = input("> ").strip().lower()
                except EOFError:
                    break
                if command == "quit":
                    break
                if command == "read":
                    if not args.k1:
                        print("启动时需指定 --k1。", flush=True)
                        continue
                    if not admin.execute("SELECT 1 FROM assignments WHERE status IN ('pending','reading') LIMIT 1").fetchone():
                        print("请先在教师端发布尚未完成的任务。每轮演示仅运行一次 read。", flush=True)
                        continue
                    from p0_board_transport import run_board_probe
                    try:
                        verify_k1(args.k1)
                        run_board_probe(args.k1, root, context, manifest, share_question=True)
                        result = admin.execute("""SELECT
                            (SELECT count(*) FROM assignments WHERE status='completed'),
                            (SELECT count(*) FROM question_teacher_deliveries)""").fetchone()
                        print("已完成分配、获准教师问题", result, flush=True)
                    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
                        print("K1 探针失败：" + str(exc).replace(context["token"], "[redacted]"), flush=True)
                elif command == "status":
                    print("任务、阅读会话、问题数量", admin.execute("""SELECT
                        (SELECT count(*) FROM tasks), (SELECT count(*) FROM reading_sessions),
                        (SELECT count(*) FROM question_requests)""").fetchone(), flush=True)
        finally:
            if server is not None:
                server.should_exit = True
            if thread is not None:
                thread.join(timeout=10)
            if admin.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                admin.execute("ROLLBACK")
            admin.execute("SET search_path TO public")
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


if __name__ == "__main__":
    main()
