"""Independent owner consent, immutable book scope and terminal revocation."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
import test_question_intake as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.auth import passwords, sessions
from app.narrator import consents
from app.narrator.routes import router
import psycopg


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class NarratorConsentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.QuestionIntakeIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        for name in ("057_narrator_consents.sql", "058_narrator_samples.sql"):
            self.conn.execute((Path("software/server/db") / name).read_text(encoding="utf8"), prepare=False)
        self.child = self.fixture._setup_context()
        self.pack = self.fixture._publish_pack()
        self.owner_account, self.owner = self.fixture._add_guardian_account(self.child["family_id"], self.child["child_id"])
        self.parent = self.login(self.child["guardian_account_id"])
        self.owner_token = self.login(self.owner_account)

    def login(self, account):
        subject = self.conn.execute("SELECT auth_subject FROM accounts WHERE id=%s", (account,)).fetchone()[0]
        passwords.set_account_password(self.conn, subject, "synthetic consent password")
        return sessions.login(self.conn, "parent", subject, "synthetic consent password").token

    def test_owner_confirmation_and_revocation(self):
        child = self.child["child_id"]
        request = consents.request_consent(self.conn, self.parent, child, self.owner, [self.pack], consents.PURPOSE)
        cid, digest = request["id"], request["scopeSha256"]
        def authorize(pack):
            with self.conn.transaction(), self.conn.cursor() as cur:
                consents.authorized_pack(cur, child, cid, pack)
        with self.assertRaises(PermissionError):
            authorize(self.pack)
        self.assertEqual(consents.list_consents(self.conn, self.owner_token, child)["items"][0]["isOwner"], True)
        with self.assertRaises(PermissionError):
            consents.confirm_consent(self.conn, self.parent, child, cid, digest)
        with self.assertRaises(PermissionError):
            consents.confirm_consent(self.conn, self.owner_token, child, cid, "wrong")
        self.assertEqual(consents.confirm_consent(self.conn, self.owner_token, child, cid, digest)["status"], "confirmed")
        authorize(self.pack)
        with self.assertRaises(PermissionError):
            authorize("other-pack")
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("UPDATE narrator_consents SET owner_member_id=%s WHERE id=%s", (self.child["guardian_member_id"], cid))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("DELETE FROM narrator_consent_packs WHERE consent_id=%s", (cid,))
        consents.revoke_consent(self.conn, self.owner_token, child, cid)
        with self.assertRaises(PermissionError):
            authorize(self.pack)
        with self.assertRaises(PermissionError):
            consents.confirm_consent(self.conn, self.owner_token, child, cid, digest)
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("UPDATE narrator_consents SET revoked_at=NULL WHERE id=%s", (cid,))

    def test_http_and_foreign_scope_denied(self):
        other = self.fixture._setup_context()
        app = FastAPI(); app.include_router(router)
        url = make_conninfo(self.fixture.url, options=f"-c search_path={self.fixture.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = f'/v1/children/{self.child["child_id"]}/narrator-consents'
            auth = {"Authorization": "Bearer " + self.parent}
            owner = {"Authorization": "Bearer " + self.owner_token}
            body = {"ownerMemberId": self.owner, "packIds": [self.pack], "purpose": consents.PURPOSE}
            self.assertEqual(client.post(path, json=body).status_code, 401)
            self.assertEqual(client.post(path, headers=auth, json=dict(body, ownerMemberId=other["guardian_member_id"])).status_code, 403)
            self.assertEqual(client.post(path, headers=auth, json=dict(body, purpose="export")).status_code, 400)
            response = client.post(path, headers=auth, json=body)
            self.assertEqual(response.status_code, 201, response.text)
            data = response.json()
            confirm = path + "/" + data["id"] + "/confirm"
            self.assertEqual(client.post(confirm, headers=auth, json={"scopeSha256": data["scopeSha256"]}).status_code, 403)
            self.assertEqual(client.post(confirm, headers=owner, json={"scopeSha256": data["scopeSha256"]}).status_code, 200)
            self.assertEqual(client.get(path, headers=owner).headers["cache-control"], "no-store")
            self.assertEqual(client.delete(path + "/" + data["id"], headers=owner).status_code, 200)
