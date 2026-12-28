"""Classroom lifecycle over the formal API and isolated PostgreSQL."""
import hashlib
import os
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
