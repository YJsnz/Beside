"""PostgreSQL integration tests. Set BESIDE_TEST_DATABASE_URL to a disposable database."""
import hashlib
import json
import os
import sys
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg import sql

from software.server.app.dashboard.service import dashboard, DashboardUnauthorized
from software.server.app.assignments.service import publish_task, TaskDenied, TaskConflict
from software.server.app.auth.passwords import hash_password
from software.server.app.devices.credentials import issue_device_credential


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class DashboardDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True)
        cls.schema = "test_dashboard_" + uuid.uuid4().hex
        cls.conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        cls.conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(cls.schema)))
        try:
            for path in sorted(Path("software/server/db").glob("*.sql")):
                cls.conn.execute(path.read_text(encoding="utf8"), prepare=False)
        except Exception:
            cls.conn.execute("ROLLBACK")
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.conn.execute("SET search_path TO public")
        cls.conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(cls.schema)))
        cls.conn.close()

    def test_scopes_and_revocation(self):
        c = self.conn
        password = hash_password("test-password")
        with c.transaction():
            c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('q','q'),('t','t')")
            for account, app, token in [('p','parent','A'*43), ('q','parent','B'*43), ('t','teacher','C'*43)]:
                c.execute("""INSERT INTO account_password_credentials
                    (id,account_id,algorithm,iterations,salt,password_digest)
                    VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                    (account, account, password.salt, password.password_digest))
                c.execute("""INSERT INTO app_sessions
                    (id,account_id,password_credential_id,application,token_digest,expires_at)
                    VALUES (%s,%s,%s,%s,%s,now()+interval '1 hour')""",
                    (account, account, account, app, hashlib.sha256(token.encode()).hexdigest()))
            c.execute("INSERT INTO families VALUES ('f','F'),('g','G')")
            c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p'),('n','g','q')")
            c.execute("INSERT INTO children VALUES ('c','f','童一'),('d','g','童二')")
            c.execute("INSERT INTO child_access VALUES ('m','c','f','guardian'),('n','d','g','guardian')")
            c.execute("INSERT INTO classrooms(id,name) VALUES ('class','一班')")
            c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','t','class','teacher')")
        parent = dashboard(c, "parent", "A"*43)
        self.assertEqual([x["id"] for x in parent["children"]], ["c"])
        self.assertEqual(parent["children"][0]["daysMs"], [0]*7)
        self.assertEqual([x["id"] for x in dashboard(c, "teacher", "C"*43)["classes"]], ["class"])
        with self.assertRaises(DashboardUnauthorized):
            dashboard(c, "teacher", "A"*43)
        manifest = json.dumps({"segments": [{"segmentId": "s1", "page": 1,
                              "audio": {"asset": "a.wav", "startMs": 0, "endMs": 1000}}]},
                              sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(manifest).hexdigest()
        c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", (digest,))
        c.execute("""INSERT INTO story_pack_publications
            (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
            VALUES ('pack',%s,%s,'public','test',now()+interval '1 day')""", (manifest, digest))
        c.execute("INSERT INTO enrollments VALUES ('en','c','class','active')")
        c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                     VALUES ('grant','en','c','class','task_feedback','p')""")
        c.execute("INSERT INTO devices(id,bootstrap_ref,state) VALUES ('dev','boot','ready')")
        c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('binding','dev','f')")
        c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','binding','c','f')")
        device_token = issue_device_credential(c, "dev", "binding", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        c.execute("""CREATE FUNCTION fail_notification() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'injected outbox failure'; END $$""")
        c.execute("""CREATE TRIGGER fail_notification BEFORE INSERT ON notification_outbox
            FOR EACH ROW EXECUTE FUNCTION fail_notification()""")
        with self.assertRaises(psycopg.errors.RaiseException):
            publish_task(c, "C"*43, "class", "pack", "failed-request")
        for table in ("tasks", "assignments", "sync_heads", "changes", "notification_outbox"):
            self.assertEqual(c.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0], 0)
        c.execute("DROP TRIGGER fail_notification ON notification_outbox")
        c.execute("DROP FUNCTION fail_notification()")
        task = publish_task(c, "C"*43, "class", "pack", "request1")
        self.assertEqual(task, publish_task(c, "C"*43, "class", "pack", "request1"))
        notices = c.execute("""SELECT h.scope_id,h.last_cursor,ch.kind,ch.resource_id
            FROM sync_heads h JOIN changes ch USING(scope_id)
            JOIN notification_outbox n USING(scope_id,cursor_value)""").fetchall()
        self.assertEqual(notices, [("account:p", 1, "class_task", task["taskId"])])
        with self.assertRaises(TaskConflict):
            publish_task(c, "C"*43, "class", "other", "request1")
        with self.assertRaises(TaskDenied):
            publish_task(c, "C"*43, "other", "pack", "request2")
        self.assertEqual(c.execute("SELECT count(*) FROM assignments").fetchone()[0], 1)
        self.assertEqual(dashboard(c, "teacher", "C"*43)["classes"][0]["tasks"][0]["total"], 1)
        # Exercise the actual HTTP routes against this isolated schema.
        sys.path.insert(0, str(Path("software/server").resolve()))
        from fastapi.testclient import TestClient
        from app.main import app
        from psycopg.conninfo import make_conninfo
        url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + self.schema)
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            def login(role, account):
                response = client.post("/v1/auth/" + role + "/login",
                                       json={"auth_subject": account, "password": "test-password"})
                self.assertEqual(response.status_code, 200)
                return {"Authorization": "Bearer " + response.json()["token"]}
            parent = login("parent", "p")
            teacher = login("teacher", "t")
            self.assertEqual(client.get("/v1/app/parent/dashboard", headers=teacher).status_code, 401)
            self.assertEqual(client.get("/v1/app/parent/dashboard", headers=parent).json()["children"][0]["id"], "c")
            today = datetime.now(timezone.utc).date().isoformat()
            plan_body = {"pack_id": "pack", "segment_ids": ["s1"], "start_date": today, "end_date": today}
            plan_headers = dict(parent, **{"Idempotency-Key": "plan-request"})
            plan = client.post("/v1/children/c/family-plans", headers=plan_headers, json=plan_body)
            self.assertIn(plan.status_code, (200, 201), plan.text)
            repeated = client.post("/v1/children/c/family-plans", headers=plan_headers, json=plan_body)
            self.assertEqual(plan.json(), repeated.json())
            plans = client.get("/v1/app/parent/dashboard", headers=parent).json()["children"][0]["plans"]
            self.assertEqual(len(plans), 1)
            teacher_view = client.get("/v1/app/teacher/dashboard", headers=teacher).json()
            self.assertNotIn(plans[0]["id"], json.dumps(teacher_view))
            path = "/v1/family-plans/" + plans[0]["id"]
            stale = client.request("DELETE", path, headers=parent, json={"expected_revision": 2})
            self.assertEqual(stale.status_code, 409, stale.text)
            cancelled = client.request("DELETE", path, headers=parent, json={"expected_revision": plans[0]["revision"]})
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual(client.get("/v1/app/parent/dashboard", headers=parent).json()["children"][0]["plans"], [])
            response = client.post("/v1/teacher/tasks", headers=teacher,
                                   json={"classId": "class", "packId": "pack", "requestKey": "request1"})
            self.assertEqual(response.json()["taskId"], task["taskId"])
            assignment = c.execute("SELECT id FROM assignments").fetchone()[0]
            stamp = datetime.now(timezone.utc).isoformat()
            def event(seq, kind, payload):
                return {"event_id": "event" + str(seq), "session_id": "session", "profile_id": "profile",
                        "seq": seq, "kind": kind, "occurred_at": stamp, "payload": payload}
            batch = [event(1, "started", {"pack_id": "pack", "assignment_id": assignment}),
                     event(2, "coverage", {"segment_id": "s1", "start_ms": 0, "end_ms": 1000}),
                     event(3, "question", {}),
                     event(4, "ended", {"segment_id": "s1", "offset_ms": 1000, "effective_ms": 1000})]
            device = {"Authorization": "Bearer " + device_token}
            result = client.post("/v1/events/batches", headers=device, json={"events": batch})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(all(r["status"] == "accepted" for r in result.json()["results"]), result.text)
            retry = client.post("/v1/events/batches", headers=device, json={"events": batch})
            self.assertTrue(all(r["status"] == "duplicate" for r in retry.json()["results"]), retry.text)
            report = client.get("/v1/app/parent/dashboard", headers=parent).json()["children"][0]
            self.assertEqual(report["questions"], 1)
            self.assertEqual(sum(report["daysMs"]), 1000)
            board = client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["tasks"][0]
            self.assertEqual(board["completed"], 1)
            self.assertEqual(board["packId"], "pack")
            second = publish_task(c, "C"*43, "class", "pack", "request3")
            second_assignment = c.execute("SELECT id FROM assignments WHERE task_id=%s",
                                          (second["taskId"],)).fetchone()[0]
            partial = [event(1, "started", {"pack_id": "pack", "assignment_id": second_assignment}),
                       event(2, "coverage", {"segment_id": "s1", "start_ms": 0, "end_ms": 500}),
                       event(3, "ended", {"segment_id": "s1", "offset_ms": 500, "effective_ms": 500})]
            for item in partial:
                item["session_id"] = "partial"
                item["event_id"] = "partial-" + item["event_id"]
            result = client.post("/v1/events/batches", headers=device, json={"events": partial})
            self.assertTrue(all(r["status"] == "accepted" for r in result.json()["results"]), result.text)
            self.assertEqual(c.execute("SELECT status FROM assignments WHERE id=%s",
                                       (second_assignment,)).fetchone()[0], "reading")
            recitation = {"classId": "class", "packId": "pack", "requestKey": "recitation",
                          "segmentIds": ["s1"], "childIds": ["c"], "dueDate": today, "activityMode": "recitation"}
            created = client.post("/v1/teacher/tasks", headers=teacher, json=recitation)
            self.assertEqual(created.status_code, 200, created.text)
            task_id = created.json()["taskId"]
            self.assertEqual(client.post("/v1/teacher/tasks", headers=teacher, json=recitation).json(), created.json())
            self.assertEqual(client.post("/v1/teacher/tasks", headers=teacher,
                json=dict(recitation, activityMode="reading")).status_code, 409)
            self.assertEqual(client.post("/v1/teacher/tasks", headers=teacher,
                json=dict(recitation, requestKey="invalid-mode", activityMode="other")).status_code, 400)
            self.assertEqual(client.post("/v1/teacher/tasks", headers=teacher,
                json=dict(recitation, requestKey="outside", segmentIds=["unlicensed"])).status_code, 403)
            def task_view():
                tasks = client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["tasks"]
                return next(t for t in tasks if t["id"] == task_id)
            self.assertEqual(task_view()["activityMode"], "recitation")
            revision = {"expectedRevision": 1, "packId": "pack", "segmentIds": ["s1"],
                        "childIds": ["c"], "dueDate": today, "activityMode": "reading"}
            path = "/v1/teacher/tasks/" + task_id
            revised = client.patch(path, headers=teacher, json=revision)
            self.assertEqual(revised.status_code, 200, revised.text)
            self.assertEqual(task_view()["activityMode"], "reading")
            self.assertEqual(client.patch(path, headers=teacher, json=revision).status_code, 409)
            assignment = c.execute("SELECT id FROM assignments WHERE task_id=%s AND status='pending'",
                                   (task_id,)).fetchone()[0]
            practice_path = "/v1/children/c/task-practice"
            self.assertEqual(client.get(practice_path, headers=teacher).status_code, 401)
            self.assertEqual(client.get("/v1/children/d/task-practice", headers=parent).status_code, 403)
            items = client.get(practice_path, headers=parent).json()["items"]
            item = next(p for p in items if p["assignmentId"] == assignment)
            self.assertEqual([s["id"] for s in item["segments"]], ["s1"])
            selection = {"expectedRevision": 0, "segmentIds": ["s1"]}
            endpoint = practice_path + "/" + assignment
            saved = client.put(endpoint, headers=parent, json=selection)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json(), {"revision": 1, "selected": ["s1"]})
            self.assertEqual(client.put(endpoint, headers=parent, json=selection).json(), saved.json())
            self.assertEqual(client.put(endpoint, headers=parent,
                json=dict(selection, segmentIds=["outside"])).status_code, 400)
            self.assertEqual(client.put(endpoint, headers=parent,
                json=dict(selection, text="任意文本")).status_code, 400)
            self.assertEqual(client.put(endpoint, headers=parent,
                json=dict(selection, expectedRevision=3)).status_code, 409)
            self.assertEqual(client.put(endpoint, headers=parent,
                json=dict(selection, segmentIds=["x" * 10000])).status_code, 413)
            c.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant'")
            self.assertEqual(client.put(endpoint, headers=parent, json=selection).status_code, 403)
            self.assertEqual(client.get(practice_path, headers=parent).json()["items"], [])
            self.assertEqual(client.post("/v1/auth/parent/logout", headers=parent).status_code, 200)
            self.assertEqual(client.get("/v1/app/parent/dashboard", headers=parent).status_code, 401)
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m2','f','q')")
        c.execute("INSERT INTO child_access VALUES ('m2','c','f','guardian')")
        c.execute("DELETE FROM child_access WHERE member_id='m' AND child_id='c'")
        self.assertEqual(dashboard(c, "parent", "A"*43)["children"], [])
        c.execute("UPDATE teaching SET ended_at=now() WHERE id='teach'")
        self.assertEqual(dashboard(c, "teacher", "C"*43)["classes"], [])
        with self.assertRaises(TaskDenied):
            publish_task(c, "C"*43, "class", "pack", "request1")
        c.execute("UPDATE app_sessions SET revoked_at=now() WHERE id='p'")
        with self.assertRaises(DashboardUnauthorized):
            dashboard(c, "parent", "A"*43)
