"""APP-03 isolated demonstration HTTP service. Never accepts audio or text."""

import argparse
import datetime
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import uuid

BOOKS = ("池塘纸船", "月亮晚安", "好饿的毛毛虫")
VERSIONS = ("童话版", "科普版", "互动版")
ROLES = ("parent", "teacher", "device")


class Rejected(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def tokens_from_environment():
    tokens = {role: os.environ.get("BESIDE_DEMO_" + role.upper() + "_TOKEN")
              or secrets.token_urlsafe(32) for role in ROLES}
    if len(set(tokens.values())) != len(ROLES):
        raise ValueError("role tokens must be distinct")
    return tokens


class DemoStore:
    """SQLite transactions serialize actions and deduplicate device events."""

    def __init__(self, path=":memory:", hardware=False, clock=time.time):
        self.hardware = hardware
        self.clock = clock
        self.last_device_seen = None
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, state TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS current_task(id TEXT PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS events(
            task TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY(task, id));
          CREATE TABLE IF NOT EXISTS starts(task TEXT PRIMARY KEY, timestamp REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS daily(date TEXT PRIMARY KEY, seconds INTEGER NOT NULL);
        """)

    def close(self):
        with self.lock:
            self.db.close()

    def _current(self):
        row = self.db.execute(
            "SELECT state FROM tasks JOIN current_task ON tasks.id=current_task.id"
        ).fetchone()
        if row:
            return json.loads(row[0])
        return dict(online=True, book=BOOKS[0], phase="idle", seconds=0, questions=0,
                    events=[], days=[0]*7, completed=0, total=1, version=VERSIONS[0],
                    taskId="", hardware=self.hardware)

    def state(self):
        with self.lock, self.db:
            state = self._current()
            self._advance(state)
            return self._visible(state)

    def _visible(self, state):
        state["hardware"] = self.hardware
        state["online"] = (not self.hardware or
                           (self.last_device_seen is not None
                            and self.clock() - self.last_device_seen < 15))
        today = datetime.datetime.fromtimestamp(self.clock()).date()
        monday = today - datetime.timedelta(days=today.weekday())
        state["days"] = [0] * 7
        for day, seconds in self.db.execute("SELECT date,seconds FROM daily"):
            offset = (datetime.date.fromisoformat(day) - monday).days
            if 0 <= offset < 7:
                state["days"][offset] = seconds
        return state

    def _credit(self, date, seconds):
        if seconds:
            self.db.execute("""INSERT INTO daily VALUES (?,?)
                ON CONFLICT(date) DO UPDATE SET seconds=seconds+excluded.seconds""",
                            (date.isoformat(), seconds))

    def device_seen(self):
        with self.lock:
            self.last_device_seen = self.clock()

    def _advance(self, state):
        if self.hardware or state["phase"] != "reading":
            return
        row = self.db.execute("SELECT timestamp FROM starts WHERE task=?",
                              (state["taskId"],)).fetchone()
        if not row:
            return
        start = row[0]
        end = max(start, self.clock())
        total = max(state["seconds"], int(end - start))
        cursor = start + state["seconds"]
        limit = start + total
        while cursor < limit:
            date = datetime.datetime.fromtimestamp(cursor).date()
            boundary = datetime.datetime.combine(date + datetime.timedelta(days=1),
                                                 datetime.time()).timestamp()
            stop = min(limit, boundary)
            self._credit(date, round(stop - start) - round(cursor - start))
            cursor = stop
        state["seconds"] = total
        self._save(state)

    def _save(self, state):
        self.db.execute("INSERT OR REPLACE INTO tasks VALUES (?,?)",
                        (state["taskId"], json.dumps(state, ensure_ascii=False)))

    @staticmethod
    def _event(state, message):
        state["events"] = [message, *state["events"]][:30]

    @staticmethod
    def _task(state, task):
        if not task or task != state["taskId"]:
            raise Rejected(409, "任务已变化，请刷新")

    def action(self, role, body):
        if not isinstance(body, dict) or set(body) != {"action", "value", "taskId"}:
            raise Rejected(400, "动作格式错误")
        action, value, task = (body[k] for k in ("action", "value", "taskId"))
        if not all(isinstance(x, str) for x in (action, value, task)):
            raise Rejected(400, "动作格式错误")
        allowed = {"teacher": {"publish"},
                   "parent": {"version", "scan", "qa", "finish"}}
        if action not in allowed.get(role, set()):
            raise Rejected(403, "角色无权执行此动作")
        with self.lock, self.db:
            state = self._current()
            self._advance(state)
            if action == "publish":
                if value not in BOOKS or (self.hardware and value != BOOKS[0]):
                    raise Rejected(400, "绘本未审核或当前模式不支持")
                if task != state["taskId"]:
                    raise Rejected(409, "任务已变化，请刷新")
                state = dict(online=True, book=value, phase="assigned", seconds=0,
                             questions=0, events=[], days=[0]*7, completed=0, total=1,
                             version=VERSIONS[0], taskId=uuid.uuid4().hex,
                             hardware=self.hardware)
                self._event(state, "教师已发布任务")
                self.db.execute("DELETE FROM current_task")
                self.db.execute("INSERT INTO current_task VALUES (?)", (state["taskId"],))
            else:
                self._task(state, task)
                if action == "version":
                    phases = ("assigned",) if self.hardware else ("assigned", "reading")
                    if state["phase"] not in phases or value not in VERSIONS:
                        raise Rejected(409, "当前无法更改版本")
                    if self.hardware and value != VERSIONS[0]:
                        raise Rejected(409, "硬件仅支持童话版")
                    state["version"] = value
                    self._event(state, "家长选择" + value)
                else:
                    if self.hardware:
                        raise Rejected(403, "硬件事件须由设备报告")
                    if value:
                        raise Rejected(400, "模拟动作不接受附加内容")
                    required = "assigned" if action == "scan" else "reading"
                    if state["phase"] != required:
                        raise Rejected(409, "当前阶段无法执行此动作")
                    if action == "scan":
                        state["phase"] = "reading"
                        self.db.execute("INSERT OR REPLACE INTO starts VALUES (?,?)",
                                        (task, self.clock()))
                        self._event(state, "设备已扫码开读（模拟）")
                    elif action == "qa":
                        state["questions"] += 1
                        self._event(state, "设备完成问答（模拟）")
                    else:
                        state["phase"], state["completed"] = "finished", 1
                        self._event(state, "设备完成阅读（模拟）")
            self._visible(state)
            self._save(state)
            return state

    def device_event(self, role, body):
        if role != "device" or not self.hardware:
            raise Rejected(403, "仅硬件模式设备可报告事件")
        keys = {"taskId", "eventId", "type", "seconds", "day"}
        if not isinstance(body, dict) or set(body) != keys:
            raise Rejected(400, "事件格式错误")
        task, event, kind, seconds, day = (body[k] for k in
                                           ("taskId", "eventId", "type", "seconds", "day"))
        if (not all(isinstance(x, str) and len(x) == 32
                    and all(c in "0123456789abcdef" for c in x) for x in (task, event))
                or not isinstance(kind, str)
                or kind not in ("open", "progress", "question", "end")
                or type(seconds) is not int or not 0 <= seconds <= 86400
                or type(day) is not int or not 0 <= day <= 6):
            raise Rejected(400, "事件字段错误")
        encoded = json.dumps(body, sort_keys=True)
        with self.lock, self.db:
            self.last_device_seen = self.clock()
            state = self._current()
            self._task(state, task)
            previous = self.db.execute("SELECT body FROM events WHERE task=? AND id=?",
                                       (task, event)).fetchone()
            if previous:
                if previous[0] != encoded:
                    raise Rejected(409, "事件编号冲突")
                return self._visible(state)
            if kind == "open":
                if state["phase"] != "assigned" or seconds != 0:
                    raise Rejected(409, "不能重复开读")
                state["phase"] = "reading"
                message = "设备已刷卡开读"
            else:
                if state["phase"] != "reading" or seconds < state["seconds"]:
                    raise Rejected(409, "事件阶段或进度无效")
                delta = seconds - state["seconds"]
                today = datetime.datetime.fromtimestamp(self.clock()).date()
                date = today - datetime.timedelta(days=today.weekday()) + datetime.timedelta(days=day)
                self._credit(date, delta)
                state["seconds"] = seconds
                if kind == "question":
                    state["questions"] += 1
                if kind == "end":
                    state["phase"], state["completed"] = "finished", 1
                message = {"progress": "设备更新阅读进度", "question": "设备完成问答",
                           "end": "设备完成阅读"}[kind]
            self._event(state, message)
            self.db.execute("INSERT INTO events VALUES (?,?,?)", (task, event, encoded))
            self._visible(state)
            self._save(state)
            return state


def make_server(store, tokens, host="127.0.0.1", port=8765):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, body):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def role(self):
            auth = self.headers.get("Authorization", "")
            for role, token in tokens.items():
                if hmac.compare_digest(auth.encode(), ("Bearer " + token).encode()):
                    return role
            raise Rejected(401, "需要有效凭据")

        def do_GET(self):
            try:
                role = self.role()
                if self.path != "/demo/state":
                    raise Rejected(404, "接口不存在")
                if role == "device":
                    store.device_seen()
                self.respond(200, store.state())
            except Rejected as exc:
                self.respond(exc.status, {"error": str(exc)})

        def do_POST(self):
            try:
                role = self.role()
                if self.path not in ("/demo/action", "/demo/device-event"):
                    raise Rejected(404, "接口不存在")
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 4096:
                        raise ValueError()
                    body = json.loads(self.rfile.read(size))
                except (ValueError, UnicodeError):
                    raise Rejected(400, "请求格式错误")
                result = (store.action(role, body) if self.path == "/demo/action"
                          else store.device_event(role, body))
                self.respond(200, result)
            except Rejected as exc:
                self.respond(exc.status, {"error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database", default="beside-demo.sqlite3")
    parser.add_argument("--hardware", action="store_true")
    args = parser.parse_args()
    tokens = tokens_from_environment()
    store = DemoStore(args.database, args.hardware)
    server = make_server(store, tokens, port=args.port)
    print(f"Listening on http://127.0.0.1:{server.server_port}", file=sys.stderr)
    for role in ROLES:
        if not os.environ.get("BESIDE_DEMO_" + role.upper() + "_TOKEN"):
            print(f"{role} token: {tokens[role]}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


if __name__ == "__main__":
    main()
