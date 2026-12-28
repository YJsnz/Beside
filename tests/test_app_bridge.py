"""APP-03 isolated bridge and K1 event transport regression tests."""

import datetime
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from lab.apps.bridge.k1_adapter import Client, Outbox, require_task
from lab.apps.bridge.service import DemoStore, Rejected, make_server, tokens_from_environment


def action(store, role, name, value="", task=""):
    return store.action(role, dict(action=name, value=value, taskId=task))


def event(task, kind, seconds=0, day=0):
    return dict(taskId=task, eventId=uuid.uuid4().hex, type=kind, seconds=seconds, day=day)


class BridgeTests(unittest.TestCase):
    def store(self, **kwargs):
        store = DemoStore(**kwargs)
        self.addCleanup(store.close)
        return store

    def reject(self, status, call, *args):
        with self.assertRaises(Rejected) as caught:
            call(*args)
        self.assertEqual(caught.exception.status, status)

    def test_roles_publication_and_task_isolation(self):
        store = self.store()
        self.reject(403, action, store, "parent", "publish", "池塘纸船")
        self.reject(403, action, store, "teacher", "scan")
        self.reject(400, action, store, "teacher", "publish", "大象巴巴")
        first = action(store, "teacher", "publish", "池塘纸船")
        task = first["taskId"]
        self.assertEqual(first["phase"], "assigned")
        self.assertEqual(action(store, "parent", "version", "互动版", task)["version"], "互动版")
        self.assertEqual(action(store, "parent", "scan", task=task)["phase"], "reading")
        self.assertEqual(action(store, "parent", "version", "童话版", task)["version"], "童话版")
        self.assertEqual(action(store, "parent", "qa", task=task)["questions"], 1)
        self.assertEqual(action(store, "parent", "finish", task=task)["completed"], 1)
        second = action(store, "teacher", "publish", "月亮晚安", task)
        self.assertNotEqual(second["taskId"], task)
        self.assertEqual(second["questions"], 0)
        self.reject(409, action, store, "parent", "scan", "", task)
        self.reject(409, action, store, "teacher", "publish", "池塘纸船", task)

    def test_simulated_time_uses_local_days_and_freezes(self):
        start = datetime.datetime(2026, 12, 21, 23, 59, 58).timestamp()
        clock = [start]
        store = self.store(clock=lambda: clock[0])
        task = action(store, "teacher", "publish", "池塘纸船")["taskId"]
        action(store, "parent", "scan", task=task)
        clock[0] += 7
        state = store.state()
        self.assertEqual(state["seconds"], 7)
        self.assertEqual(state["days"][:2], [2, 5])
        action(store, "parent", "finish", task=task)
        clock[0] += 100
        self.assertEqual(store.state()["seconds"], 7)
        next_task = action(store, "teacher", "publish", "月亮晚安", task)["taskId"]
        action(store, "parent", "scan", task=next_task)
        clock[0] += 4
        state = action(store, "parent", "finish", task=next_task)
        self.assertEqual(state["seconds"], 4)
        self.assertEqual(state["days"][:2], [2, 9])

    def test_hardware_idempotency_order_and_privacy(self):
        clock = [100.0]
        store = self.store(hardware=True, clock=lambda: clock[0])
        self.assertFalse(store.state()["online"])
        self.reject(400, action, store, "teacher", "publish", "月亮晚安")
        task = action(store, "teacher", "publish", "池塘纸船")["taskId"]
        self.reject(403, action, store, "parent", "scan", "", task)
        self.reject(409, action, store, "parent", "version", "互动版", task)
        self.assertEqual(require_task(store.state()), task)
        store.device_seen()
        self.assertTrue(store.state()["online"])
        clock[0] += 16
        self.assertFalse(store.state()["online"])
        opened = event(task, "open")
        self.reject(403, store.device_event, "parent", opened)
        self.reject(409, store.device_event, "device", event(task, "end"))
        store.device_event("device", opened)
        self.reject(409, action, store, "parent", "version", "童话版", task)
        progress = event(task, "progress", 12, 2)
        store.device_event("device", progress)
        question = event(task, "question", 12, 2)
        store.device_event("device", question)
        self.assertEqual(store.device_event("device", question)["questions"], 1)
        self.reject(409, store.device_event, "device", dict(question, seconds=13))
        self.reject(400, store.device_event, "device", dict(question, transcript="private"))
        self.reject(400, store.device_event, "device", dict(question, eventId="private"))
        self.reject(409, store.device_event, "device", event(task, "progress", 11))
        end = event(task, "end", 15, 2)
        result = store.device_event("device", end)
        self.assertEqual((result["phase"], result["seconds"], result["days"][2]), ("finished", 15, 15))
        self.assertEqual(store.device_event("device", end)["completed"], 1)
        self.reject(409, store.device_event, "device", event(task, "question", 15))
        action(store, "teacher", "publish", "池塘纸船", task)
        self.reject(409, store.device_event, "device", end)

    def test_http_auth_and_outbox_lost_response(self):
        store = self.store(hardware=True)
        tokens = {role: role + "-test" for role in ("parent", "teacher", "device")}
        server = make_server(store, tokens, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = "http://127.0.0.1:" + str(server.server_port)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(url + "/demo/state")
            self.assertEqual(caught.exception.code, 401)
            caught.exception.close()
            teacher = Client(url, tokens["teacher"])
            state = teacher.request("/demo/action", dict(action="publish", value="池塘纸船", taskId=""))
            client = Client(url, tokens["device"])

            class LostResponse:
                def request(self, path, body):
                    client.request(path, body)
                    raise OSError("response lost")

            with tempfile.TemporaryDirectory() as directory:
                path = str(Path(directory) / "outbox.sqlite3")
                outbox = Outbox(path, LostResponse(), state["taskId"])
                outbox.report("open", 0)
                outbox.close()
                outbox = Outbox(path, client, state["taskId"])
                try:
                    self.assertTrue(outbox.flush())
                    outbox.report("question", 3)
                    outbox.report("end", 5)
                finally:
                    outbox.close()
            self.assertEqual(client.request("/demo/state")["questions"], 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_tokens_must_be_distinct(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {"BESIDE_DEMO_PARENT_TOKEN": "same",
                                       "BESIDE_DEMO_TEACHER_TOKEN": "same"}):
            with self.assertRaises(ValueError):
                tokens_from_environment()

    def test_device_client_rejects_plain_remote_and_redirects(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        for url in ("http://example.com", "http://localhost.example.com",
                    "http://127.0.0.1@example.com", "file:///tmp/test"):
            with self.assertRaises(ValueError):
                Client(url, "secret")
        Client("http://127.0.0.1:8765", "secret")
        Client("http://[::1]:8765", "secret")
        seen = []

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(self.path)
                self.send_response(302 if self.path == "/redirect" else 200)
                if self.path == "/redirect":
                    self.send_header("Location", "/sink")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = Client("http://127.0.0.1:" + str(server.server_port), "secret")
            with self.assertRaises(urllib.error.HTTPError) as caught:
                client.request("/redirect")
            self.assertEqual(caught.exception.code, 302)
            caught.exception.close()
            self.assertEqual(seen, ["/redirect"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_child_pack_and_monitor_options_reach_real_runner(self):
        from unittest.mock import patch
        from lab.apps.bridge import k1_adapter

        state = dict(hardware=True, phase="assigned", book="池塘纸船", version="童话版",
                     taskId=uuid.uuid4().hex)
        with tempfile.TemporaryDirectory() as directory:
            pack = Path(directory) / "private.zip"
            pack.touch()
            argv = ["adapter", "--run", "--model", "model", "--prepared-pack", str(pack),
                    "--outbox", str(Path(directory) / "outbox.sqlite3"),
                    "--monitor-floor", "800", "--monitor-multiplier", "1.8"]
            with patch("sys.argv", argv), patch.dict("os.environ", {"BESIDE_DEMO_DEVICE_TOKEN": "test"}), \
                 patch.object(k1_adapter, "Client") as client, \
                 patch.object(k1_adapter, "Heartbeat"), \
                 patch("lab.voice.full_reading_check.run") as run:
                client.return_value.request.return_value = state
                k1_adapter.main()
                self.assertEqual(run.call_args.kwargs["story"], "child")
                self.assertEqual(run.call_args.kwargs["prepared_pack"], pack)
                self.assertEqual(run.call_args.kwargs["monitor_options"],
                                 {"floor": 800, "multiplier": 1.8})


if __name__ == "__main__":
    unittest.main()
