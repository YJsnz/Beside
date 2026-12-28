"""Run the actual K1 reading check and send only bounded demonstration facts."""

import argparse
from contextlib import closing
import datetime
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, url, token):
        if not token or "\r" in token or "\n" in token:
            raise ValueError("device token is required")
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError("invalid device service URL")
        if parsed.scheme == "http":
            try:
                loopback = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                loopback = parsed.hostname.lower() == "localhost"
            if not loopback:
                raise ValueError("plain HTTP requires a loopback address")
        self.url, self.token = url.rstrip("/"), token
        # Do not forward credentials to a proxy or a redirect target.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": "Bearer " + self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.url + path, data=data, headers=headers)
        with self.opener.open(request, timeout=2) as response:
            return json.load(response)


class Outbox:
    """Persist events before sending. Retry in order with stable IDs."""

    def __init__(self, path, client, task):
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS outbox(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL, body TEXT NOT NULL)""")
        self.db.commit()
        self.client, self.task = client, task

    def close(self):
        self.db.close()

    def report(self, kind, seconds):
        if kind not in ("open", "progress", "question", "end"):
            raise ValueError("invalid event kind")
        body = dict(taskId=self.task, eventId=uuid.uuid4().hex, type=kind,
                    seconds=seconds, day=datetime.date.today().weekday())
        with self.db:
            self.db.execute("INSERT INTO outbox(task,body) VALUES (?,?)",
                            (self.task, json.dumps(body)))
        self.flush()

    def flush(self):
        rows = self.db.execute("SELECT seq,body FROM outbox WHERE task=? ORDER BY seq",
                               (self.task,)).fetchall()
        for seq, body in rows:
            try:
                self.client.request("/demo/device-event", json.loads(body))
            except urllib.error.HTTPError:
                # Rejected events need operator attention. Never silently discard them.
                raise
            except (OSError, urllib.error.URLError):
                return False
            with self.db:
                self.db.execute("DELETE FROM outbox WHERE seq=?", (seq,))
        return True


def require_task(state):
    if not (state.get("hardware") is True and state.get("phase") == "assigned"
            and state.get("book") == "池塘纸船" and state.get("version") == "童话版"
            and state.get("taskId")):
        raise ValueError("需要硬件模式下已发布的池塘纸船童话版任务")
    return state["taskId"]


class Heartbeat:
    """Refresh online status while waiting for NFC or speech."""

    def __init__(self, client):
        self.client = client
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stop.wait(5):
            try:
                self.client.request("/demo/state")
            except (OSError, urllib.error.URLError):
                pass

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="enable real NFC and audio")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--outbox", default="beside-device-outbox.sqlite3")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--prepared-pack", type=Path, help="local reviewed child-voice pond pack")
    parser.add_argument("--device", default="plughw:CARD=Device,DEV=0")
    parser.add_argument("--monitor-floor", type=float, default=650)
    parser.add_argument("--monitor-multiplier", type=float, default=2.5)
    parser.add_argument("--flush-task", help="retry an existing task without opening hardware")
    args = parser.parse_args()
    if not args.run and not args.flush_task:
        parser.error("--run or --flush-task is required")
    if args.run and (not args.model or args.flush_task):
        parser.error("--run requires --model and cannot be combined with --flush-task")
    if args.prepared_pack and (not args.run or not args.prepared_pack.is_file()):
        parser.error("--prepared-pack requires --run and an existing local pack")
    if args.monitor_floor <= 0 or args.monitor_multiplier <= 0:
        parser.error("monitor thresholds must be positive")
    client = Client(args.url, os.environ.get("BESIDE_DEMO_DEVICE_TOKEN"))
    task = args.flush_task or require_task(client.request("/demo/state"))
    with closing(Outbox(args.outbox, client, task)) as outbox:
        if not outbox.flush():
            raise RuntimeError("网络不可用，请稍后重试")
        if args.flush_task:
            return
        from lab.voice.full_reading_check import run
        # The return value contains local transcripts. Never print or transmit it.
        with Heartbeat(client):
            run(args.model, args.device, story="child" if args.prepared_pack else "pond",
                prepared_pack=args.prepared_pack,
                monitor_options={"floor": args.monitor_floor, "multiplier": args.monitor_multiplier},
                event_callback=outbox.report)
        if not outbox.flush():
            raise RuntimeError("事件仍在本地队列，请稍后重试")


if __name__ == "__main__":
    main()
