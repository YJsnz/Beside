import hashlib
import json
import os
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.conninfo import make_conninfo
from software.server.app.auth.passwords import hash_password


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class NarrationRulesTests(unittest.TestCase):
    def test_class_rules_and_completed_prerequisites(self):
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "narration_test_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for p in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(p.read_text(encoding="utf8"), prepare=False)
                pw = hash_password("test-password")
                for account, token in (("teacher", "A"), ("other", "B")):
                    c.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (account, account))
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                        (account, account, pw.salt, pw.password_digest))
                    c.execute("""INSERT INTO app_sessions(id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'teacher',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256((token*43).encode()).hexdigest()))
                c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级')")
                c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','teacher','class','teacher')")
                for pack in ("basic", "detail", "thinking", "wrong"):
                    manifest = {"bookId": "other" if pack == "wrong" else "book", "editionId": pack,
                                "packRevision": 1, "segments": [{"segmentId": "s1", "page": 1,
                                "text": "测试正文", "audio": {"asset": "a.wav", "startMs": 0, "endMs": 1000}}]}
                    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
                    digest = hashlib.sha256(raw).hexdigest()
                    c.execute("INSERT INTO story_packs VALUES (%s,%s,%s,1,%s)",
                              (pack, manifest["bookId"], pack, digest))
                    c.execute("""INSERT INTO story_pack_publications(pack_id,manifest_bytes,manifest_sha256,
                        visibility,review_reference,expires_at) VALUES (%s,%s,%s,'public','review',now()+interval '1 day')""",
                        (pack, raw, digest))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO enrollments VALUES ('en','child','class','active')")
                c.execute("INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by) VALUES ('g','en','child','class','task_feedback','teacher')")
                c.execute("INSERT INTO tasks(id,class_id) VALUES ('task','class')")
                c.execute("INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules) VALUES ('task',1,'class','teach','basic','{\"segmentIds\":[\"s1\"]}')")
                c.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                    VALUES ('a','task',1,'basic','class','child','en','g')""")
                import sys
                sys.path.insert(0, str(Path("software/server").resolve()))
                from app.main import app
                from app.assignments.narration_rules import allowed_modes
                from fastapi.testclient import TestClient
                with patch.dict(os.environ, {"DATABASE_URL": make_conninfo(base, options="-c search_path="+schema)}), TestClient(app) as client:
                    auth = {"Authorization": "Bearer "+"A"*43}
                    other = {"Authorization": "Bearer "+"B"*43}
                    path = "/v1/teacher/classes/class/narration-rules"
                    body = dict(detailPackId="detail", thinkingPackId="thinking", detailRequires="basic",
                                thinkingRequires="detail", enabled=True, expectedRevision=0)
                    self.assertEqual(client.get(path, headers=other).status_code, 403)
                    self.assertEqual(client.put(path+"/basic", headers=auth, json=dict(body, detailPackId="wrong")).status_code, 400)
                    result = client.put(path+"/basic", headers=auth, json=body)
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(client.put(path+"/basic", headers=auth, json=body).status_code, 409)
                    with c.cursor(row_factory=dict_row) as cur:
                        self.assertEqual(allowed_modes(cur, "class", "child", "basic"), {"basic": "basic"})
                        c.execute("UPDATE assignments SET status='completed' WHERE id='a'")
                        self.assertEqual(allowed_modes(cur, "class", "child", "basic"), {"basic": "basic", "detail": "detail"})
                        self.assertEqual(allowed_modes(cur, "class", "other", "basic"), {"basic": "basic"})
                    self._verify_device_flow(c, client)
                    disabled = client.put(path+"/basic", headers=auth, json=dict(body, enabled=False, expectedRevision=1))
                    self.assertEqual(disabled.status_code, 200, disabled.text)
                    with c.cursor(row_factory=dict_row) as cur:
                        self.assertEqual(allowed_modes(cur, "class", "child", "basic"), {})
                    from app.assignments.narration_rules import permits_pack
                    self.assertFalse(permits_pack(c, "profile", "detail"))
            finally:
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def _verify_device_flow(self, c, client):
        from contextlib import closing
        from datetime import datetime, timedelta, timezone
        from app.assignments.narration_rules import permits_pack
        from app.devices.credentials import issue_device_credential
        from app.sync.reader_snapshot import reader_snapshot
        from app.reading.events import receive_batch
        from app.reading.routes import allow_free_pack
        from device.reader.sync.replica import SyncReplica
        from device.reader.sync.reader_access import ReplicaReaderAccess
        from device.reader.planner.edition_access import EditionAccess, EditionScope
        from device.reader.runtime import ReaderRuntime
        from device.reader.sync.book_tags import BookTagBinding
        from unittest.mock import Mock
        c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('device','factory')")
        c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('binding','device','f')")
        c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','binding','child','f')")
        token = issue_device_credential(c, "device", "binding", expires_at=datetime.now(timezone.utc)+timedelta(hours=2))
        headers = {"Authorization": "Bearer "+token}
        c.execute("UPDATE assignments SET status='reading' WHERE id='a'")
        self.assertFalse(permits_pack(c, "profile", "detail"))
        self.assertEqual(client.get("/v1/packs/detail/manifest?profile_id=profile", headers=headers).status_code, 404)
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('guardian','f','teacher')")
        c.execute("INSERT INTO child_access VALUES ('guardian','child','f','guardian')")
        c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
            VALUES ('old-share','en','child','class','question_text','teacher')""")
        snapshot = reader_snapshot(c, token)
        grant = next(x["value"] for x in snapshot["changes"] if x["kind"] == "grant" and x["id"] == "a")
        self.assertEqual(grant["teacherGrantId"], "old-share")
        c.execute("UPDATE class_grants SET revoked_at=now() WHERE id='old-share'")
        c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
            VALUES ('new-share','en','child','class','question_text','teacher')""")
        for event, consent, shared in (("old-question", "old-share", False), ("new-question", "new-share", True)):
            response = client.post("/v1/questions", headers=headers, json={"source_event_id": event,
                "profile_id": "profile", "pack_id": "basic", "segment_id": "s1", "question_text": "为什么？",
                "assignment_id": "a", "teacher_grant_id": consent})
            self.assertEqual(response.status_code, 200, response.text)
            count = c.execute("""SELECT count(*) FROM question_teacher_deliveries d JOIN question_requests q
                ON q.id=d.question_id WHERE q.source_event_id=%s""", (event,)).fetchone()[0]
            self.assertEqual(count, int(shared))
        c.execute("UPDATE assignments SET status='completed' WHERE id='a'")
        self.assertTrue(permits_pack(c, "profile", "detail"))
        self.assertFalse(permits_pack(c, "profile", "thinking"))
        self.assertEqual(client.get("/v1/packs/detail/manifest?profile_id=profile", headers=headers).status_code, 200)
        self.assertEqual(client.get("/v1/packs/thinking/manifest?profile_id=profile", headers=headers).status_code, 404)
        with closing(SyncReplica(":memory:", scope="binding")) as replica:
            replica.apply(reader_snapshot(c, token))
            access = ReplicaReaderAccess(replica)
            self.assertEqual({g.narration_mode for g in access.grants()}, {"basic", "detail"})
            gate = EditionAccess(replica)
            detail = EditionScope("child", "book", "detail", 1, "detail")
            thinking = EditionScope("child", "book", "thinking", 1, "thinking")
            self.assertTrue(gate.allowed(detail))
            self.assertFalse(gate.allowed(thinking))
            registry = Mock()
            registry.resolve.return_value = BookTagBinding("book", "basic", "basic")
            runtime = ReaderRuntime(registry, authorize_child=access.authorize_child,
                resolve_access=access.resolve_access, reader_factory=Mock(), pending_store=None, source_access=access)
            runtime.select_child("child")
            self.assertEqual(runtime.scan(b"1234"), "source_choice_required")
            self.assertEqual(len(runtime._source_menu), 2)
            self.assertTrue(any("细节" in runtime.source_move(1) for _ in range(2)))
            runtime.source_cancel()
            now = datetime.now(timezone.utc).isoformat()
            def event(seq, kind, payload, session="partial"):
                return dict(event_id=session+str(seq), session_id=session, profile_id="profile",
                            seq=seq, kind=kind, occurred_at=now, payload=payload)
            events = [event(1, "started", {"pack_id": "detail"}),
                      event(2, "coverage", {"segment_id": "s1", "start_ms": 0, "end_ms": 500}),
                      event(3, "ended", {"segment_id": "s1", "offset_ms": 500, "effective_ms": 500})]
            result = receive_batch(c, "device", events, allow_free_pack=allow_free_pack)
            self.assertEqual([r["status"] for r in result], ["accepted"]*3, result)
            self.assertFalse(permits_pack(c, "profile", "thinking"))
            events = [event(1, "started", {"pack_id": "detail"}, "rest"),
                      event(2, "coverage", {"segment_id": "s1", "start_ms": 500, "end_ms": 1000}, "rest"),
                      event(3, "ended", {"segment_id": "s1", "offset_ms": 1000, "effective_ms": 500}, "rest")]
            result = receive_batch(c, "device", events, allow_free_pack=allow_free_pack)
            self.assertEqual([r["status"] for r in result], ["accepted"]*3, result)
            self.assertTrue(permits_pack(c, "profile", "thinking"))
            replica.apply(reader_snapshot(c, token, replica.cursor))
            self.assertTrue(gate.allowed(thinking))
            self.assertEqual({g.narration_mode for g in access.grants()}, {"basic", "detail", "thinking"})
            c.execute("UPDATE class_grants SET revoked_at=now() WHERE id='g'")
            self.assertFalse(permits_pack(c, "profile", "detail"))
            replica.apply(reader_snapshot(c, token, replica.cursor))
            self.assertFalse(gate.allowed(detail))
            self.assertFalse(gate.allowed(thinking))
            self.assertEqual(access.grants(), ())
