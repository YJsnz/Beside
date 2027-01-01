"""Public applications require independent rights and privacy review."""

import os
import unittest

import test_private_packs as private_fixture


@unittest.skipUnless(private_fixture.fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"),
                     "需要隔离 PostgreSQL")
class PublicReviewTests(unittest.TestCase):
    setUp = private_fixture.PrivatePackTests.setUp
    parent = private_fixture.PrivatePackTests.parent
    bundle = private_fixture.PrivatePackTests.bundle

    def teacher(self, name, reviewer=False):
        from app.auth.passwords import hash_password
        password = hash_password("test-password")
        self.f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (name, name))
        self.f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (name, name, password.salt, password.password_digest))
        if reviewer:
            self.f.conn.execute("INSERT INTO story_content_reviewers(account_id) VALUES (%s)", (name,))
        r = self.f.client.post("/v1/auth/teacher/login", json={"auth_subject": name, "password": "test-password"})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": "Bearer " + r.json()["token"]}

    def test_independent_review_publishes_only_verified_public_material(self):
        _, parent = self.parent("parent-a")
        teacher = self.teacher("teacher-a")
        reviewer = self.teacher("reviewer", reviewer=True)
        upload_headers = dict(parent, **{"X-Public-Submission-Confirmed": "true"})
        path = "/v1/app/parent/public-story-applications"
        self.assertEqual(self.f.client.post(path, headers=upload_headers, content=self.bundle()).status_code, 400)
        payload = self.bundle("public_library")
        created = self.f.client.post(path, headers=upload_headers, content=payload)
        self.assertEqual(created.status_code, 200, created.text)
        application = created.json()["applicationId"]
        self.assertEqual(self.f.client.post(path, headers=upload_headers, content=payload).json(), created.json())
        self.assertEqual(self.f.conn.execute("SELECT count(*) FROM story_pack_publications").fetchone()[0], 0)
        inbox = "/v1/content-review/public-applications"
        self.assertEqual(self.f.client.get(inbox, headers=teacher).status_code, 403)
        self.assertEqual(self.f.client.get(inbox, headers=reviewer).json()["items"][0]["applicationId"], application)
        detail = self.f.client.get(inbox + "/" + application, headers=reviewer)
        self.assertEqual(detail.status_code, 200, detail.text)
        asset = detail.json()["manifest"]["assets"][0]["sha256"]
        self.assertEqual(self.f.client.get(inbox + "/" + application + "/assets/" + asset, headers=teacher).status_code, 403)
        self.assertEqual(self.f.client.get(inbox + "/" + application + "/assets/" + asset, headers=reviewer).status_code, 200)
        decision = {"decision": "approve", "reference": "rights-review-1", "reason": "已核对授权和隐私",
                    "rightsVerified": False, "privacyVerified": True}
        url = inbox + "/" + application + "/decision"
        self.assertEqual(self.f.client.post(url, headers=reviewer, json=decision).status_code, 400)
        decision["rightsVerified"] = True
        self.assertEqual(self.f.client.post(url, headers=teacher, json=decision).status_code, 403)
        approved = self.f.client.post(url, headers=reviewer, json=decision)
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(self.f.client.post(url, headers=reviewer, json=decision).status_code, 409)
        status = self.f.client.get(path + "/" + application, headers=parent)
        self.assertEqual(status.json()["status"], "approved")
        self.assertEqual(self.f.client.get("/v1/app/teacher/public-story-applications/" + application,
                                           headers=teacher).status_code, 403)
        self.assertEqual(self.f.conn.execute("SELECT visibility FROM story_pack_publications").fetchone()[0], "public")
        import psycopg
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.f.conn.execute("UPDATE story_public_applications SET review_reason='changed' WHERE id=%s", (application,))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.f.conn.execute("DELETE FROM story_public_applications WHERE id=%s", (application,))

    def test_applicant_cannot_review_own_submission_and_rejection_never_publishes(self):
        author = self.teacher("author", reviewer=True)
        reviewer = self.teacher("reviewer", reviewer=True)
        headers = dict(author, **{"Content-Type": "application/zip", "X-Public-Submission-Confirmed": "true"})
        r = self.f.client.post("/v1/app/teacher/public-story-applications", headers=headers,
                               content=self.bundle("public_library"))
        self.assertEqual(r.status_code, 200, r.text)
        application = r.json()["applicationId"]
        path = "/v1/content-review/public-applications/" + application + "/decision"
        decision = {"decision": "reject", "reference": "review-2", "reason": "授权待补充",
                    "rightsVerified": False, "privacyVerified": False}
        self.assertEqual(self.f.client.post(path, headers=author, json=decision).status_code, 403)
        self.assertEqual(self.f.client.post(path, headers=reviewer, json=decision).status_code, 200)
        self.assertEqual(self.f.conn.execute("SELECT count(*) FROM story_pack_publications").fetchone()[0], 0)
