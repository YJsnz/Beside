"""Device-side pairing. Only a fresh local input event may confirm a claim."""

import argparse
import json
import os
from pathlib import Path
import re
import select
import stat
import struct
import subprocess
import tempfile
import time

from .sync import https_client as https


def _private_file(path):
    path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "r", encoding="utf-8") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and
                (info.st_uid != os.getuid() or info.st_mode & 0o077)):
            raise ValueError("credential file must be private")
        return f.read(4097)


def load_credential(path):
    raw = _private_file(path)
    if len(raw) > 4096:
        raise ValueError("invalid credential")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"binding_id", "device_token"}:
        raise ValueError("invalid credential")
    if not all(isinstance(v, str) and 1 <= len(v) <= 256 and v.isascii()
               and v.isprintable() and not any(c.isspace() for c in v) for v in data.values()):
        raise ValueError("invalid credential")
    return data


def save_credential(path, binding_id, token):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        info = path.parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("credential directory must be private")
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"binding_id": binding_id, "device_token": token}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class PairingClient:
    def __init__(self, url, factory_token, *, transport=None):
        self.http = https.ReadingHttpsClient(url, lambda: factory_token, transport=transport)

    def _post(self, path, payload):
        self.http.endpoint_url = self.http.endpoint_url.split("/v1/", 1)[0] + path
        headers = {"Authorization": "Bearer " + self.http._obtain_token(),
                   "Content-Type": "application/json", "Accept": "application/json"}
        raw = self.http._send(headers, json.dumps(payload).encode("utf-8"), allowed_status=(200, 201))
        return json.loads(raw.decode("utf-8"), object_pairs_hook=https._unique_object)

    def start(self):
        result = self._post("/v1/pairings", {})
        if (not isinstance(result, dict) or not isinstance(result.get("code"), str)
                or len(result["code"]) != 8 or not result["code"].isascii() or not result["code"].isdigit()
                or not all(isinstance(result.get(k), str) and result[k] for k in
                           ("challenge_id", "confirmation_token", "expires_at"))
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", result["challenge_id"])):
            raise ValueError("invalid pairing response")
        return result

    def confirm(self, challenge, local_confirm, credential_path):
        # A caller must supply the local hardware confirmation. Network claim alone is insufficient.
        if local_confirm() is not True:
            return False
        result = self._post("/v1/pairings/" + challenge["challenge_id"] + "/confirm",
                            {"confirmation_token": challenge["confirmation_token"]})
        if (not isinstance(result, dict) or result.get("challenge_id") != challenge["challenge_id"]
                or not all(isinstance(result.get(k), str) and result[k] for k in ("binding_id", "device_token"))):
            raise ValueError("invalid confirmation response")
        save_credential(credential_path, result["binding_id"], result["device_token"])
        return True


def wait_for_key(path, key_code, timeout):
    """Read Linux input events and accept only a new EV_KEY press of the configured key."""
    event = struct.Struct("llHHi")
    deadline = time.monotonic() + timeout
    with open(path, "rb", buffering=0) as f:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([f], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            raw = f.read(event.size)
            if len(raw) != event.size:
                raise OSError("input device disconnected")
            _, _, kind, code, value = event.unpack(raw)
            if kind == 1 and code == key_code and value == 1:
                return True
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--device-id", required=True, help="public device identifier")
    parser.add_argument("--factory-token-file", required=True, type=Path)
    parser.add_argument("--credential-file", required=True, type=Path)
    parser.add_argument("--input-device", required=True, help="Linux input event device")
    parser.add_argument("--key-code", required=True, type=int)
    parser.add_argument("--digits-dir", type=Path, help="directory containing 0.wav through 9.wav")
    parser.add_argument("--audio-device", help="ALSA playback device for spoken digits")
    parser.add_argument("--console", action="store_true", help="explicitly display the code for bench testing")
    args = parser.parse_args(argv)
    if not args.digits_dir and not args.console:
        parser.error("provide --digits-dir or --console")
    try:
        if args.credential_file.exists():
            raise ValueError("existing credential requires authorized cleanup")
        factory = _private_file(args.factory_token_file).strip()
        if not factory or len(factory) > 4096:
            raise ValueError("invalid factory credential")
        client = PairingClient(args.api_url, factory)
        challenge = client.start()
        print("设备编号：" + args.device_id, flush=True)
        if args.console:
            print("配对码：" + challenge["code"], flush=True)
        if args.digits_dir:
            for digit in challenge["code"]:
                command = ["aplay", "-q"]
                if args.audio_device:
                    command += ["-D", args.audio_device]
                subprocess.run(command + [str(args.digits_dir / (digit + ".wav"))],
                               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("家长认领后，请按设备确认键。", flush=True)
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            if not wait_for_key(args.input_device, args.key_code, max(0, deadline - time.monotonic())):
                break
            # Retry a lost confirmation response with the same private challenge.
            for attempt in range(3):
                try:
                    if client.confirm(challenge, lambda: True, args.credential_file):
                        print("设备绑定成功，凭据已安全保存。", flush=True)
                        return 0
                except https.HttpStatusError as error:
                    if error.status_code == 409:
                        print("尚未认领或配对已失效，请确认家长端状态后重新按键。", flush=True)
                        break
                    if error.status_code != 503 or attempt == 2:
                        raise
                except https.NetworkError:
                    if attempt == 2:
                        raise
                time.sleep(1)
        print("配对已超时。", flush=True)
        return 1
    except (OSError, ValueError, https.ReadingSyncError, subprocess.SubprocessError):
        print("配对失败，请检查网络、认领状态和本机输入设备后重试。", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
