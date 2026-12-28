"""Eligibility is independent of teacher login and can be revoked."""
import os
import unittest

import test_published_manifest_access as fixtures
from app.classrooms.qualification import require_teacher_qualification


class ClassDenied(Exception):
    pass


@unittest.skipUnless(fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class TeacherQualificationTests(unittest.TestCase):
    def test_qualification_required_and_revocable(self):
        f = fixtures.PublishedManifestIntegrationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        migration = fixtures.DB_DIR / "017_teacher_qualification.sql"
        f.conn.execute(migration.read_text(encoding="utf8"))
        f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('teacher','teacher')")
        with f.conn.transaction(), f.conn.cursor() as cur:
            with self.assertRaises(ClassDenied):
                require_teacher_qualification(cur, "teacher", ClassDenied)
        f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        with f.conn.transaction(), f.conn.cursor() as cur:
            require_teacher_qualification(cur, "teacher", ClassDenied)
        f.conn.execute("UPDATE teacher_qualifications SET revoked_at=now() WHERE account_id='teacher'")
        with f.conn.transaction(), f.conn.cursor() as cur:
            with self.assertRaises(ClassDenied):
                require_teacher_qualification(cur, "teacher", ClassDenied)
