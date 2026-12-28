"""Classroom lifecycle over the formal API and isolated PostgreSQL."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest

import test_p0_formal_closure as closure


@unittest.skipUnless(closure.fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class ClassroomFlowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = closure.FormalClosureTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture.f

    def account(self, name, role):
        from app.auth.passwords import hash_password
        password = hash_password("test-password")
        self.f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (name, name))
        self.f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
            (name, name, password.salt, password.password_digest))
        login = self.f.client.post("/v1/auth/" + role + "/login",
                                   json={"auth_subject": name, "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        return {"Authorization": "Bearer " + login.json()["token"]}

    def test_qualified_teacher_creates_class_and_rotates_invite(self):
        teacher = self.account("teacher", "teacher")
        headers = dict(teacher, **{"Idempotency-Key": "createclass1"})
        body = {"name": "测试班"}
        self.assertEqual(self.f.client.post("/v1/teacher/classes", headers=headers, json=body).status_code, 403)
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        created = self.f.client.post("/v1/teacher/classes", headers=headers, json=body)
        self.assertEqual(created.status_code, 200, created.text)
        class_id = created.json()["classId"]
        self.assertEqual(self.f.client.post("/v1/teacher/classes", headers=headers, json=body).json(), created.json())
        self.assertEqual(self.f.client.post("/v1/teacher/classes", headers=headers, json={"name": "其他班"}).status_code, 409)
        path = "/v1/teacher/classes/" + class_id + "/invite"
        first = self.f.client.post(path, headers=teacher)
        second = self.f.client.post(path, headers=teacher)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotEqual(first.json()["code"], second.json()["code"])
        digest = hashlib.sha256(first.json()["code"].encode()).hexdigest()
        self.assertIsNotNone(self.f.conn.execute(
            "SELECT revoked_at FROM class_invites WHERE token_digest=%s", (digest,)).fetchone()[0])
        self.assertEqual(self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["id"], class_id)

    def test_enrollment_approval_leave_and_rejoin(self):
        teacher = self.account("teacher", "teacher")
        parent = self.account("parent", "parent")
        other = self.account("other", "teacher")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        created = self.f.client.post("/v1/teacher/classes",
            headers=dict(teacher, **{"Idempotency-Key": "class1"}), json={"name": "测试班"})
        self.assertEqual(created.status_code, 200, created.text)
        class_id = created.json()["classId"]
        invite = self.f.client.post("/v1/teacher/classes/" + class_id + "/invite", headers=teacher).json()["code"]
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "family1"}),
                                    json={"family_label": "家庭", "child_nickname": "孩子"})
        self.assertEqual(family.status_code, 201, family.text)
        child = family.json()["child_id"]
        body = {"childId": child, "code": invite, "purposes": ["task_feedback"]}
        request = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body)
        self.assertEqual(request.status_code, 200, request.text)
        enrollment = request.json()["enrollmentId"]
        self.assertEqual(request.json()["status"], "pending")
        self.assertEqual(self.f.client.post("/v1/parent/enrollments", headers=parent, json=body).json(), request.json())
        self.assertEqual(self.f.client.post("/v1/parent/enrollments", headers=parent,
            json=dict(body, purposes=["task_feedback", "question_text"])).status_code, 409)
        decision = "/v1/teacher/enrollments/" + enrollment + "/decision"
        self.assertEqual(self.f.client.post(decision, headers=other, json={"approved": True}).status_code, 403)
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": True}).status_code, 200)
        roster = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["enrollments"]
        self.assertEqual(roster[0]["status"], "active")
        self.assertEqual(self.f.client.post("/v1/parent/enrollments/" + enrollment + "/leave", headers=parent).status_code, 200)
        self.assertEqual(self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["enrollments"], [])
        new = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body)
        self.assertEqual(new.status_code, 200, new.text)
        self.assertNotEqual(new.json()["enrollmentId"], enrollment)
        self.assertIsNotNone(self.f.conn.execute("SELECT revoked_at FROM class_grants WHERE enrollment_id=%s",
                                                (enrollment,)).fetchone()[0])
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": True}).status_code, 409)

    def test_rejected_application_never_becomes_active(self):
        teacher = self.account("teacher", "teacher")
        parent = self.account("parent", "parent")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        classroom = self.f.client.post("/v1/teacher/classes", headers=dict(teacher, **{"Idempotency-Key": "class2"}),
                                       json={"name": "另一班"}).json()["classId"]
        code = self.f.client.post("/v1/teacher/classes/" + classroom + "/invite", headers=teacher).json()["code"]
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "family2"}),
                                    json={"family_label": "家庭", "child_nickname": "孩子"}).json()
        application = self.f.client.post("/v1/parent/enrollments", headers=parent,
            json={"childId": family["child_id"], "code": code, "purposes": ["task_feedback"]}).json()
        enrollment = application["enrollmentId"]
        decision = "/v1/teacher/enrollments/" + enrollment + "/decision"
        self.assertEqual(self.f.client.post(decision, headers=parent, json={"approved": True}).status_code, 401)
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": False}).status_code, 200)
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": True}).status_code, 409)
        self.assertEqual(self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["enrollments"], [])
        self.assertEqual(self.f.conn.execute("SELECT count(*) FROM class_grants WHERE enrollment_id=%s AND revoked_at IS NULL",
                                             (enrollment,)).fetchone()[0], 0)

    def test_rejoin_cannot_reuse_old_task_consent(self):
        from content.storypack.compiler.build_sample import build_sample
        teacher = self.account("teacher", "teacher")
        parent = self.account("parent", "parent")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        classroom = self.f.client.post("/v1/teacher/classes", headers=dict(teacher, **{"Idempotency-Key": "class3"}),
                                       json={"name": "测试班"}).json()["classId"]
        code = self.f.client.post("/v1/teacher/classes/" + classroom + "/invite", headers=teacher).json()["code"]
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "family3"}),
                                    json={"family_label": "家庭", "child_nickname": "孩子"}).json()
        body = {"childId": family["child_id"], "code": code, "purposes": ["task_feedback"]}
        def apply_and_approve():
            result = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body)
            self.assertEqual(result.status_code, 200, result.text)
            enrollment = result.json()["enrollmentId"]
            decision = self.f.client.post("/v1/teacher/enrollments/" + enrollment + "/decision",
                                          headers=teacher, json={"approved": True})
            self.assertEqual(decision.status_code, 200, decision.text)
            return enrollment
        old = apply_and_approve()
        with tempfile.TemporaryDirectory() as directory:
            import json, zipfile
            archive = Path(directory) / "sample.zip"
            build_sample(output_path=archive)
            with zipfile.ZipFile(archive) as z:
                manifest = json.loads(z.read("manifest.json"))
            pack, _ = self.f._insert_pack(manifest=manifest)
        def publish(key):
            return self.f.client.post("/v1/teacher/tasks", headers=teacher,
                json={"classId": classroom, "packId": pack, "requestKey": key})
        first = publish("first")
        self.assertEqual(first.status_code, 200, first.text)
        leave = self.f.client.post("/v1/parent/enrollments/" + old + "/leave", headers=parent)
        self.assertEqual(leave.status_code, 200, leave.text)
        self.assertEqual(publish("afterleave").status_code, 403)
        pending = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body).json()["enrollmentId"]
        self.assertNotEqual(old, pending)
        self.assertEqual(publish("pending").status_code, 403)
        approved = self.f.client.post("/v1/teacher/enrollments/" + pending + "/decision",
                                      headers=teacher, json={"approved": True})
        self.assertEqual(approved.status_code, 200, approved.text)
        second = publish("second")
        self.assertEqual(second.status_code, 200, second.text)
        grants = self.f.conn.execute("""SELECT a.enrollment_id,g.revoked_at FROM assignments a
            JOIN class_grants g ON g.id=a.feedback_grant_id ORDER BY a.enrollment_id""").fetchall()
        self.assertEqual(len(grants), 2)
        self.assertIsNotNone(dict(grants)[old])
        self.assertIsNone(dict(grants)[pending])
