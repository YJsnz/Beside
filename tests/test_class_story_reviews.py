"""Teaching submissions require independent class review and stay within the class."""
import os
import unittest

import test_public_reviews as public_fixture
import test_private_packs as private_fixture


@unittest.skipUnless(private_fixture.fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"),
                     "需要隔离 PostgreSQL")
class ClassStoryReviewTests(unittest.TestCase):
    setUp = private_fixture.PrivatePackTests.setUp
    parent = private_fixture.PrivatePackTests.parent
    bundle = private_fixture.PrivatePackTests.bundle
    teacher = public_fixture.PublicReviewTests.teacher

    def test_review_assign_and_device_access_are_class_scoped(self):
        from app.catalog.manifest_access import read_published_manifest, ManifestNotFound
        from app.devices.credentials import authenticate_device
        import psycopg
        ctx = self.f._setup_context()
        db, client = self.f.conn, self.f.client
        author = self.teacher("author")
        reviewer = self.teacher("reviewer")
        outsider = self.teacher("outsider")
        db.execute("INSERT INTO classrooms(id,name) VALUES ('class-a','A'),('class-b','B')")
        db.execute("""INSERT INTO teaching(id,account_id,class_id,role) VALUES
            ('ta','author','class-a','lead'),('tb','author','class-b','lead'),
            ('tr','reviewer','class-a','teacher'),('to','outsider','class-b','lead')""")
        db.execute("INSERT INTO story_class_reviewers(class_id,account_id) VALUES ('class-a','reviewer'),('class-a','author')")
        headers = dict(author, **{"Content-Type": "application/zip", "X-Class-Submission-Confirmed": "true"})
        path = "/v1/classes/class-a/story-applications"
        self.assertEqual(client.post(path, headers=headers, content=self.bundle("public_library")).status_code, 400)
        self.assertEqual(client.post(path, headers=dict(outsider, **{"Content-Type": "application/zip",
            "X-Class-Submission-Confirmed": "true"}), content=self.bundle("class_teaching")).status_code, 403)
        response = client.post(path, headers=headers, content=self.bundle("class_teaching"))
        self.assertEqual(response.status_code, 200, response.text)
        app_id = response.json()["applicationId"]
        self.assertEqual(client.post(path, headers=headers, content=self.bundle("class_teaching")).json(), response.json())
        self.assertEqual(db.execute("SELECT count(*) FROM story_pack_publications").fetchone()[0], 0)
        review = "/v1/classes/class-a/story-reviews/" + app_id
        self.assertEqual(client.get(review, headers=outsider).status_code, 403)
        self.assertEqual(client.get(review, headers=author).status_code, 403)
        detail = client.get(review, headers=reviewer)
        self.assertEqual(detail.status_code, 200, detail.text)
        digest = detail.json()["manifest"]["assets"][0]["sha256"]
        self.assertEqual(client.get(review + "/assets/" + digest, headers=reviewer).status_code, 200)
        decision = {"decision": "approve", "reference": "class-review-1", "reason": "授权和隐私已核验",
                    "rightsVerified": True, "privacyVerified": False}
        self.assertEqual(client.post(review + "/decision", headers=reviewer, json=decision).status_code, 400)
        decision["privacyVerified"] = True
        self.assertEqual(client.post(review + "/decision", headers=author, json=decision).status_code, 403)
        approved = client.post(review + "/decision", headers=reviewer, json=decision)
        self.assertEqual(approved.status_code, 200, approved.text)
        pack = approved.json()["packId"]
        self.assertEqual(client.post(review + "/decision", headers=reviewer, json=decision).status_code, 409)
        self.assertEqual(client.get(path + "/" + app_id, headers=author).json()["packId"], pack)
        self.assertEqual(db.execute("SELECT visibility,class_id FROM story_pack_publications").fetchone(), ("class", "class-a"))
        self.assertEqual([p["id"] for p in client.get("/v1/app/teacher/dashboard", headers=reviewer).json()["packs"]], [pack])
        self.assertEqual(client.get("/v1/app/teacher/dashboard", headers=outsider).json()["packs"], [])
        db.execute("INSERT INTO enrollments VALUES ('en-a',%s,'class-a','active')", (ctx["child_id"],))
        db.execute("INSERT INTO accounts(id,auth_subject) VALUES ('guardian','guardian')")
        db.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('member',%s,'guardian')", (ctx["family_id"],))
        db.execute("INSERT INTO child_access VALUES ('member',%s,%s,'guardian')", (ctx["child_id"], ctx["family_id"]))
        db.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
            VALUES ('grant-a','en-a',%s,'class-a','task_feedback','guardian')""", (ctx["child_id"],))
        task = {"classId": "class-b", "packId": pack, "requestKey": "cross-class"}
        self.assertEqual(client.post("/v1/teacher/tasks", headers=author, json=task).status_code, 403)
        task.update(classId="class-a", requestKey="own-class")
        created = client.post("/v1/teacher/tasks", headers=author, json=task)
        self.assertEqual(created.status_code, 200, created.text)
        assignment = db.execute("SELECT id FROM assignments WHERE pack_id=%s", (pack,)).fetchone()[0]
        principal = authenticate_device(db, ctx["token"])
        args = dict(pack_id=pack, profile_id=ctx["profile_id"])
        with self.assertRaises(ManifestNotFound):
            read_published_manifest(db, principal, **args)
        self.assertTrue(read_published_manifest(db, principal, assignment_id=assignment, **args))
        db.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant-a'")
        with self.assertRaises(ManifestNotFound):
            read_published_manifest(db, principal, assignment_id=assignment, **args)
        with self.assertRaises(psycopg.errors.CheckViolation):
            db.execute("UPDATE story_class_applications SET review_reason='changed' WHERE id=%s", (app_id,))
