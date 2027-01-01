"""Isolated PostgreSQL checks for simulated question authorization."""

import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
import uuid
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class SimulationDatabaseTests(unittest.TestCase):
    def test_guardian_scope_revocation_and_no_real_records(self):
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "simulation_test_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    conn.execute(path.read_text(encoding="utf8"), prepare=False)
                conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('parent','parent'),('backup','backup')")
                conn.execute("""INSERT INTO account_password_credentials
                    (id,account_id,algorithm,iterations,salt,password_digest)
                    VALUES ('pw','parent','pbkdf2_sha256',600000,%s,%s)""", (bytes(16), bytes(32)))
                token = "A" * 43
                conn.execute("""INSERT INTO app_sessions
                    (id,account_id,password_credential_id,application,token_digest,expires_at)
                    VALUES ('session','parent','pw','parent',%s,now()+interval '1 hour')""",
                    (hashlib.sha256(token.encode()).hexdigest(),))
                conn.execute("INSERT INTO families VALUES ('family','家庭'),('other','其他')")
                conn.execute("""INSERT INTO family_members(id,family_id,account_id)
                    VALUES ('member','family','parent'),('backup-member','family','backup')""")
                conn.execute("INSERT INTO children VALUES ('child','family','孩子')")
                conn.execute("""INSERT INTO child_access VALUES ('member','child','family','guardian'),
                    ('backup-member','child','family','guardian')""")
                for pack, family in (("public", None), ("own", "family"), ("foreign", "other")):
                    manifest = {"bookId": pack, "editionId": "edition", "packRevision": 1,
                                "segments": [{"segmentId": "s1", "text": "小船漂走了。"}]}
                    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                    digest = hashlib.sha256(raw).hexdigest()
                    conn.execute("INSERT INTO story_packs VALUES (%s,%s,'edition',1,%s)", (pack, pack, digest))
                    conn.execute("""INSERT INTO story_pack_publications
                        (pack_id,manifest_bytes,manifest_sha256,visibility,family_id,review_reference,expires_at)
                        VALUES (%s,%s,%s,%s,%s,'review',now()+interval '1 day')""",
                        (pack, raw, digest, "family" if family else "public", family))

                class Provider:
                    revoke = False

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                    async def generate(self, messages, stream=False):
                        if self.revoke:
                            conn.execute("DELETE FROM child_access WHERE member_id='member' AND child_id='child'")
                        return json.dumps([{"question": "小船去哪了？", "reference_answer": "漂走了。",
                            "evidence_paragraph_id": "s1", "evidence_quote": "漂走了",
                            "insertion_paragraph_id": "s1", "edition_id": "edition", "version": "1"}], ensure_ascii=False)

                from app.main import app
                url = make_conninfo(base, options=f"-c search_path={schema}")
                with patch.dict(os.environ, {"DATABASE_URL": url}), \
                     patch("app.ai.followup.simulation_routes.DeepSeekTextProvider", Provider), TestClient(app) as client:
                    headers = {"Authorization": "Bearer " + token}
                    path = "/v1/children/child/simulated-questions"
                    for pack in ("public", "own"):
                        response = client.post(path, headers=headers, json={"packId": pack, "segmentId": "s1"})
                        self.assertEqual(response.status_code, 200, response.text)
                        self.assertTrue(response.json()["simulated"])
                    self.assertEqual(client.post(path, headers=headers, json={"packId": "foreign", "segmentId": "s1"}).status_code, 403)
                    Provider.revoke = True
                    response = client.post(path, headers=headers, json={"packId": "public", "segmentId": "s1"})
                    self.assertEqual(response.status_code, 403)
                for table in ("question_requests", "reading_sessions", "family_plans"):
                    self.assertEqual(conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0], 0)
            finally:
                conn.execute("SET search_path TO public")
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
