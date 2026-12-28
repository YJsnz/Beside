"""FAM-06：认领与设备确认之间的家长状态投影。"""
import hashlib
import os
from pathlib import Path
import sys
import unittest
import uuid
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

sys.path.insert(0, str(Path("software/server").resolve()))
from app.pairing.service import issue_factory_credential, issue_pairing_challenge, claim_pairing_code
from app.pairing.service import confirm_pairing_challenge


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class PairingDashboardTests(unittest.TestCase):
    def test_bound_only_after_device_confirmation(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as conn:
            schema = "test_pair_dashboard_" + uuid.uuid4().hex
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    conn.execute(path.read_text(encoding="utf8"), prepare=False)
                conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('admin','admin')")
                conn.execute("""INSERT INTO account_password_credentials
                    (id,account_id,algorithm,iterations,salt,password_digest)
                    VALUES ('cred','admin','pbkdf2_sha256',600000,%s,%s)""", (bytes(16), bytes(32)))
                token = "A" * 43
                conn.execute("""INSERT INTO app_sessions
                    (id,account_id,password_credential_id,application,token_digest,expires_at)
                    VALUES ('session','admin','cred','parent',%s,now()+interval '1 hour')""",
                    (hashlib.sha256(token.encode()).hexdigest(),))
                conn.execute("INSERT INTO families VALUES ('family','家庭')")
                conn.execute("""INSERT INTO family_members(id,family_id,account_id,is_admin)
                    VALUES ('member','family','admin',true)""")
                conn.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('device','boot')")
                issue_factory_credential(conn, "device")
                with patch.dict(os.environ, {"PAIRING_CODE_HMAC_KEY": "0123456789abcdef" * 4}):
                    challenge = issue_pairing_challenge(conn, "device")
                    claim_pairing_code(conn, "device", challenge.code, "member")
                    from fastapi.testclient import TestClient
                    from app.main import app
                    url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                    with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                        def device_status():
                            response = client.get("/v1/app/parent/dashboard",
                                headers={"Authorization": "Bearer " + token})
                            self.assertEqual(response.status_code, 200, response.text)
                            return response.json()["families"][0]["devices"][0]
                        pending = device_status()
                        self.assertEqual((pending["status"], pending["bindingId"]), ("pending", ""))
                        confirmed = confirm_pairing_challenge(conn, "device", challenge.challenge_id,
                                                              challenge.confirmation_token)
                        bound = device_status()
                        self.assertEqual(bound["status"], "bound")
                        self.assertTrue(bound["bindingId"])
            finally:
                conn.execute("ROLLBACK")
                conn.execute("SET search_path TO public")
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
