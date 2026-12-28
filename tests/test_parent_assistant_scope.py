"""P04-01：家长助手按监护人和孩子隔离。"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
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
from app.ai.parent_assistant.sessions import create_session, session_context, append_turn, list_sessions


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class AssistantScopeTests(unittest.TestCase):
    def test_guardian_child_scope_and_revocation(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_assistant_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                for account, token in [("p", "A" * 43), ("q", "B" * 43), ("x", "C" * 43)]:
                    c.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (account, account))
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("""INSERT INTO family_members(id,family_id,account_id)
                    VALUES ('m','f','p'),('n','f','q')""")
                c.execute("INSERT INTO children VALUES ('one','f','一'),('two','f','二')")
                c.execute("""INSERT INTO child_access VALUES ('m','one','f','guardian'),
                    ('m','two','f','guardian'),('n','one','f','guardian')""")
                sid = create_session(c, "A" * 43, "one")["id"]
                append_turn(c, "A" * 43, "one", sid, "user", "如何陪读这本书？")
                append_turn(c, "A" * 43, "one", sid, "assistant", "可以一起讨论故事。")
                context = session_context(c, "A" * 43, "one", sid)
                self.assertEqual([t["speaker"] for t in context["turns"]], ["user", "assistant"])
                self.assertEqual(set(context["turns"][0]), {"sequence", "speaker", "body"})
                self.assertEqual(list_sessions(c, "A" * 43, "two")["items"], [])
                for token, child in [("A" * 43, "two"), ("B" * 43, "one"), ("C" * 43, "one")]:
                    with self.assertRaises(PermissionError):
                        session_context(c, token, child, sid)
                from fastapi.testclient import TestClient
                from app.main import app
                manifest = json.dumps({"title": "池塘纸船", "segments": [
                    {"segmentId": "s1", "page": 1, "text": "纸船漂向荷叶旁边。",
                     "audio": {"startMs": 0, "endMs": 3000}}]},
                    ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                digest = hashlib.sha256(manifest).hexdigest()
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", (digest,))
                c.execute("""INSERT INTO story_pack_publications
                    (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
                    VALUES ('pack',%s,%s,'public','review',now()+interval '1 day')""", (manifest, digest))
                c.execute("INSERT INTO families VALUES ('foreign','其他家庭')")
                for pack, family, expiry in [("own", "f", "1 day"), ("foreign", "foreign", "1 day"),
                                             ("expired", "f", "-1 day")]:
                    c.execute("INSERT INTO story_packs VALUES (%s,%s,'edition',1,%s)", (pack, pack, digest))
                    c.execute("""INSERT INTO story_pack_publications
                        (pack_id,manifest_bytes,manifest_sha256,visibility,family_id,review_reference,expires_at)
                        VALUES (%s,%s,%s,'family',%s,'review',now()+%s::interval)""",
                        (pack, manifest, digest, family, expiry))
                prompts = []
                class FakeProvider:
                    async def __aenter__(self): return self
                    async def __aexit__(self, *args): return False
                    async def generate(self, messages, **kwargs):
                        prompts.append(messages)
                        return {"text": "可以请孩子找找荷叶。"}
                url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), \
                     patch("app.ai.parent_assistant.routes.DeepSeekTextProvider", FakeProvider), TestClient(app) as client:
                    path = "/v1/children/one/assistant/sessions/" + sid
                    self.assertEqual(client.get(path, headers={"Authorization": "Bearer " + "B" * 43}).status_code, 403)
                    self.assertEqual(client.get(path, headers={"Authorization": "Bearer " + "A" * 43}).status_code, 200)
                    self.assertEqual(client.get(path).status_code, 401)
                    catalog = client.get("/v1/children/one/recommendations/catalog",
                        headers={"Authorization": "Bearer " + "A" * 43})
                    self.assertEqual(catalog.status_code, 200, catalog.text)
                    self.assertEqual({item["packId"] for item in catalog.json()["items"]}, {"pack", "own"})
                    self.assertTrue(all(item["durationMs"] == 3000 for item in catalog.json()["items"]))
                    self.assertEqual(client.get("/v1/children/one/recommendations/catalog",
                        headers={"Authorization": "Bearer " + "C" * 43}).status_code, 403)
                    class Selector(FakeProvider):
                        async def generate(self, messages, **kwargs):
                            return {"text": '{"ids":["pack","own"]}'}
                    today = datetime.now(timezone.utc).date().isoformat()
                    draft_body = {"requestId": "draft1", "startDate": today, "endDate": today, "dailyMinutes": 5}
                    draft_path = "/v1/children/one/recommendations/drafts"
                    auth = {"Authorization": "Bearer " + "A" * 43}
                    with patch("app.ai.recommendations.routes.DeepSeekTextProvider", Selector):
                        draft = client.post(draft_path, headers=auth, json=draft_body)
                        self.assertEqual(draft.status_code, 200, draft.text)
                        self.assertEqual({x["packId"] for x in draft.json()["items"]}, {"pack", "own"})
                        replay = client.post(draft_path, headers=auth, json=draft_body)
                        self.assertEqual(replay.json(), draft.json())
                        conflict = client.post(draft_path, headers=auth, json={**draft_body, "dailyMinutes": 6})
                        self.assertEqual(conflict.status_code, 409)
                    self.assertEqual(c.execute("SELECT count(*) FROM family_plans").fetchone()[0], 0)
                    suggestions = draft.json()["items"]
                    latest = client.get(draft_path, headers=auth)
                    self.assertEqual(latest.json(), draft.json())
                    private = next(x for x in suggestions if x["packId"] == "own")
                    public = next(x for x in suggestions if x["packId"] == "pack")
                    base = "/v1/children/one/recommendations/"
                    self.assertEqual(client.post(base + private["id"] + "/discard", headers=auth).status_code, 200)
                    self.assertEqual(client.post(base + private["id"] + "/discard", headers=auth).status_code, 200)
                    self.assertEqual(c.execute("SELECT count(*) FROM family_plans").fetchone()[0], 0)
                    confirm_path = base + public["id"] + "/confirm"
                    selection = {"segmentIds": public["segmentIds"], "startDate": today,
                                 "endDate": today, "dailyMinutes": 5}
                    self.assertEqual(client.post(confirm_path, headers={"Authorization": "Bearer " + "C" * 43},
                                                 json=selection).status_code, 403)
                    self.assertEqual(client.post(confirm_path, headers=auth,
                                                 json={**selection, "segmentIds": ["unknown"]}).status_code, 400)
                    self.assertEqual(client.post(base + private["id"] + "/confirm", headers=auth,
                                                 json=selection).status_code, 409)
                    confirmed = client.post(confirm_path, headers=auth, json=selection)
                    self.assertEqual(confirmed.status_code, 200, confirmed.text)
                    self.assertEqual(client.post(confirm_path, headers=auth, json=selection).json(), confirmed.json())
                    self.assertEqual(client.post(confirm_path, headers=auth,
                                                 json={**selection, "dailyMinutes": 6}).status_code, 409)
                    self.assertEqual(client.post(base + public["id"] + "/discard", headers=auth).status_code, 409)
                    self.assertEqual(c.execute("SELECT count(*) FROM family_plans").fetchone()[0], 1)
                    created = client.post("/v1/children/one/assistant/sessions",
                        headers={"Authorization": "Bearer " + "A" * 43}).json()["id"]
                    turn_path = "/v1/children/one/assistant/sessions/" + created + "/turns"
                    headers = {"Authorization": "Bearer " + "A" * 43}
                    first = {"requestId": "r1", "body": "怎么陪读？", "packId": "pack"}
                    self.assertEqual(client.post(turn_path, headers=headers, json=first).status_code, 200)
                    second = {"requestId": "r2", "body": "再给一个问题，联系 test@example.com", "packId": None}
                    self.assertEqual(client.post(turn_path, headers=headers, json=second).status_code, 200)
                    self.assertEqual(client.post(turn_path, headers=headers, json=second).status_code, 200)
                    self.assertEqual(len(prompts), 2)
                    context = json.loads(prompts[1][1]["content"])
                    self.assertEqual(context["books"][0]["title"], "池塘纸船")
                    self.assertEqual(len(context["turns"]), 3)
                    self.assertNotIn("test@example.com", prompts[1][1]["content"])
                    self.assertEqual(c.execute("SELECT count(*) FROM reading_sessions").fetchone()[0], 0)
                    self.assertEqual(c.execute("SELECT count(*) FROM question_requests").fetchone()[0], 0)
                    now = datetime.now(timezone.utc).date()
                    week = (now - timedelta(days=now.weekday())).isoformat()
                    report_path = "/v1/children/one/assistant/report-interpretation"
                    response = client.post(report_path, headers=headers, json={"week": week})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertTrue(response.json()["insufficient"])
                    self.assertEqual(response.json()["evidence"]["metrics"][0]["value"], 0)
                    self.assertEqual(client.post(report_path, headers={"Authorization": "Bearer " + "C" * 43},
                        json={"week": week}).status_code, 403)
                    from app.ai.provider.deepseek import DeepSeekTransportError
                    class OfflineProvider(FakeProvider):
                        async def generate(self, messages, **kwargs):
                            raise DeepSeekTransportError("offline")
                    pending = {"requestId": "r3", "body": "继续追问", "packId": None}
                    with patch("app.ai.parent_assistant.routes.DeepSeekTextProvider", OfflineProvider):
                        self.assertEqual(client.post(turn_path, headers=headers, json=pending).status_code, 503)
                    context_path = "/v1/children/one/assistant/sessions/" + created
                    restored = client.get(context_path, headers=headers).json()
                    self.assertEqual(restored["pending"]["requestId"], "r3")
                    self.assertEqual(len(restored["turns"]), 5)
                    cancel_path = context_path + "/cancel"
                    self.assertEqual(client.post(cancel_path, headers=headers, json={"requestId": "r3"}).status_code, 200)
                    self.assertEqual(client.post(cancel_path, headers=headers, json={"requestId": "r3"}).status_code, 200)
                    self.assertEqual(client.post(turn_path, headers=headers, json=pending).status_code, 409)
                    restored = client.get(context_path, headers=headers).json()
                    self.assertIsNone(restored["pending"])
                    self.assertEqual(len(restored["turns"]), 4)
                    self.assertEqual(client.post(cancel_path, headers=headers, json={"requestId": "r1"}).status_code, 409)
                    self.assertEqual(client.post(cancel_path, headers=headers, json={"requestId": "not-sent"}).status_code, 200)
                    self.assertEqual(client.post(turn_path, headers=headers,
                        json={"requestId": "not-sent", "body": "迟到的问题", "packId": None}).status_code, 409)
                    self.assertEqual(client.post(turn_path, headers=headers,
                        json={"requestId": "r4", "body": "新的问题", "packId": None}).status_code, 200)
                    retry = {"requestId": "r5", "body": "继续讨论", "packId": None}
                    with patch("app.ai.parent_assistant.routes.DeepSeekTextProvider", OfflineProvider):
                        self.assertEqual(client.post(turn_path, headers=headers, json=retry).status_code, 503)
                    self.assertEqual(client.post(turn_path, headers=headers, json=retry).status_code, 200)
                    restored = client.get(context_path, headers=headers).json()
                    self.assertIsNone(restored["pending"])
                    self.assertEqual(len(restored["turns"]), 8)
                    self.assertEqual(client.get("/v1/app/parent/dashboard", headers=headers).status_code, 200)
                c.execute("DELETE FROM child_access WHERE member_id='m' AND child_id='one'")
                with self.assertRaises(PermissionError):
                    session_context(c, "A" * 43, "one", sid)
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
