"""R14-07: only authorized, known and not recently reminded assignments."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from unittest.mock import patch

sys.path.insert(0, str(Path("software/server").resolve()))
from app.assignments.reminders import reminder_candidates
from app.assignments.service import TaskDenied
from app.devices.credentials import issue_device_credential
from app.sync.reader_snapshot import reader_snapshot
from app.sync.receipts import acknowledge_reminder
from app.catalog.manifest_access import ManifestNotFound
from datetime import timedelta


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class ReminderCandidatesTests(unittest.TestCase):
    def test_current_known_unread_only(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_reminders_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('t','t'),('x','x'),('p','p')")
                for account, token in (("t", "A"*43), ("x", "B"*43)):
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions(id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'teacher',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级'),('other','其他班')")
                c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','t','class','teacher')")
                raw = json.dumps({"title": "书", "bookId": "book", "editionId": "edition", "packRevision": 1,
                                  "segments": [{"segmentId": "s", "page": 1, "text": "故事。"}]},
                                 ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                digest = hashlib.sha256(raw).hexdigest()
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", (digest,))
                c.execute("""INSERT INTO story_pack_publications
                    (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
                    VALUES ('pack',%s,%s,'public','test',now()+interval '1 day')""", (raw, digest))
                c.execute("INSERT INTO tasks(id,class_id) VALUES ('task','class')")
                c.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
                    VALUES ('task',1,'class','teach','pack','{"segmentIds":["s"]}')""")
                for i in range(7):
                    n = str(i)
                    c.execute("INSERT INTO children VALUES (%s,'f',%s)", ("c"+n, "孩子"+n))
                    c.execute("INSERT INTO enrollments VALUES (%s,%s,'class','active')", ("e"+n, "c"+n))
                    c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                        VALUES (%s,%s,%s,'class','task_feedback','p')""", ("g"+n, "e"+n, "c"+n))
                    c.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                        VALUES (%s,'task',1,'pack','class',%s,%s,%s)""", ("a"+n, "c"+n, "e"+n, "g"+n))
                    c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES (%s,%s)", ("d"+n, "boot"+n))
                    c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES (%s,%s,'f')", ("b"+n, "d"+n))
                    c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES (%s,%s,%s,'f')",
                              ("p"+n, "b"+n, "c"+n))
                    c.execute("""INSERT INTO deliveries(id,assignment_id,profile_id,child_id,pack_id,status,ready_at)
                        VALUES (%s,%s,%s,%s,'pack','ready',now())""", ("v"+n, "a"+n, "p"+n, "c"+n))
                    c.execute("""INSERT INTO device_sync_snapshots(binding_id,cursor_value,acknowledged_at)
                        VALUES (%s,'cursor',now())""", ("b"+n,))
                c.execute("UPDATE assignments SET status='completed' WHERE id='a1'")
                c.execute("UPDATE assignments SET status='cancelled' WHERE id='a2'")
                c.execute("UPDATE device_sync_snapshots SET acknowledged_at=now()-interval '1 hour' WHERE binding_id='b3'")
                c.execute("UPDATE deliveries SET status='queued',ready_at=NULL WHERE id='v4'")
                c.execute("""INSERT INTO class_reminder_requests(id,account_id,request_key,fingerprint)
                    VALUES ('batch','t','request','hash')""")
                c.execute("""INSERT INTO class_reminders(id,request_id,assignment_id,profile_id,child_id,pack_id,due_at,expires_at,audio_id)
                    VALUES ('rem','batch','a5','p5','c5','pack',now(),now()+interval '1 hour','task-unread')""")
                c.execute("UPDATE class_grants SET revoked_at=now() WHERE id='g6'")
                result = reminder_candidates(c, "A"*43, "task", 1)
                self.assertEqual([i["assignmentId"] for i in result["items"]], ["a0"])
                self.assertNotIn("profiles", result["items"][0])
                with self.assertRaises(TaskDenied):
                    reminder_candidates(c, "B"*43, "task", 1)
                from fastapi.testclient import TestClient
                from app.main import app
                url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                    path = "/v1/teacher/tasks/task/revisions/1/reminder-candidates"
                    self.assertEqual(client.get(path, headers={"Authorization": "Bearer " + "A"*43}).json(), result)
                    self.assertEqual(client.get(path, headers={"Authorization": "Bearer " + "B"*43}).status_code, 403)
                    c.execute("UPDATE assignments SET status='pending' WHERE id='a1'")
                    body = {"requestKey": "send-1", "assignmentIds": ["a0"]}
                    endpoint = "/v1/teacher/tasks/task/revisions/1/reminders"
                    headers = {"Authorization": "Bearer " + "A"*43}
                    sent = client.post(endpoint, json=body, headers=headers)
                    self.assertEqual(sent.status_code, 200, sent.text)
                    self.assertEqual(sent.json()["deliveryCount"], 1)
                    self.assertEqual(client.post(endpoint, json=body, headers=headers).json(), sent.json())
                    self.assertEqual(client.post(endpoint, json={**body, "assignmentIds": ["a1"]}, headers=headers).status_code, 409)
                    self.assertEqual(client.post(endpoint, json={**body, "requestKey": "send-2"}, headers=headers).status_code, 409)
                    self.assertEqual(client.post(endpoint, json={**body, "requestKey": "send-3"}, headers={"Authorization": "Bearer " + "B"*43}).status_code, 403)
                    self.assertEqual(c.execute("SELECT count(*) FROM class_reminders WHERE assignment_id='a1'").fetchone()[0], 0)
                    from datetime import datetime, timezone
                    token0 = issue_device_credential(c, "d0", "b0", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                    token1 = issue_device_credential(c, "d1", "b1", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                    page = reader_snapshot(c, token0)
                    reminders = [x for x in page["changes"] if x["kind"] == "reminder"]
                    self.assertEqual(len(reminders), 1)
                    reminder_id = reminders[0]["id"]
                    self.assertEqual(reminders[0]["value"]["profileId"], "p0")
                    self.assertFalse(any(x["kind"] == "reminder" for x in reader_snapshot(c, token1)["changes"]))
                    with self.assertRaises(ManifestNotFound):
                        acknowledge_reminder(c, token1, reminder_id, "played")
                    receipt = acknowledge_reminder(c, token0, reminder_id, "played")
                    self.assertEqual(acknowledge_reminder(c, token0, reminder_id, "played"), receipt)
                    with self.assertRaises(ValueError):
                        acknowledge_reminder(c, token0, reminder_id, "interrupted")
                    self.assertFalse(any(x["kind"] == "reminder" for x in reader_snapshot(c, token0)["changes"]))
                    c.execute("UPDATE assignments SET status='completed' WHERE id='a1'")
                c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,assignment_id,started_at)
                    VALUES ('started','p0','c0','pack','a0',now())""")
                self.assertEqual(reminder_candidates(c, "A"*43, "task", 1)["items"], [])
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
