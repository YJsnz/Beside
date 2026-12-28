"""Exercise the durable worker against an isolated PostgreSQL schema."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import uuid
import hashlib

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from software.server.app.sync.outbox import queue_change
from software.server.app.worker import notifications


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class NotificationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.base = os.environ["BESIDE_TEST_DATABASE_URL"]
        self.conn = psycopg.connect(self.base, autocommit=True)
        self.schema = "test_worker_" + uuid.uuid4().hex
        self.conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.cleanup_schema)
        self.conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        for path in sorted(Path("software/server/db").glob("*.sql")):
            self.conn.execute(path.read_text(encoding="utf8"), prepare=False)
        c = self.conn
        c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('parent','parent'),('teacher','teacher'),('other','other')")
        c.execute("INSERT INTO families VALUES ('family','家庭')")
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('member','family','parent')")
        c.execute("INSERT INTO children VALUES ('child','family','孩子')")
        c.execute("INSERT INTO child_access VALUES ('member','child','family','guardian')")
        c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级')")
        c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','teacher','class','teacher')")
        c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,'digest')")
        c.execute("INSERT INTO enrollments VALUES ('enroll','child','class','active')")
        c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
            VALUES ('grant','enroll','child','class','task_feedback','parent')""")
        c.execute("INSERT INTO tasks(id,class_id) VALUES ('task','class')")
        c.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
            VALUES ('task',1,'class','teach','pack','{}')""")
        c.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
            VALUES ('assignment','task',1,'pack','class','child','enroll','grant')""")
        self.url = make_conninfo(self.base, options="-c search_path=" + self.schema)

    def cleanup_schema(self):
        self.conn.execute("ROLLBACK")
        self.conn.execute("SET search_path TO public")
        self.conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.conn.close()

    def enqueue(self, account="parent", count=1):
        with self.conn.transaction(), self.conn.cursor(row_factory=dict_row) as cur:
            for _ in range(count):
                queue_change(cur, account, "class_task", "task")

    def test_crash_rolls_back_inbox_and_restart_delivers_once(self):
        self.enqueue()
        store = notifications._store_notification
        def crash(*args):
            store(*args)
            raise KeyboardInterrupt()
        with patch.object(notifications, "_store_notification", crash), self.assertRaises(KeyboardInterrupt):
            notifications.deliver_one(self.conn)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM account_notifications").fetchone()[0], 0)
        self.assertIsNone(self.conn.execute("SELECT sent_at FROM notification_outbox").fetchone()[0])
        env = dict(os.environ, DATABASE_URL=self.url)
        run = subprocess.run([sys.executable, "-m", "app.worker", "--once"], cwd="software/server",
                             env=env, capture_output=True, text=True, timeout=15, check=True)
        self.assertEqual(run.stdout.strip(), "delivered")
        self.assertEqual(notifications.deliver_one(self.conn), "empty")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM account_notifications").fetchone()[0], 1)

    def test_revoked_or_wrong_recipient_is_discarded(self):
        self.enqueue("parent")
        self.enqueue("other")
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant'")
        self.assertEqual(notifications.deliver_one(self.conn), "discarded")
        self.assertEqual(notifications.deliver_one(self.conn), "discarded")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM account_notifications").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM notification_outbox WHERE discarded_at IS NOT NULL").fetchone()[0], 2)

    def test_consumer_process_runs_and_materializes(self):
        self.enqueue()
        env = dict(os.environ, DATABASE_URL=self.url)
        worker = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd="software/server", env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.conn.execute("SELECT count(*) FROM account_notifications").fetchone()[0] == 1:
                    break
                self.assertIsNone(worker.poll())
                time.sleep(.1)
            else:
                self.fail("consumer did not materialize notification")
        finally:
            worker.terminate()
            worker.wait(timeout=10)

    def test_app_inbox_rechecks_role_and_revocation_on_open(self):
        from fastapi.testclient import TestClient
        sys.path.insert(0, str(Path("software/server").resolve()))
        from app.main import app
        self.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES ('cred','parent','pbkdf2_sha256',600000,%s,%s)""", (bytes(16), bytes(32)))
        self.conn.execute("""INSERT INTO app_sessions(id,account_id,password_credential_id,application,token_digest,expires_at)
            VALUES ('session','parent','cred','parent',%s,now()+interval '1 hour')""",
            (hashlib.sha256(("A"*43).encode()).hexdigest(),))
        self.enqueue()
        self.assertEqual(notifications.deliver_one(self.conn), "delivered")
        headers = {"Authorization": "Bearer " + "A"*43}
        with patch.dict(os.environ, {"DATABASE_URL": self.url}), TestClient(app) as client:
            path = "/v1/app/parent/notifications"
            result = client.get(path, headers=headers)
            self.assertEqual(result.status_code, 200, result.text)
            item = result.json()["items"][0]
            self.assertEqual(set(item), {"id", "kind", "createdAt", "readAt"})
            self.assertIsNone(item["readAt"])
            self.assertEqual(client.get("/v1/app/teacher/notifications", headers=headers).status_code, 401)
            opened = client.post(path + "/" + item["id"] + "/open", headers=headers)
            self.assertEqual(opened.status_code, 200, opened.text)
            self.assertEqual(opened.json()["resourceId"], "task")
            self.assertIsNotNone(client.get(path, headers=headers).json()["items"][0]["readAt"])
            self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant'")
            self.assertEqual(client.get(path, headers=headers).json()["items"], [])
            self.assertEqual(client.post(path + "/" + item["id"] + "/open", headers=headers).status_code, 403)

    def test_transient_failure_retries_and_parallel_workers_do_not_duplicate(self):
        self.enqueue(count=12)
        with patch.object(notifications, "_store_notification", side_effect=RuntimeError("injected")):
            self.assertEqual(notifications.deliver_one(self.conn), "retry")
        self.assertEqual(self.conn.execute("SELECT sum(attempts) FROM notification_outbox").fetchone()[0], 1)
        self.conn.execute("UPDATE notification_outbox SET next_try_at=now()")
        def work(_):
            with psycopg.connect(self.url, autocommit=True) as c:
                while notifications.deliver_one(c) != "empty":
                    pass
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(work, range(4)))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM account_notifications").fetchone()[0], 12)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM notification_outbox WHERE sent_at IS NOT NULL").fetchone()[0], 12)
