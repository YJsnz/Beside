"""Only confirmed, approved book segments may reach the local renderer."""

import os
from pathlib import Path
import sys
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_narrator_consents as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.dashboard.service import DashboardUnauthorized
from app.narrator import consents
from app.narrator.segments import local_segment
from app.narrator.routes import router


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class NarratorSegmentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.NarratorConsentTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        self.child = self.fixture.child
        self.pack = self.fixture.pack
        self.fixture.fixture._insert_device_pack_grant(self.child["profile_id"], self.pack)
        self.request = consents.request_consent(self.conn, self.fixture.parent, self.child["child_id"],
            self.fixture.owner, [self.pack], consents.PURPOSE)
        self.fields = dict(profile_id=self.child["profile_id"], pack_id=self.pack, segment_id="seg-1",
                           consent_id=self.request["id"], operation="render_local")

    def test_only_exact_approved_segment_after_owner_confirmation(self):
        token = self.child["token"]
        with self.assertRaises(PermissionError):
            local_segment(self.conn, token, **self.fields)

        consents.confirm_consent(self.conn, self.fixture.owner_token, self.child["child_id"],
                                 self.request["id"], self.request["scopeSha256"])
        segment = local_segment(self.conn, token, **self.fields)
        self.assertEqual((segment.child_id, segment.pack_id, segment.segment_id),
                         (self.child["child_id"], self.pack, "seg-1"))
        self.assertTrue(segment.text)
        for operation in ("external_call", "export_model", "export_audio", "free_text"):
            with self.assertRaises(PermissionError):
                local_segment(self.conn, token, **dict(self.fields, operation=operation))
        with self.assertRaises(PermissionError):
            local_segment(self.conn, token, **dict(self.fields, segment_id="missing"))
        with self.assertRaises(TypeError):
            local_segment(self.conn, token, **self.fields, text="任意文字")
        with self.assertRaises(DashboardUnauthorized):
            local_segment(self.conn, "invalid", **self.fields)
        other = self.fixture.fixture._publish_pack()
        self.fixture.fixture._insert_device_pack_grant(self.child["profile_id"], other)
        with self.assertRaises(PermissionError):
            local_segment(self.conn, token, **dict(self.fields, pack_id=other))
        consents.revoke_consent(self.conn, self.fixture.owner_token, self.child["child_id"], self.request["id"])
        with self.assertRaises(PermissionError):
            local_segment(self.conn, token, **self.fields)

    def test_no_public_render_or_export_route(self):
        app = FastAPI(); app.include_router(router)
        with TestClient(app) as client:
            base = f'/v1/children/{self.child["child_id"]}/narrator-consents/{self.request["id"]}'
            for suffix in ("/render", "/audio", "/model", "/export", "/external"):
                self.assertEqual(client.post(base + suffix, json={"text": "任意文字"}).status_code, 404)
