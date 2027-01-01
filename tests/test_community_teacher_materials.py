"""Teacher session and current teaching relationship gate anonymous views."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
import test_community_replay_materials as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.auth import passwords, sessions
from app.dashboard.service import DashboardUnauthorized
from app.community.teacher_materials import teacher_materials
from app.community.teacher_routes import router


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class TeacherMaterialTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.CommunityReplayTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        self.class_id = self.fixture.assignment["class_id"]
        account = self.fixture.assignment["teacher_account_id"]
        subject = self.conn.execute("SELECT auth_subject FROM accounts WHERE id=%s", (account,)).fetchone()[0]
        password = "synthetic teacher test password"
        passwords.set_account_password(self.conn, subject, password)
        self.token = sessions.login(self.conn, "teacher", subject, password).token
        self.parent_token = sessions.login(self.conn, "parent", subject, password).token

    def test_current_teacher_only_and_source_revocation(self):
        result = teacher_materials(self.conn, self.token, self.class_id)
        self.assertEqual(len(result), 1)
        self.assertEqual(set(result[0]), {"id", "kind", "packId", "segmentId", "text", "topic"})
        with self.assertRaises(DashboardUnauthorized):
            teacher_materials(self.conn, self.parent_token, self.class_id)
        with self.assertRaises(PermissionError):
            teacher_materials(self.conn, self.token, "another-class")
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.fixture.source_grant,))
        self.assertEqual(teacher_materials(self.conn, self.token, self.class_id), [])
        self.conn.execute("UPDATE teaching SET ended_at=now() WHERE class_id=%s", (self.class_id,))
        with self.assertRaises(PermissionError):
            teacher_materials(self.conn, self.token, self.class_id)

    def test_http_requires_teacher_and_disables_cache(self):
        app = FastAPI()
        app.include_router(router)
        url = make_conninfo(self.fixture.fixture.url, options=f"-c search_path={self.fixture.fixture.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = f"/v1/teacher/classes/{self.class_id}/community-materials"
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.get(path, headers={"Authorization": "Bearer " + self.parent_token}).status_code, 401)
            response = client.get(path, headers={"Authorization": "Bearer " + self.token})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(len(response.json()["materials"]), 1)
