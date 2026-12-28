"""Isolated PostgreSQL and HTTP tests for authorized answer proposals."""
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

sys.path.insert(0, str(Path("software/server").resolve()))
from app.auth.passwords import hash_password
from app.questions.answers import question_inbox, submit_answer, review_inbox, review_answer, publish_answer
from app.ai.reader_qa.knowledge_export import export_knowledge
from app.ai.reader_qa.reviewed_knowledge import retrieve_reviewed_knowledge
from app.discussions.service import (discussion_candidates, open_discussion, list_discussions,
                                     send_message, discussion_messages, mark_read)
from device.reader.dialogue.evidence import retrieve_evidence


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class QuestionAnswerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True)
        cls.schema = "test_answers_" + uuid.uuid4().hex
        cls.conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        cls.conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(cls.schema)))
        try:
            for path in sorted(Path("software/server/db").glob("*.sql")):
                cls.conn.execute(path.read_text(encoding="utf8"), prepare=False)
        except Exception:
            cls.conn.execute("ROLLBACK")
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.conn.execute("SET search_path TO public")
        cls.conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(cls.schema)))
        cls.conn.close()

    def test_parent_evidence_and_http(self):
        c = self.conn
        password = hash_password("test-password")
        c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('other','other'),('t','t'),('reviewer','reviewer')")
        for account, token in [("p", "A"*43), ("other", "B"*43), ("t", "C"*43), ("reviewer", "R"*43)]:
            c.execute("""INSERT INTO account_password_credentials
                (id,account_id,algorithm,iterations,salt,password_digest)
                VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                (account, account, password.salt, password.password_digest))
            c.execute("""INSERT INTO app_sessions
                (id,account_id,password_credential_id,application,token_digest,expires_at)
                VALUES (%s,%s,%s,%s,%s,now()+interval '1 hour')""",
                (account, account, account, "teacher" if account == "t" else "parent",
                 hashlib.sha256(token.encode()).hexdigest()))
        c.execute("INSERT INTO families VALUES ('f','Family')")
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p')")
        c.execute("INSERT INTO children VALUES ('c','f','Child')")
        c.execute("INSERT INTO child_access VALUES ('m','c','f','guardian')")
        c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('d','boot')")
        c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('b','d','f')")
        c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','b','c','f')")
        manifest = json.dumps({"title": "Book", "bookId": "book", "editionId": "edition",
            "packRevision": 1, "segments": [{"segmentId": "s1", "page": 1,
            "text": "纸船漂向荷叶旁边。"}]}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(manifest).hexdigest()
        c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", (digest,))
        c.execute("""INSERT INTO story_pack_publications
            (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
            VALUES ('pack',%s,%s,'public','test',now()+interval '1 day')""", (manifest, digest))
        c.execute("""INSERT INTO question_requests
            (id,device_id,source_event_id,profile_id,child_id,family_id,pack_id,segment_id,question_text)
            VALUES ('q','d','event','profile','c','f','pack','s1','纸船漂向哪里')""")
        self.assertEqual(question_inbox(c, "parent", "A"*43)["items"][0]["page"], 1)
        self.assertEqual(question_inbox(c, "parent", "B"*43)["items"], [])
        c.execute("INSERT INTO classrooms(id,name) VALUES ('class','Class')")
        c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','t','class','teacher')")
        c.execute("INSERT INTO enrollments VALUES ('en','c','class','active')")
        c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
            VALUES ('fg','en','c','class','task_feedback','p'),
                   ('qg','en','c','class','question_text','p')""")
        c.execute("INSERT INTO tasks(id,class_id) VALUES ('task','class')")
        c.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
            VALUES ('task',1,'class','teach','pack','{}')""")
        c.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
            VALUES ('assign','task',1,'pack','class','c','en','fg')""")
        c.execute("""INSERT INTO question_requests
            (id,device_id,source_event_id,profile_id,child_id,family_id,pack_id,segment_id,question_text,assignment_id)
            VALUES ('qt','d','event2','profile','c','f','pack','s1','纸船漂向哪里','assign')""")
        c.execute("""INSERT INTO question_teacher_deliveries
            (id,question_id,child_id,family_id,pack_id,grant_id,enrollment_id,class_id)
            VALUES ('delivery','qt','c','f','pack','qg','en','class')""")
        self.assertEqual([q["id"] for q in question_inbox(c, "teacher", "C"*43)["items"]], ["qt"])
        candidates = discussion_candidates(c, "A"*43)["items"]
        self.assertEqual(set(candidates[0]), {"kind", "source_id", "teacher_id", "nickname",
                                               "class_name", "title", "question"})
        self.assertEqual({(x["kind"], x["source_id"]) for x in candidates}, {("task", "assign"), ("question", "qt")})
        task_thread = open_discussion(c, "A"*43, "task", "assign", "t")["id"]
        question_thread = open_discussion(c, "A"*43, "question", "qt", "t")["id"]
        self.assertNotEqual(task_thread, question_thread)
        self.assertEqual(open_discussion(c, "A"*43, "task", "assign", "t")["id"], task_thread)
        self.assertEqual({x["id"] for x in list_discussions(c, "teacher", "C"*43)["items"]},
                         {task_thread, question_thread})
        for preview in list_discussions(c, "teacher", "C"*43)["items"]:
            self.assertEqual(set(preview), {"id", "kind", "nickname", "class_name", "title", "unread"})
        self.assertEqual(list_discussions(c, "parent", "B"*43)["items"], [])
        with self.assertNoLogs("app.discussions", level="DEBUG"):
            self.assertEqual(send_message(c, "parent", "A"*43, task_thread, "m1", "谢谢老师")["sequence"], 1)
        self.assertEqual(send_message(c, "parent", "A"*43, task_thread, "m1", "谢谢老师")["sequence"], 1)
        self.assertEqual(c.execute("""SELECT count(*) FROM changes
            WHERE kind='discussion' AND resource_id=%s AND scope_id='account:t'""", (task_thread,)).fetchone()[0], 1)
        from app.worker.notifications import deliver_one
        self.assertEqual(deliver_one(c), "delivered")
        self.assertEqual(c.execute("""SELECT count(*) FROM account_notifications WHERE account_id='t'""").fetchone()[0], 1)
        with self.assertRaises(RuntimeError):
            send_message(c, "parent", "A"*43, task_thread, "m1", "改写")
        unread = {x["id"]: x["unread"] for x in list_discussions(c, "teacher", "C"*43)["items"]}
        self.assertEqual(unread, {task_thread: 1, question_thread: 0})
        self.assertEqual(mark_read(c, "teacher", "C"*43, task_thread, 1)["sequence"], 1)
        self.assertEqual(mark_read(c, "teacher", "C"*43, task_thread, 0)["sequence"], 1)
        send_message(c, "teacher", "C"*43, task_thread, "m2", "不客气")
        self.assertEqual(c.execute("SELECT count(*) FROM question_answer_drafts").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT count(*) FROM reviewed_reader_knowledge").fetchone()[0], 0)
        self.assertEqual({x["id"]: x["unread"] for x in list_discussions(c, "parent", "A"*43)["items"]}[task_thread], 1)
        page = discussion_messages(c, "parent", "A"*43, task_thread)
        self.assertEqual([x["mine"] for x in page["items"]], [True, False])
        self.assertEqual(discussion_messages(c, "parent", "A"*43, task_thread, 1)["items"][0]["body"], "不客气")
        with self.assertRaises(PermissionError):
            discussion_messages(c, "parent", "B"*43, task_thread)
        with self.assertRaises(ValueError):
            mark_read(c, "parent", "A"*43, task_thread, 3)
        from fastapi.testclient import TestClient
        from app.main import app
        url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + self.schema)
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            headers = {"Authorization": "Bearer " + "C"*43}
            path = "/v1/app/teacher/discussions/" + task_thread
            self.assertEqual(client.get(path + "/messages?after=1", headers=headers).json()["items"][0]["body"], "不客气")
            self.assertEqual(client.post(path + "/read", headers=headers, json={"sequence": 2}).json()["sequence"], 2)
            self.assertEqual(client.post(path + "/messages", headers=headers,
                json={"clientId": "m2", "body": "不客气"}).json()["sequence"], 2)
        with self.assertRaises(PermissionError):
            open_discussion(c, "A"*43, "question", "q", "t")
        with self.assertRaises(PermissionError):
            submit_answer(c, "teacher", "C"*43, "q", 0, "荷叶旁", "荷叶旁边")
        self.assertEqual(submit_answer(c, "teacher", "C"*43, "qt", 0, "荷叶旁", "荷叶旁边")["revision"], 1)
        self.assertEqual(submit_answer(c, "parent", "A"*43, "qt", 1, "荷叶旁边", "荷叶旁边")["revision"], 2)
        self.assertEqual(review_inbox(c, "parent", "R"*43)["items"], [])
        c.execute("INSERT INTO question_reviewers(account_id,family_id) VALUES ('reviewer','f'),('p','f')")
        pending = review_inbox(c, "parent", "R"*43)["items"]
        draft_id = next(x["draftId"] for x in pending if x["questionId"] == "qt")
        with self.assertRaises(PermissionError):
            review_answer(c, "parent", "A"*43, draft_id, "approved", "")
        with self.assertRaises(ValueError):
            review_answer(c, "parent", "R"*43, draft_id, "rejected", "")
        review_answer(c, "parent", "R"*43, draft_id, "rejected", "请补充完整答案")
        self.assertEqual(next(x for x in question_inbox(c, "parent", "A"*43)["items"]
                              if x["id"] == "qt")["status"], "rejected")
        with self.assertRaises(RuntimeError):
            review_answer(c, "parent", "R"*43, draft_id, "approved", "")
        revised = submit_answer(c, "parent", "A"*43, "qt", 2, "纸船漂向荷叶旁边。", "荷叶旁边")
        review_answer(c, "parent", "R"*43, revised["draftId"], "approved", "")
        self.assertEqual(c.execute("SELECT count(*) FROM question_answer_reviews").fetchone()[0], 2)
        self.assertEqual(c.execute("SELECT count(*) FROM reviewed_reader_knowledge").fetchone()[0], 0)
        with self.assertRaises(PermissionError):
            publish_answer(c, "parent", "R"*43, draft_id, ["纸船去哪里"], True)
        with self.assertRaises(ValueError):
            publish_answer(c, "parent", "R"*43, revised["draftId"], ["纸船去哪里"], False)
        published = publish_answer(c, "parent", "R"*43, revised["draftId"],
                                   ["纸船去哪里", "纸船漂向哪里"], True)
        self.assertEqual(published, publish_answer(c, "parent", "R"*43, revised["draftId"],
                                                  ["纸船去哪里", "纸船漂向哪里"], True))
        with self.assertRaises(RuntimeError):
            publish_answer(c, "parent", "R"*43, revised["draftId"], ["另一问题"], True)
        exported = export_knowledge(c, "pack", json.loads(manifest))
        self.assertEqual(exported["entries"][0]["segmentId"], "s1")
        device_answer = retrieve_evidence(json.loads(manifest)["segments"], exported["entries"],
            query="纸船漂向哪里", current_segment_id="s1", book_id="book", edition_id="edition")
        self.assertEqual(device_answer.answer, "纸船漂向荷叶旁边。")
        self.assertEqual(retrieve_reviewed_knowledge(c, "pack", "s1", "纸船漂向哪里").answer, "纸船漂向荷叶旁边。")
        c.execute("INSERT INTO story_packs VALUES ('other-pack','other-book','edition',1,%s)", (digest,))
        self.assertIsNone(retrieve_reviewed_knowledge(c, "other-pack", "s1", "纸船漂向哪里").answer)
        c.execute("UPDATE question_reviewers SET revoked_at=now() WHERE account_id='reviewer'")
        self.assertEqual(review_inbox(c, "parent", "R"*43)["items"], [])
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = "/v1/parent/enrollments/en/revoke-question"
            self.assertEqual(client.post(path, headers={"Authorization": "Bearer " + "B"*43}).status_code, 403)
            self.assertEqual(client.post(path, headers={"Authorization": "Bearer " + "A"*43}).status_code, 200)
            self.assertEqual(client.post(path, headers={"Authorization": "Bearer " + "A"*43}).status_code, 200)
            self.assertEqual(client.get("/v1/app/teacher/discussions/" + question_thread + "/messages",
                headers={"Authorization": "Bearer " + "C"*43}).status_code, 403)
        self.assertEqual(question_inbox(c, "teacher", "C"*43)["items"], [])
        self.assertEqual([x["id"] for x in list_discussions(c, "teacher", "C"*43)["items"]], [task_thread])
        self.assertEqual(discussion_messages(c, "teacher", "C"*43, task_thread)["items"][0]["body"], "谢谢老师")
        with self.assertRaises(PermissionError):
            discussion_messages(c, "teacher", "C"*43, question_thread)
        with self.assertRaises(PermissionError):
            send_message(c, "teacher", "C"*43, question_thread, "m3", "不应发送")
        with self.assertRaises(PermissionError):
            submit_answer(c, "teacher", "C"*43, "qt", 2, "荷叶旁", "荷叶旁边")
        with self.assertRaises(PermissionError):
            submit_answer(c, "parent", "B"*43, "q", 0, "荷叶旁", "荷叶旁边")
        with self.assertRaises(ValueError):
            submit_answer(c, "parent", "A"*43, "q", 0, "荷叶旁", "海边")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            headers = {"Authorization": "Bearer " + "A"*43}
            path = "/v1/app/parent/questions/q/drafts"
            body = {"expectedRevision": 0, "answer": "漂向荷叶旁边。", "quote": "荷叶旁边"}
            self.assertEqual(client.post(path, headers=headers, json=body).json()["status"], "pending")
            self.assertEqual(client.post(path, headers=headers, json=body).status_code, 409)
            self.assertEqual(client.get("/v1/app/teacher/questions", headers=headers).status_code, 401)
        self.assertEqual(c.execute("SELECT count(*) FROM reviewed_reader_knowledge").fetchone()[0], 1)
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m2','f','other')")
        c.execute("INSERT INTO child_access VALUES ('m2','c','f','guardian')")
        c.execute("DELETE FROM child_access WHERE member_id='m'")
        self.assertEqual(question_inbox(c, "parent", "A"*43)["items"], [])
        with self.assertRaises(PermissionError):
            submit_answer(c, "parent", "A"*43, "q", 1, "荷叶旁", "荷叶旁边")
