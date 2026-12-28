"""Classroom lifecycle over the formal API and isolated PostgreSQL."""
import hashlib
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile
import unittest

import test_p0_formal_closure as closure


@unittest.skipUnless(closure.fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class ClassroomFlowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = closure.FormalClosureTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture.f

    def account(self, name, role):
        from app.auth.passwords import hash_password
        password = hash_password("test-password")
        self.f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (name, name))
        self.f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
            (name, name, password.salt, password.password_digest))
        login = self.f.client.post("/v1/auth/" + role + "/login",
                                   json={"auth_subject": name, "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        return {"Authorization": "Bearer " + login.json()["token"]}

    def test_class_tiers_are_independent_and_revision_scoped(self):
        teacher = self.account("teacher", "teacher")
        other = self.account("other", "teacher")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        created = self.f.client.post("/v1/teacher/classes", headers=dict(teacher, **{"Idempotency-Key": "tiers1"}),
                                    json={"name": "测试班"})
        self.assertEqual(created.status_code, 200, created.text)
        path = "/v1/teacher/classes/" + created.json()["classId"] + "/tiers"
        self.assertEqual(self.f.client.get(path, headers=other).status_code, 403)
        self.assertEqual(self.f.client.get(path, headers=teacher).json()["items"], [])
        for tier, difficulty, minutes, count in [("basic", 1, 10, 1), ("advanced", 3, 20, 2), ("high", 5, 30, 3)]:
            body = {"expectedRevision": 0, "difficulty": difficulty, "targetMinutes": minutes, "questionCount": count}
            response = self.f.client.put(path + "/" + tier, headers=teacher, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["revision"], 1)
            self.assertEqual(self.f.client.put(path + "/" + tier, headers=teacher, json=body).status_code, 409)
        body = {"expectedRevision": 1, "difficulty": 2, "targetMinutes": 12, "questionCount": 0}
        self.assertEqual(self.f.client.put(path + "/basic", headers=other, json=body).status_code, 403)
        self.assertEqual(self.f.client.put(path + "/basic", headers=teacher, json=body).json()["revision"], 2)
        self.assertEqual(self.f.client.put(path + "/basic", headers=teacher,
                                          json={**body, "difficulty": 6}).status_code, 400)
        self.assertEqual(self.f.client.put(path + "/unknown", headers=teacher, json=body).status_code, 400)
        items = self.f.client.get(path, headers=teacher).json()["items"]
        self.assertEqual([(i["tier"], i["revision"], i["difficulty"]) for i in items],
                         [("basic", 2, 2), ("advanced", 1, 3), ("high", 1, 5)])

    def test_qualified_teacher_creates_class_and_rotates_invite(self):
        teacher = self.account("teacher", "teacher")
        headers = dict(teacher, **{"Idempotency-Key": "createclass1"})
        body = {"name": "测试班"}
        self.assertEqual(self.f.client.post("/v1/teacher/classes", headers=headers, json=body).status_code, 403)
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        created = self.f.client.post("/v1/teacher/classes", headers=headers, json=body)
        self.assertEqual(created.status_code, 200, created.text)
        class_id = created.json()["classId"]
        self.assertEqual(self.f.client.post("/v1/teacher/classes", headers=headers, json=body).json(), created.json())
        self.assertEqual(self.f.client.post("/v1/teacher/classes", headers=headers, json={"name": "其他班"}).status_code, 409)
        path = "/v1/teacher/classes/" + class_id + "/invite"
        first = self.f.client.post(path, headers=teacher)
        second = self.f.client.post(path, headers=teacher)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotEqual(first.json()["code"], second.json()["code"])
        digest = hashlib.sha256(first.json()["code"].encode()).hexdigest()
        self.assertIsNotNone(self.f.conn.execute(
            "SELECT revoked_at FROM class_invites WHERE token_digest=%s", (digest,)).fetchone()[0])
        self.assertEqual(self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["id"], class_id)

    def test_enrollment_approval_leave_and_rejoin(self):
        teacher = self.account("teacher", "teacher")
        parent = self.account("parent", "parent")
        other = self.account("other", "teacher")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        created = self.f.client.post("/v1/teacher/classes",
            headers=dict(teacher, **{"Idempotency-Key": "class1"}), json={"name": "测试班"})
        self.assertEqual(created.status_code, 200, created.text)
        class_id = created.json()["classId"]
        invite = self.f.client.post("/v1/teacher/classes/" + class_id + "/invite", headers=teacher).json()["code"]
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "family1"}),
                                    json={"family_label": "家庭", "child_nickname": "孩子"})
        self.assertEqual(family.status_code, 201, family.text)
        child = family.json()["child_id"]
        body = {"childId": child, "code": invite, "purposes": ["task_feedback"]}
        request = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body)
        self.assertEqual(request.status_code, 200, request.text)
        enrollment = request.json()["enrollmentId"]
        self.assertEqual(request.json()["status"], "pending")
        self.assertEqual(self.f.client.post("/v1/parent/enrollments", headers=parent, json=body).json(), request.json())
        self.assertEqual(self.f.client.post("/v1/parent/enrollments", headers=parent,
            json=dict(body, purposes=["task_feedback", "question_text"])).status_code, 409)
        decision = "/v1/teacher/enrollments/" + enrollment + "/decision"
        self.assertEqual(self.f.client.post(decision, headers=other, json={"approved": True}).status_code, 403)
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": True}).status_code, 200)
        roster = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["enrollments"]
        self.assertEqual(roster[0]["status"], "active")
        self.assertEqual(self.f.client.post("/v1/parent/enrollments/" + enrollment + "/leave", headers=parent).status_code, 200)
        self.assertEqual(self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["enrollments"], [])
        new = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body)
        self.assertEqual(new.status_code, 200, new.text)
        self.assertNotEqual(new.json()["enrollmentId"], enrollment)
        self.assertIsNotNone(self.f.conn.execute("SELECT revoked_at FROM class_grants WHERE enrollment_id=%s",
                                                (enrollment,)).fetchone()[0])
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": True}).status_code, 409)

    def test_rejected_application_never_becomes_active(self):
        teacher = self.account("teacher", "teacher")
        parent = self.account("parent", "parent")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        classroom = self.f.client.post("/v1/teacher/classes", headers=dict(teacher, **{"Idempotency-Key": "class2"}),
                                       json={"name": "另一班"}).json()["classId"]
        code = self.f.client.post("/v1/teacher/classes/" + classroom + "/invite", headers=teacher).json()["code"]
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "family2"}),
                                    json={"family_label": "家庭", "child_nickname": "孩子"}).json()
        application = self.f.client.post("/v1/parent/enrollments", headers=parent,
            json={"childId": family["child_id"], "code": code, "purposes": ["task_feedback"]}).json()
        enrollment = application["enrollmentId"]
        decision = "/v1/teacher/enrollments/" + enrollment + "/decision"
        self.assertEqual(self.f.client.post(decision, headers=parent, json={"approved": True}).status_code, 401)
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": False}).status_code, 200)
        self.assertEqual(self.f.client.post(decision, headers=teacher, json={"approved": True}).status_code, 409)
        self.assertEqual(self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()["classes"][0]["enrollments"], [])
        self.assertEqual(self.f.conn.execute("SELECT count(*) FROM class_grants WHERE enrollment_id=%s AND revoked_at IS NULL",
                                             (enrollment,)).fetchone()[0], 0)

    def test_rejoin_cannot_reuse_old_task_consent(self):
        from content.storypack.compiler.build_sample import build_sample
        teacher = self.account("teacher", "teacher")
        parent = self.account("parent", "parent")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        classroom = self.f.client.post("/v1/teacher/classes", headers=dict(teacher, **{"Idempotency-Key": "class3"}),
                                       json={"name": "测试班"}).json()["classId"]
        code = self.f.client.post("/v1/teacher/classes/" + classroom + "/invite", headers=teacher).json()["code"]
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "family3"}),
                                    json={"family_label": "家庭", "child_nickname": "孩子"}).json()
        body = {"childId": family["child_id"], "code": code, "purposes": ["task_feedback"]}
        def apply_and_approve():
            result = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body)
            self.assertEqual(result.status_code, 200, result.text)
            enrollment = result.json()["enrollmentId"]
            decision = self.f.client.post("/v1/teacher/enrollments/" + enrollment + "/decision",
                                          headers=teacher, json={"approved": True})
            self.assertEqual(decision.status_code, 200, decision.text)
            return enrollment
        old = apply_and_approve()
        with tempfile.TemporaryDirectory() as directory:
            import json, zipfile
            archive = Path(directory) / "sample.zip"
            build_sample(output_path=archive)
            with zipfile.ZipFile(archive) as z:
                manifest = json.loads(z.read("manifest.json"))
            pack, _ = self.f._insert_pack(manifest=manifest)
        def publish(key):
            return self.f.client.post("/v1/teacher/tasks", headers=teacher,
                json={"classId": classroom, "packId": pack, "requestKey": key})
        tier_path = "/v1/teacher/classes/" + classroom + "/tiers/basic"
        tier = {"expectedRevision": 0, "difficulty": 1, "targetMinutes": 10, "questionCount": 2}
        self.assertEqual(self.f.client.put(tier_path, headers=teacher, json=tier).status_code, 200)
        task_body = {"classId": classroom, "packId": pack, "requestKey": "first", "tier": "basic", "tierRevision": 1}
        first = self.f.client.post("/v1/teacher/tasks", headers=teacher, json=task_body)
        self.assertEqual(first.status_code, 200, first.text)
        policy = self.f.conn.execute("SELECT rules->'tierPolicy' FROM task_revisions WHERE task_id=%s",
                                     (first.json()["taskId"],)).fetchone()[0]
        self.assertEqual(policy["questionCount"], 2)
        self.assertEqual(self.f.client.put(tier_path, headers=teacher,
            json={**tier, "expectedRevision": 1, "questionCount": 3}).status_code, 200)
        self.assertEqual(self.f.client.post("/v1/teacher/tasks", headers=teacher, json=task_body).json(), first.json())
        self.assertEqual(self.f.client.post("/v1/teacher/tasks", headers=teacher,
            json={**task_body, "requestKey": "stale"}).status_code, 409)
        leave = self.f.client.post("/v1/parent/enrollments/" + old + "/leave", headers=parent)
        self.assertEqual(leave.status_code, 200, leave.text)
        self.assertEqual(publish("afterleave").status_code, 403)
        pending = self.f.client.post("/v1/parent/enrollments", headers=parent, json=body).json()["enrollmentId"]
        self.assertNotEqual(old, pending)
        self.assertEqual(publish("pending").status_code, 403)
        approved = self.f.client.post("/v1/teacher/enrollments/" + pending + "/decision",
                                      headers=teacher, json={"approved": True})
        self.assertEqual(approved.status_code, 200, approved.text)
        second = publish("second")
        self.assertEqual(second.status_code, 200, second.text)
        grants = self.f.conn.execute("""SELECT a.enrollment_id,g.revoked_at FROM assignments a
            JOIN class_grants g ON g.id=a.feedback_grant_id ORDER BY a.enrollment_id""").fetchall()
        self.assertEqual(len(grants), 2)
        self.assertIsNotNone(dict(grants)[old])
        self.assertIsNone(dict(grants)[pending])

    def test_new_family_device_class_and_reader_closure(self):
        import json
        from app.pairing.credentials import issue_factory_credential
        from app.ai.reader_qa.reviewed_knowledge import publish_reviewed_knowledge
        from content.storypack.compiler.build_sample import build_sample
        from device.reader.pairing import PairingClient, load_credential
        from device.reader.sync.authorized_journal import AuthorizedJournalView
        from device.reader.sync.change_pull import ChangePullClient
        from device.reader.sync.https_client import ReadingHttpsClient
        from device.reader.sync.reader_access import ReplicaReaderAccess
        from device.reader.sync.reading_journal import ReadingJournal
        from device.reader.sync.replica import SyncReplica
        from hardware.reading_scenario import read_assignment
        from test_question_sync import FakeResponse

        env = patch.dict(os.environ, {"PAIRING_CODE_HMAC_KEY": "a" * 64})
        env.start()
        self.addCleanup(env.stop)
        parent, teacher = self.account("parent", "parent"), self.account("teacher", "teacher")
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "family"}),
            json={"family_label": "测试家庭", "child_nickname": "孩子"}).json()
        self.f.conn.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('board','bootstrap')")
        factory = issue_factory_credential(self.f.conn, "board")
        def transport(method, url, headers, body, timeout):
            parts = urlsplit(url)
            response = self.f.client.request(method, parts.path + ("?" + parts.query if parts.query else ""),
                                             headers=headers, content=body)
            return FakeResponse(response.status_code, response.content, response.headers)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            credential = root / "private" / "device.json"
            pairing = PairingClient("https://example.invalid", factory, transport=transport)
            challenge = pairing.start()
            claim = self.f.client.post("/v1/pairings/claim", headers=parent,
                json={"family_id": family["family_id"], "device_id": "board", "code": challenge["code"]})
            self.assertEqual(claim.status_code, 200, claim.text)
            self.assertTrue(pairing.confirm(challenge, lambda: True, credential))
            device = load_credential(credential)
            profile = self.f.client.put("/v1/bindings/" + device["binding_id"] + "/profiles/" + family["child_id"],
                                        headers=parent, json={"enabled": True})
            self.assertEqual(profile.status_code, 200, profile.text)
            self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
            classroom = self.f.client.post("/v1/teacher/classes", headers=dict(teacher, **{"Idempotency-Key": "class"}),
                                           json={"name": "测试班"}).json()["classId"]
            code = self.f.client.post("/v1/teacher/classes/" + classroom + "/invite", headers=teacher).json()["code"]
            enrollment = self.f.client.post("/v1/parent/enrollments", headers=parent,
                json={"childId": family["child_id"], "code": code, "purposes": ["task_feedback"]}).json()["enrollmentId"]
            self.assertEqual(self.f.client.post("/v1/teacher/enrollments/" + enrollment + "/decision",
                headers=teacher, json={"approved": True}).status_code, 200)
            archive = root / "sample.zip"
            build_sample(output_path=archive)
            assets = root / "assets"
            assets.mkdir()
            with zipfile.ZipFile(archive) as z:
                manifest = json.loads(z.read("manifest.json"))
                for asset in manifest["assets"]:
                    (assets / asset["sha256"]).write_bytes(z.read(asset["path"]))
            asset_env = patch.dict(os.environ, {"BESIDE_ASSET_STORE": str(assets)})
            asset_env.start()
            self.addCleanup(asset_env.stop)
            pack, _ = self.f._insert_pack(manifest=manifest)
            first = manifest["segments"][0]
            publish_reviewed_knowledge(self.f.conn, entry_id="closure-review", pack_id=pack,
                segment_id=first["segmentId"], segment_text=first["text"], quote="水面上",
                answer="纸船落在水面上。", questions=["纸船落在哪里"], review_reference="test-review")
            published = self.f.client.post("/v1/teacher/tasks", headers=teacher,
                json={"classId": classroom, "packId": pack, "requestKey": "full-closure"})
            self.assertEqual(published.status_code, 200, published.text)
            context = {"token": device["device_token"], "binding_id": device["binding_id"]}
            if os.getenv("BESIDE_P0_K1_SSH"):
                from p0_board_transport import run_board_probe
                run_board_probe(os.environ["BESIDE_P0_K1_SSH"], root, context, manifest)
            else:
                from device.reader.library.asset_download import AssetDownloader
                from device.reader.library.free_prepare import FreePackPreparer
                from device.reader.library.installer import PackInstaller
                from device.reader.library.pack_client import PackManifestClient
                base, token = "https://example.invalid", lambda: device["device_token"]
                replica = SyncReplica(root / "replica.sqlite", scope=device["binding_id"])
                journal = ReadingJournal(root / "journal.sqlite")
                try:
                    ChangePullClient(base, token, transport=transport).pull_once(replica)
                    access = ReplicaReaderAccess(replica)
                    grant = access.grants()[0]
                    FreePackPreparer(PackManifestClient(base, token, transport=transport),
                        AssetDownloader(base, token, transport=transport), PackInstaller(root / "library"),
                        root / "cache", voice_id=manifest["narrationId"], temp_dir=root).prepare(grant.binding)
                    read_assignment(root, grant.binding, grant, access, journal)
                    view = AuthorizedJournalView(journal, access)
                    uploader = ReadingHttpsClient(base, token, transport=transport)
                    while view.pending():
                        self.assertTrue(uploader.sync_once(view).acknowledged)
                finally:
                    journal.close()
                    replica.close()
            parent_board = self.f.client.get("/v1/app/parent/dashboard", headers=parent).json()
            teacher_board = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
            self.assertEqual(parent_board["children"][0]["questions"], 1)
            self.assertEqual(teacher_board["classes"][0]["tasks"][0]["completed"], 1)
            self.assertEqual(teacher_board["classes"][0]["tasks"][0]["students"][0]["status"], "completed")
            stranger = self.account("stranger", "teacher")
            other_board = self.f.client.get("/v1/app/teacher/dashboard", headers=stranger).json()
            self.assertEqual(other_board["classes"], [])
            evidence_path = "/v1/teacher/tasks/" + published.json()["taskId"] + "/revisions/1/evidence"
            evidence = self.f.client.get(evidence_path, headers=teacher)
            self.assertEqual(evidence.status_code, 200, evidence.text)
            self.assertEqual((evidence.json()["total"], evidence.json()["completed"], evidence.json()["questions"]), (1, 1, 1))
            self.assertGreater(evidence.json()["effectiveMs"], 0)
            self.assertEqual(evidence.json()["assignments"][0]["childId"], family["child_id"])
            self.assertEqual(self.f.client.get(evidence_path, headers=stranger).status_code, 403)
            self.assertEqual(self.f.client.get(evidence_path, headers=parent).status_code, 401)
            advice_path = evidence_path.replace("/evidence", "/tier-advice")
            advice = self.f.client.get(advice_path, headers=teacher)
            self.assertEqual(advice.status_code, 200, advice.text)
            self.assertEqual(advice.json()["sampleCount"], 1)
            self.assertIsNone(advice.json()["suggestedTier"])
            self.assertEqual(self.f.client.get(advice_path, headers=stranger).status_code, 403)
            selected = [manifest["segments"][-1]["segmentId"]]
            draft = {"classId": classroom, "packId": pack, "requestKey": "selected-task",
                     "segmentIds": selected, "childIds": [family["child_id"]], "dueDate": "2030-01-01"}
            bad = self.f.client.post("/v1/teacher/tasks", headers=teacher, json=dict(draft, childIds=["other-child"]))
            self.assertEqual(bad.status_code, 403)
            bad = self.f.client.post("/v1/teacher/tasks", headers=teacher, json=dict(draft, segmentIds=["unknown"]))
            self.assertEqual(bad.status_code, 403)
            result = self.f.client.post("/v1/teacher/tasks", headers=teacher, json=draft)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(self.f.client.post("/v1/teacher/tasks", headers=teacher, json=draft).json(), result.json())
            replica = SyncReplica(root / "selected.sqlite", scope=device["binding_id"])
            try:
                ChangePullClient("https://example.invalid", lambda: device["device_token"], transport=transport).pull_once(replica)
                grants = ReplicaReaderAccess(replica).grants()
                self.assertEqual(len(grants), 1)
                self.assertEqual(grants[0].segment_ids, tuple(selected))
                from device.reader.library.assignment_ack import AssignmentAckClient
                from device.reader import serve
                from device.reader.library.asset_download import AssetDownloader
                from device.reader.library.pack_client import PackManifestClient
                from types import SimpleNamespace
                settings = SimpleNamespace(api_url="https://example.invalid", state_dir=root / "prepare",
                    replica_path=root / "prepare" / "replica.sqlite", library_root=root / "prepared-library",
                    scope=device["binding_id"], voice_id=manifest["narrationId"], sync_book_tags=False)
                with patch.object(serve, "ChangePullClient", side_effect=lambda u, t: ChangePullClient(u, t, transport=transport)), \
                     patch.object(serve, "PackManifestClient", side_effect=lambda u, t: PackManifestClient(u, t, transport=transport)), \
                     patch.object(serve, "AssetDownloader", side_effect=lambda u, t: AssetDownloader(u, t, transport=transport)), \
                     patch.object(serve, "AssignmentAckClient", side_effect=lambda u, t: AssignmentAckClient(u, t, transport=transport)):
                    self.assertEqual(serve.prepare_authorized_packs(settings, lambda: device["device_token"]), 1)
                pull = ChangePullClient("https://example.invalid", lambda: device["device_token"], transport=transport)
                pull.acknowledge(replica.cursor)
                pull.acknowledge(replica.cursor)
                ack = AssignmentAckClient("https://example.invalid", lambda: device["device_token"], transport=transport)
                binding = grants[0].binding
                ack.acknowledge_delivery(binding.assignment_id, binding.profile_id, binding.pack_id)
                ack.acknowledge_delivery(binding.assignment_id, binding.profile_id, binding.pack_id)
                board = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
                task_view = next(t for t in board["classes"][0]["tasks"] if t["id"] == result.json()["taskId"])
                student = task_view["students"][0]
                self.assertEqual((student["readyCount"], student["deliveryCount"], student["status"]), (1, 1, "pending"))
                self.assertIsNotNone(student["devices"][0]["lastSyncAt"])
                self.assertEqual(self.f.client.post("/v1/changes/ack",
                    headers={"Authorization": "Bearer " + device["device_token"]},
                    json={"cursor": "0" * 32}).status_code, 404)
                from app.devices.credentials import issue_device_credential
                from datetime import datetime, timezone, timedelta
                self.f.conn.execute("INSERT INTO devices(id,bootstrap_ref,state) VALUES ('second-board','second-boot','ready')")
                self.f.conn.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('second-binding','second-board',%s)",
                                    (family["family_id"],))
                self.f.conn.execute("""INSERT INTO device_profiles(id,binding_id,child_id,family_id)
                    VALUES ('second-profile','second-binding',%s,%s)""", (family["child_id"], family["family_id"]))
                second_token = issue_device_credential(self.f.conn, "second-board", "second-binding",
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
                second_replica = SyncReplica(root / "second.sqlite", scope="second-binding")
                try:
                    second_pull = ChangePullClient("https://example.invalid", lambda: second_token, transport=transport)
                    second_pull.pull_once(second_replica)
                    second_pull.acknowledge(second_replica.cursor)
                    second_ack = AssignmentAckClient("https://example.invalid", lambda: second_token, transport=transport)
                    second_ack.acknowledge_delivery(binding.assignment_id, "second-profile", binding.pack_id)
                    board = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
                    task_view = next(t for t in board["classes"][0]["tasks"] if t["id"] == result.json()["taskId"])
                    student = task_view["students"][0]
                    self.assertEqual((student["readyCount"], student["deliveryCount"]), (2, 2))
                    self.assertTrue(all(d["lastSyncAt"] for d in student["devices"]))
                    self.assertEqual(self.f.client.post("/v1/changes/ack",
                        headers={"Authorization": "Bearer " + second_token},
                        json={"cursor": replica.cursor}).status_code, 404)
                finally:
                    second_replica.close()
            finally:
                replica.close()
            cancel = self.f.client.post("/v1/teacher/tasks/" + result.json()["taskId"] + "/cancel", headers=teacher)
            self.assertEqual(cancel.status_code, 200, cancel.text)
            replica = SyncReplica(root / "selected.sqlite", scope=device["binding_id"])
            try:
                ChangePullClient("https://example.invalid", lambda: device["device_token"], transport=transport).pull_once(replica)
                self.assertEqual(ReplicaReaderAccess(replica).grants(), ())
            finally:
                replica.close()
            # Reading the same book from a family plan must not advance a class task.
            from datetime import datetime, timezone
            today = datetime.now(timezone.utc).date().isoformat()
            task = self.f.client.post("/v1/teacher/tasks", headers=teacher,
                json={"classId": classroom, "packId": pack, "requestKey": "separate-source"})
            self.assertEqual(task.status_code, 200, task.text)
            plan = self.f.client.post("/v1/children/" + family["child_id"] + "/family-plans",
                headers=dict(parent, **{"Idempotency-Key": "separate-source"}),
                json={"pack_id": pack, "segment_ids": [s["segmentId"] for s in manifest["segments"]],
                      "start_date": today, "end_date": today})
            self.assertIn(plan.status_code, (200, 201), plan.text)
            replica = SyncReplica(root / "sources.sqlite", scope=device["binding_id"])
            journal = ReadingJournal(root / "sources-journal.sqlite")
            try:
                token = lambda: device["device_token"]
                ChangePullClient("https://example.invalid", token, transport=transport).pull_once(replica)
                access = ReplicaReaderAccess(replica)
                grants = access.grants()
                self.assertEqual(len(grants), 2)
                family_grant = next(g for g in grants if g.binding.family_delivery_id)
                ack = self.f.client.post("/v1/family-plan-deliveries/" + family_grant.binding.family_delivery_id + "/ack",
                    headers={"Authorization": "Bearer " + device["device_token"]},
                    json={"profile_id": family_grant.binding.profile_id, "pack_id": pack})
                self.assertEqual(ack.status_code, 200, ack.text)
                journal.started(family_grant.binding.profile_id, "family-only", pack,
                    family_delivery_id=family_grant.binding.family_delivery_id, local_grant_id=family_grant.grant_id)
                segment = manifest["segments"][0]["segmentId"]
                journal.coverage("family-only", segment, 0, 1000)
                journal.ended("family-only", segment, 1000, 1000)
                uploader = ReadingHttpsClient("https://example.invalid", token, transport=transport)
                view = AuthorizedJournalView(journal, access)
                self.assertTrue(uploader.sync_once(view).acknowledged)
                self.assertFalse(view.pending())
                self.assertEqual(self.f.conn.execute("SELECT status FROM assignments WHERE task_id=%s",
                    (task.json()["taskId"],)).fetchone()[0], "pending")
                self.assertEqual(self.f.conn.execute("SELECT count(*) FROM reading_sessions WHERE id='family-only'").fetchone()[0], 1)
                self.assertEqual(uploader.sync_once(view).acknowledged, [])
                self.assertEqual(self.f.conn.execute("SELECT count(*) FROM reading_sessions WHERE id='family-only'").fetchone()[0], 1)
                self.assertEqual(self.f.conn.execute(
                    "SELECT effective_ms FROM reading_session_summaries WHERE session_id='family-only'"
                ).fetchone()[0], 1000)
            finally:
                journal.close()
                replica.close()
            # A manual group revision replaces the pending device grant with its selected pages.
            self.assertEqual(self.f.client.put("/v1/teacher/classes/" + classroom + "/tiers/advanced", headers=teacher,
                json={"expectedRevision": 0, "difficulty": 3, "targetMinutes": 20, "questionCount": 2}).status_code, 200)
            task_id = task.json()["taskId"]
            old_assignment = self.f.conn.execute("SELECT id FROM assignments WHERE task_id=%s AND status='pending'",
                                                 (task_id,)).fetchone()[0]
            selected_segments = [manifest["segments"][0]["segmentId"]]
            capacity_path = "/v1/teacher/tasks/" + task_id + "/revisions/1/capacity"
            cycle_path = "/v1/teacher/tasks/" + task_id + "/revisions/1/cycle"
            cycle_body = {"expectedRevision": 0, "startDate": today, "endDate": today, "dailyMinutes": 12}
            self.assertIsNone(self.f.client.get(cycle_path, headers=teacher).json()["cycle"])
            saved_cycle = self.f.client.put(cycle_path, headers=teacher, json=cycle_body)
            self.assertEqual(saved_cycle.status_code, 200, saved_cycle.text)
            self.assertGreater(saved_cycle.json()["resourceMs"], 0)
            self.assertEqual(saved_cycle.json()["cycle"]["dailyMinutes"], 12)
            self.assertEqual(self.f.client.put(cycle_path, headers=teacher, json=cycle_body).status_code, 409)
            self.assertEqual(self.f.client.get(cycle_path, headers=parent).status_code, 401)
            capacity_body = {"assignmentId": old_assignment, "days": [today], "dailyMinutes": 1}
            capacity = self.f.client.post(capacity_path, headers=teacher, json=capacity_body)
            self.assertEqual(capacity.status_code, 200, capacity.text)
            self.assertEqual(capacity.json()["overflowMs"], 0)
            self.assertTrue(capacity.json()["days"][0]["spans"])
            self.assertEqual(self.f.client.post(capacity_path, headers=parent, json=capacity_body).status_code, 401)
            self.assertEqual(self.f.client.post(capacity_path, headers=teacher,
                json=dict(capacity_body, days=[today, today])).status_code, 400)
            grouped = self.f.client.post("/v1/teacher/tasks/" + task_id + "/groups", headers=teacher,
                json={"requestKey": "device-group", "sourceRevision": 1, "assignmentIds": [old_assignment],
                      "tier": "advanced", "tierRevision": 1, "segmentIds": selected_segments, "reason": "调整页段"})
            self.assertEqual(grouped.status_code, 200, grouped.text)
            new_assignment = self.f.conn.execute("SELECT id FROM assignments WHERE task_id=%s AND status='pending'",
                                                 (task_id,)).fetchone()[0]
            updated = SyncReplica(root / "grouped.sqlite", scope=device["binding_id"])
            try:
                ChangePullClient("https://example.invalid", lambda: device["device_token"], transport=transport).pull_once(updated)
                new_grant = next(g for g in ReplicaReaderAccess(updated).grants() if g.binding.assignment_id == new_assignment)
                self.assertEqual(new_grant.segment_ids, tuple(selected_segments))
                self.assertNotEqual(old_assignment, new_assignment)
                self.assertEqual(self.f.conn.execute("SELECT count(*) FROM deliveries WHERE assignment_id=%s AND status='queued'",
                                                     (new_assignment,)).fetchone()[0], 2)
            finally:
                updated.close()
            # Leaving revokes only the class source, while the independent family source survives.
            leave = self.f.client.post("/v1/parent/enrollments/" + enrollment + "/leave", headers=parent)
            self.assertEqual(leave.status_code, 200, leave.text)
            self.assertEqual(self.f.client.get("/v1/teacher/tasks/" + task_id + "/groups", headers=teacher).json()["items"], [])
            class_grant = next(g for g in grants if g.binding.assignment_id)
            device_headers = {"Authorization": "Bearer " + device["device_token"]}
            manifest_path = "/v1/packs/" + pack + "/manifest"
            self.assertEqual(self.f.client.get(manifest_path, headers=teacher,
                params={"profile_id": class_grant.binding.profile_id,
                        "assignment_id": class_grant.binding.assignment_id}).status_code, 401)
            self.assertEqual(self.f.client.get(manifest_path, headers=device_headers,
                params={"profile_id": class_grant.binding.profile_id,
                        "assignment_id": class_grant.binding.assignment_id}).status_code, 404)
            self.assertEqual(self.f.client.get(manifest_path, headers=device_headers,
                params={"profile_id": family_grant.binding.profile_id,
                        "delivery_id": family_grant.binding.family_delivery_id}).status_code, 200)
            replica = SyncReplica(root / "after-leave.sqlite", scope=device["binding_id"])
            try:
                ChangePullClient("https://example.invalid", lambda: device["device_token"], transport=transport).pull_once(replica)
                remaining = ReplicaReaderAccess(replica).grants()
                self.assertEqual(len(remaining), 1)
                self.assertIsNotNone(remaining[0].binding.family_delivery_id)
            finally:
                replica.close()
            teacher_board = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
            self.assertEqual(teacher_board["classes"][0]["tasks"], [])
            self.f.conn.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at)
                SELECT 'timeline-'||n,%s,%s,%s,now()-n*interval '1 minute' FROM generate_series(1,52) n""",
                (family_grant.binding.profile_id, family["child_id"], pack))
            self.f.conn.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at)
                VALUES ('old-timeline',%s,%s,%s,now()-interval '8 days')""",
                (family_grant.binding.profile_id, family["child_id"], pack))
            board = self.f.client.get("/v1/app/parent/dashboard", headers=parent).json()
            child = board["children"][0]
            self.assertEqual(len(child["timeline"]), 50)
            self.assertTrue(child["timelineNext"])
            timeline_path = "/v1/children/" + family["child_id"] + "/timeline"
            tail = self.f.client.get(timeline_path, headers=parent, params={"before": child["timelineNext"]})
            self.assertEqual(tail.status_code, 200, tail.text)
            entries = child["timeline"] + tail.json()["items"]
            self.assertEqual(len({e["id"] for e in entries if e["id"].startswith("timeline-")}), 52)
            self.assertNotIn("old-timeline", {e["id"] for e in entries})
            self.assertTrue(any(e["source"] == "family" for e in entries))
            self.assertTrue(any(e["source"] == "class" for e in entries))
            self.assertTrue(any(e["source"] == "class" and e["taskResult"] == "completed" for e in entries))
            stranger_parent = self.account("stranger-parent", "parent")
            self.assertEqual(self.f.client.get(timeline_path, headers=stranger_parent).status_code, 403)
            self.assertEqual(self.f.client.get(timeline_path, headers=teacher).status_code, 401)
            self.assertEqual(self.f.client.get(timeline_path, headers=parent,
                params={"before": "old-timeline"}).status_code, 400)

    def test_selected_students_get_one_assignment_on_retry(self):
        import json
        from content.storypack.compiler.build_sample import build_sample
        teacher = self.account("teacher", "teacher")
        parent = self.account("parent", "parent")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('teacher')")
        classroom = self.f.client.post("/v1/teacher/classes",
            headers=dict(teacher, **{"Idempotency-Key": "classselect"}),
            json={"name": "测试班"}).json()["classId"]
        code = self.f.client.post("/v1/teacher/classes/" + classroom + "/invite", headers=teacher).json()["code"]
        family = self.f.client.post("/v1/families", headers=dict(parent, **{"Idempotency-Key": "familyselect"}),
            json={"family_label": "家庭", "child_nickname": "孩子甲"}).json()
        second = self.f.client.post("/v1/families/" + family["family_id"] + "/children",
            headers=dict(parent, **{"Idempotency-Key": "secondchild"}),
            json={"child_nickname": "孩子乙"})
        self.assertEqual(second.status_code, 201, second.text)
        children = [family["child_id"], second.json()["child_id"]]
        for child in children:
            response = self.f.client.post("/v1/parent/enrollments", headers=parent,
                json={"childId": child, "code": code, "purposes": ["task_feedback"]})
            self.assertEqual(response.status_code, 200, response.text)
            response = self.f.client.post("/v1/teacher/enrollments/" + response.json()["enrollmentId"] + "/decision",
                headers=teacher, json={"approved": True})
            self.assertEqual(response.status_code, 200, response.text)
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "sample.zip"
            build_sample(output_path=archive)
            with zipfile.ZipFile(archive) as z:
                manifest = json.loads(z.read("manifest.json"))
            pack, _ = self.f._insert_pack(manifest=manifest)
        body = {"classId": classroom, "packId": pack, "requestKey": "selected-students",
                "childIds": [children[0]], "segmentIds": [manifest["segments"][0]["segmentId"]],
                "dueDate": "2030-01-01"}
        first = self.f.client.post("/v1/teacher/tasks", headers=teacher, json=body)
        self.assertEqual(first.status_code, 200, first.text)
        retry = self.f.client.post("/v1/teacher/tasks", headers=teacher, json=body)
        self.assertEqual(retry.json(), first.json())
        conflict = self.f.client.post("/v1/teacher/tasks", headers=teacher, json=dict(body, childIds=[children[1]]))
        self.assertEqual(conflict.status_code, 409)
        assignments = self.f.conn.execute("SELECT child_id,revision FROM assignments WHERE task_id=%s",
                                          (first.json()["taskId"],)).fetchall()
        self.assertEqual(assignments, [(children[0], 1)])

        board = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
        task = next(t for t in board["classes"][0]["tasks"] if t["id"] == first.json()["taskId"])
        self.assertEqual(len(task["students"]), 1)
        self.assertEqual({k: task["students"][0][k] for k in ("childId", "nickname", "status")},
                         {"childId": children[0], "nickname": "孩子甲", "status": "pending"})
        self.assertNotIn(children[1], str(task["students"]))
        task_id = first.json()["taskId"]
        path = "/v1/teacher/tasks/" + task_id + "/cancel"
        self.assertEqual(self.f.client.post(path, headers=parent).status_code, 401)
        other = self.account("other", "teacher")
        self.assertEqual(self.f.client.post(path, headers=other).status_code, 403)
        cancelled = self.f.client.post(path, headers=teacher)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(self.f.client.post(path, headers=teacher).json(), cancelled.json())
        self.assertIsNotNone(self.f.conn.execute("SELECT cancelled_at FROM tasks WHERE id=%s", (task_id,)).fetchone()[0])
        self.assertEqual(self.f.conn.execute("SELECT count(*) FROM teaching_progress WHERE task_id=%s",
                                              (task_id,)).fetchone()[0], 0)
        board = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher)
        self.assertEqual(board.status_code, 200, board.text)
        self.assertTrue(board.json()["classes"][0]["tasks"][0]["cancelled"])
        self.assertEqual(self.f.conn.execute("SELECT count(*) FROM assignments WHERE task_id=%s",
                                              (task_id,)).fetchone()[0], 1)

        published = self.f.client.post("/v1/teacher/tasks", headers=teacher,
            json={"classId": classroom, "packId": pack, "requestKey": "revision-test"})
        self.assertEqual(published.status_code, 200, published.text)
        task = published.json()["taskId"]
        self.f.conn.execute("UPDATE assignments SET status='reading' WHERE task_id=%s AND child_id=%s",
                            (task, children[0]))
        revision = {"expectedRevision": 1, "packId": pack, "childIds": children,
                    "segmentIds": [manifest["segments"][-1]["segmentId"]], "dueDate": "2030-02-01"}
        path = "/v1/teacher/tasks/" + task
        self.assertEqual(self.f.client.patch(path, headers=parent, json=revision).status_code, 401)
        self.assertEqual(self.f.client.patch(path, headers=teacher,
            json=dict(revision, childIds=["unknown"])).status_code, 403)
        changed = self.f.client.patch(path, headers=teacher, json=revision)
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual((changed.json()["revision"], changed.json()["preserved"], changed.json()["assigned"]), (2, 1, 1))
        self.assertEqual(self.f.client.patch(path, headers=teacher, json=revision).status_code, 409)
        rows = self.f.conn.execute("SELECT child_id,revision,status FROM assignments WHERE task_id=%s ORDER BY revision,child_id",
                                   (task,)).fetchall()
        self.assertIn((children[0], 1, "reading"), rows)
        self.assertIn((children[1], 1, "cancelled"), rows)
        self.assertIn((children[1], 2, "pending"), rows)
        self.assertEqual(len(rows), 3)
        board = self.f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
        revisions = [t for t in board["classes"][0]["tasks"] if t["id"] == task]
        self.assertEqual({t["currentRevision"] for t in revisions}, {2})
        tier = self.f.client.put("/v1/teacher/classes/" + classroom + "/tiers/advanced", headers=teacher,
            json={"expectedRevision": 0, "difficulty": 3, "targetMinutes": 20, "questionCount": 2})
        self.assertEqual(tier.status_code, 200, tier.text)
        pending = self.f.conn.execute("SELECT id FROM assignments WHERE task_id=%s AND revision=2 AND child_id=%s",
                                      (task, children[1])).fetchone()[0]
        group_path = path + "/groups"
        cycle_path = path + "/revisions/2/cycle"
        cycle_body = {"expectedRevision": 0, "startDate": "2030-01-01", "endDate": "2030-01-07", "dailyMinutes": 12}
        self.assertEqual(self.f.client.put(cycle_path, headers=teacher, json=cycle_body).status_code, 200)
        group = {"requestKey": "manual-group", "sourceRevision": 2, "assignmentIds": [pending],
                 "tier": "advanced", "tierRevision": 1, "segmentIds": revision["segmentIds"], "reason": "按课堂表现调整"}
        self.assertEqual(self.f.client.post(group_path, headers=parent, json=group).status_code, 401)
        self.assertEqual(self.f.client.post(group_path, headers=other, json=group).status_code, 403)
        self.assertEqual(self.f.client.post(group_path, headers=teacher,
            json=dict(group, segmentIds=["unknown"])).status_code, 400)
        grouped = self.f.client.post(group_path, headers=teacher, json=group)
        self.assertEqual(grouped.status_code, 200, grouped.text)
        self.assertEqual(grouped.json()["revision"], 3)
        self.assertEqual(self.f.client.get(path + "/revisions/3/cycle", headers=teacher).json()["cycle"]["dailyMinutes"], 12)
        self.assertEqual(self.f.client.post(group_path, headers=teacher, json=group).json(), grouped.json())
        self.assertEqual(self.f.client.post(group_path, headers=teacher,
            json=dict(group, reason="另一个原因")).status_code, 409)
        self.assertEqual(self.f.client.post(group_path, headers=teacher,
            json=dict(group, requestKey="new-key")).status_code, 409)
        self.assertEqual(self.f.client.get(group_path, headers=other).status_code, 403)
        history = self.f.client.get(group_path, headers=teacher).json()["items"]
        self.assertEqual((history[0]["reason"], history[0]["afterPolicy"]["tier"], history[0]["members"]),
                         (group["reason"], "advanced", 1))
        self.assertEqual(self.f.conn.execute("SELECT status FROM assignments WHERE id=%s", (pending,)).fetchone()[0], "cancelled")
        changed_again = self.f.client.patch(path, headers=teacher, json=dict(revision, expectedRevision=3))
        self.assertEqual(changed_again.status_code, 200, changed_again.text)
        rules = self.f.conn.execute("SELECT r.rules FROM assignments a JOIN task_revisions r ON r.task_id=a.task_id "
            "AND r.revision=a.revision WHERE a.task_id=%s AND a.child_id=%s AND a.status='pending'",
            (task, children[1])).fetchone()[0]
        self.assertEqual(rules["tierPolicy"]["tier"], "advanced")
        self.assertEqual(rules["manualGroup"], grouped.json()["decisionId"])
        self.assertEqual(rules["segmentIds"], group["segmentIds"])
        self.assertEqual(self.f.client.get(path + "/revisions/" + str(changed_again.json()["revision"]) + "/cycle",
                                           headers=teacher).json()["cycle"]["dailyMinutes"], 12)

    def test_teacher_invitation_and_departure(self):
        lead = self.account("lead", "teacher")
        teacher = self.account("assistant", "teacher")
        stranger = self.account("stranger", "teacher")
        self.f.conn.execute("INSERT INTO teacher_qualifications(account_id) VALUES ('lead'),('assistant')")
        classroom = self.f.client.post("/v1/teacher/classes",
            headers=dict(lead, **{"Idempotency-Key": "classinvite"}), json={"name": "测试班"}).json()["classId"]
        path = "/v1/teacher/classes/" + classroom + "/teachers/invite"
        self.assertEqual(self.f.client.post(path, headers=stranger, json={"accountId": "assistant"}).status_code, 403)
        self.assertEqual(self.f.client.post(path, headers=lead, json={"accountId": "stranger"}).status_code, 403)
        invite = self.f.client.post(path, headers=lead, json={"accountId": "assistant"})
        self.assertEqual(invite.status_code, 200, invite.text)
        invitation = invite.json()["invitationId"]
        self.assertEqual(self.f.client.post(path, headers=lead, json={"accountId": "assistant"}).json(), invite.json())
        dashboard = lambda h: self.f.client.get("/v1/app/teacher/dashboard", headers=h).json()
        self.assertEqual(dashboard(teacher)["classes"], [])
        self.assertEqual(dashboard(teacher)["teacherInvitations"][0]["id"], invitation)
        accept = "/v1/teacher/invitations/" + invitation + "/accept"
        self.assertEqual(self.f.client.post(accept, headers=stranger).status_code, 403)
        self.assertEqual(self.f.client.post(accept, headers=teacher).status_code, 200)
        self.assertEqual(self.f.client.post(accept, headers=teacher).status_code, 200)
        self.assertEqual(dashboard(teacher)["classes"][0]["id"], classroom)
        self.assertFalse(dashboard(teacher)["classes"][0]["isLead"])
        roster = dashboard(lead)["classes"][0]["teachers"]
        teaching = next(t["id"] for t in roster if t["accountId"] == "assistant")
        end = "/v1/teacher/classes/" + classroom + "/teachers/" + teaching + "/end"
        self.assertEqual(self.f.client.post(end, headers=teacher).status_code, 403)
        self.assertEqual(self.f.client.post(end, headers=lead).status_code, 200)
        self.assertEqual(dashboard(teacher)["classes"], [])
        self.assertEqual(self.f.client.post(accept, headers=teacher).status_code, 409)
        self.assertEqual(self.f.client.post(end, headers=lead).status_code, 200)
