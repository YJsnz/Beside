"""M1-06: offline question, discussion, review and device knowledge regression."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "software/server", ROOT / "tests"):
    sys.path.insert(0, str(directory))

import test_question_intake as fixtures
from test_question_end_to_end import _TestClientResponse
from app.auth.passwords import hash_password
from app.ai.reader_qa.knowledge_export import export_knowledge
from app.ai.reader_qa.reviewed_knowledge import publish_reviewed_knowledge
from app.main import app
from device.reader.dialogue.evidence import retrieve_evidence
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_sync import QuestionContext, QuestionSyncClient, NetworkError
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class M106ClosureTests(unittest.TestCase):
    def test_offline_review_and_discussion(self):
        fixture = fixtures.QuestionIntakeIntegrationTests("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        conn = fixture.conn
        for path in sorted((ROOT / "software/server/db").glob("*.sql")):
            if path.name not in fixtures.MIGRATIONS:
                conn.execute(path.read_text(encoding="utf8"), prepare=False)
        context, pack, assignment = fixture._setup_assignment_pack()
        # The intake fixture uses a teacher for its synthetic feedback grant.
        # Real family consent is issued by the child's guardian.
        conn.execute("UPDATE class_grants SET given_by=%s WHERE id=%s",
                     (context["guardian_account_id"], assignment["feedback_grant_id"]))
        question_grant = fixture._insert_class_grant(assignment["enrollment_id"], context["child_id"],
            assignment["class_id"], "question_text", given_by=context["guardian_account_id"])
        reviewer = fixture._create_account()
        password = hash_password("synthetic-password")

        def session(account, role):
            token = secrets.token_urlsafe(32)
            conn.execute("""INSERT INTO account_password_credentials
                (id,account_id,algorithm,iterations,salt,password_digest)
                VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                (account, account, password.salt, password.password_digest))
            conn.execute("""INSERT INTO app_sessions
                (id,account_id,password_credential_id,application,token_digest,expires_at)
                VALUES (%s,%s,%s,%s,%s,now()+interval '1 hour')""",
                (account, account, account, role, hashlib.sha256(token.encode()).hexdigest()))
            return {"Authorization": "Bearer " + token}

        parent = session(context["guardian_account_id"], "parent")
        teacher = session(assignment["teacher_account_id"], "teacher")
        review = session(reviewer, "parent")
        conn.execute("INSERT INTO question_reviewers(account_id,family_id) VALUES (%s,%s)",
                     (reviewer, context["family_id"]))
        raw = conn.execute("SELECT manifest_bytes FROM story_pack_publications WHERE pack_id=%s", (pack,)).fetchone()[0]
        manifest = json.loads(bytes(raw))
        source = manifest["segments"][0]["text"]
        publish_reviewed_knowledge(conn, "initial", pack, "seg-1", source, source, "Fixture answer",
                                   ["Known question"], "fixture-review")
        self.assertEqual(retrieve_evidence(manifest["segments"], export_knowledge(conn, pack, manifest)["entries"],
            query="Known question", current_segment_id="seg-1", book_id=manifest["bookId"],
            edition_id=manifest["editionId"]).answer, "Fixture answer")
        self.assertIsNone(retrieve_evidence(manifest["segments"], export_knowledge(conn, pack, manifest)["entries"],
            query="Unknown question", current_segment_id="seg-1", book_id=manifest["bookId"],
            edition_id=manifest["editionId"]).answer)

        store = PendingQuestionStore(str(Path(fixture.tempdir.name) / "closure.sqlite3"))
        self.addCleanup(store.close)
        store.enqueue("event", context["child_id"], manifest["bookId"], manifest["editionId"], "seg-1", "Unknown question")
        scope = QuestionContext(context["child_id"], manifest["bookId"], manifest["editionId"],
                                "seg-1", context["profile_id"], pack, assignment["assignment_id"],
                                teacher_grant_id=question_grant)
        url = make_conninfo(fixture.url, options="-c search_path=" + fixture.schema)
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as http:
            attempts = []

            def transport(method, address, headers, body, timeout):
                attempts.append(body)
                if len(attempts) == 1:
                    raise OSError("offline")
                response = http.request(method, "/v1/questions", headers=headers, content=body)
                if len(attempts) == 2:
                    self.assertEqual(response.status_code, 200)
                    raise OSError("lost acknowledgement")
                return _TestClientResponse(response)

            client = QuestionSyncClient("https://sync.example.test", lambda: context["token"], transport=transport, store=store)
            def sync():
                return client.sync_once(child_id=scope.child_id, book_id=scope.book_id, edition_id=scope.edition_id,
                    segment_id=scope.segment_id, contexts={"event": scope})
            for _ in range(2):
                with self.assertRaises(NetworkError):
                    sync()
                self.assertTrue(store.get("event").is_pending)
            result = sync()
            self.assertEqual(result.duplicate_ids, ["event"])
            self.assertEqual(len(set(attempts)), 1)
            qid = result.question_ids["event"]
            self.assertTrue(store.get("event").is_confirmed)
            thread = http.post("/v1/app/parent/discussions", headers=parent, json={"kind": "question",
                "sourceId": qid, "teacherId": assignment["teacher_account_id"]}).json()["id"]
            task = http.post("/v1/app/parent/discussions", headers=parent, json={"kind": "task",
                "sourceId": assignment["assignment_id"], "teacherId": assignment["teacher_account_id"]}).json()["id"]
            path = "/v1/app/teacher/discussions/" + thread
            self.assertEqual(http.post(path + "/messages", headers=teacher,
                json={"clientId": "msg", "body": "A discussion only"}).status_code, 200)
            self.assertIsNone(retrieve_evidence(manifest["segments"], export_knowledge(conn, pack, manifest)["entries"],
                query="Unknown question", current_segment_id="seg-1", book_id=manifest["bookId"],
                edition_id=manifest["editionId"]).answer)
            draft = http.post("/v1/app/teacher/questions/" + qid + "/drafts", headers=teacher,
                json={"expectedRevision": 0, "answer": "Reviewed answer", "quote": source}).json()["draftId"]
            review_path = "/v1/app/parent/question-reviews/" + draft
            self.assertEqual(http.post(review_path, headers=review,
                json={"decision": "approved", "reason": ""}).status_code, 200)
            self.assertEqual(http.post(review_path + "/publish", headers=review,
                json={"questions": ["Unknown question"], "privacyConfirmed": True}).status_code, 200)
            answer = retrieve_evidence(manifest["segments"], export_knowledge(conn, pack, manifest)["entries"],
                query="Unknown question", current_segment_id="seg-1", book_id=manifest["bookId"],
                edition_id=manifest["editionId"])
            self.assertEqual(answer.answer, "Reviewed answer")
            self.assertEqual(http.post("/v1/parent/enrollments/" + assignment["enrollment_id"] + "/revoke-question",
                headers=parent).status_code, 200)
            self.assertEqual(http.get(path + "/messages", headers=teacher).status_code, 403)
            self.assertEqual(http.get("/v1/app/teacher/discussions/" + task + "/messages", headers=teacher).status_code, 200)
