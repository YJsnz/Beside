"""正式业务链路回归。使用隔离 PostgreSQL、合成书包和模拟播放。"""
import hashlib
import json
import os
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile

import test_published_manifest_access as fixtures
from test_question_sync import FakeResponse
from content.storypack.compiler.build_sample import build_sample
from device.reader.sync.change_pull import ChangePullClient
from device.reader.sync.replica import SyncReplica
from device.reader.sync.reader_access import ReplicaReaderAccess
from device.reader.library.free_prepare import FreePackPreparer
from device.reader.library.asset_download import AssetDownloader
from device.reader.library.pack_client import PackManifestClient
from device.reader.library.installer import PackInstaller
from device.reader.sync.reading_journal import ReadingJournal
from device.reader.sync.authorized_journal import AuthorizedJournalView
from device.reader.sync.https_client import NetworkError, ReadingHttpsClient


@unittest.skipUnless(fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class FormalClosureTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.PublishedManifestIntegrationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        for migration in sorted(fixtures.DB_DIR.glob("*.sql")):
            if migration.name not in fixtures.MIGRATIONS:
                self.f.conn.execute(migration.read_text(encoding="utf8"))

    def test_parent_creates_first_family_and_child(self):
        from app.auth.passwords import hash_password
        f = self.f
        password = hash_password("test-password")
        f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('new-parent','new-parent')")
        f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES ('new-credential','new-parent','pbkdf2_sha256',600000,%s,%s)""",
            (password.salt, password.password_digest))
        login = f.client.post("/v1/auth/parent/login",
            json={"auth_subject": "new-parent", "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        headers = {"Authorization": "Bearer " + login.json()["token"], "Idempotency-Key": "first-family"}
        self.assertEqual(f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"], [])
        body = {"family_label": "测试家庭", "child_nickname": "测试孩子"}
        created = f.client.post("/v1/families", headers=headers, json=body)
        self.assertIn(created.status_code, (200, 201), created.text)
        repeated = f.client.post("/v1/families", headers=headers, json=body)
        self.assertEqual(repeated.json(), created.json())
        conflict = f.client.post("/v1/families", headers=headers, json=dict(body, child_nickname="另一个昵称"))
        self.assertEqual(conflict.status_code, 409, conflict.text)
        children = f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"]
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["nickname"], body["child_nickname"])
        self.assertEqual(f.conn.execute("SELECT count(*) FROM child_access WHERE child_id=%s AND role='guardian'",
                                        (children[0]["id"],)).fetchone()[0], 1)
        path = "/v1/families/" + created.json()["family_id"] + "/children"
        child_headers = dict(headers, **{"Idempotency-Key": "second-child"})
        second = f.client.post(path, headers=child_headers, json={"child_nickname": "第二个孩子"})
        self.assertEqual(second.status_code, 201, second.text)
        retry = f.client.post(path, headers=child_headers, json={"child_nickname": "第二个孩子"})
        self.assertEqual(retry.json(), second.json())
        self.assertEqual(f.client.post(path, headers=child_headers, json={"child_nickname": "其他孩子"}).status_code, 409)
        self.assertEqual(f.client.post("/v1/families/unknown/children", headers=child_headers,
                                       json={"child_nickname": "不允许"}).status_code, 403)
        children = f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"]
        self.assertEqual({c["id"] for c in children}, {created.json()["child_id"], second.json()["child_id"]})

    def test_parent_pairing_dashboard_waits_for_device_confirmation(self):
        from app.auth.passwords import hash_password
        from app.pairing.credentials import issue_factory_credential
        f = self.f
        password = hash_password("test-password")
        f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('pair-parent','pair-parent')")
        f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES ('pair-credential','pair-parent','pbkdf2_sha256',600000,%s,%s)""",
            (password.salt, password.password_digest))
        env = patch.dict(os.environ, {"PAIRING_CODE_HMAC_KEY": "a" * 64})
        env.start()
        self.addCleanup(env.stop)
        login = f.client.post("/v1/auth/parent/login", json={"auth_subject": "pair-parent", "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        parent = {"Authorization": "Bearer " + login.json()["token"], "Idempotency-Key": "pair-family"}
        family = f.client.post("/v1/families", headers=parent, json={"family_label": "测试家庭", "child_nickname": "孩子"})
        self.assertIn(family.status_code, (200, 201), family.text)
        family_id = family.json()["family_id"]
        f.conn.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('test-device','test-bootstrap')")
        from device.reader.pairing import PairingClient, load_credential
        factory_token = issue_factory_credential(f.conn, "test-device")
        def transport(method, url, headers, body, timeout):
            response = f.client.request(method, urlsplit(url).path, headers=headers, content=body)
            return FakeResponse(response.status_code, response.content, response.headers)
        client = PairingClient("https://example.invalid", factory_token, transport=transport)
        p = client.start()
        claim = f.client.post("/v1/pairings/claim", headers=parent,
            json={"family_id": family_id, "device_id": "test-device", "code": p["code"]})
        self.assertEqual(claim.status_code, 200, claim.text)
        def devices():
            return f.client.get("/v1/app/parent/dashboard", headers=parent).json()["families"][0]["devices"]
        self.assertEqual(devices()[0]["status"], "pending")
        with tempfile.TemporaryDirectory() as directory:
            credential = Path(directory) / "private" / "device.json"
            self.assertFalse(client.confirm(p, lambda: False, credential))
            self.assertFalse(credential.exists())
            self.assertTrue(client.confirm(p, lambda: True, credential))
            self.assertTrue(load_credential(credential)["device_token"])
        self.assertEqual(devices()[0]["status"], "bound")
        self.assertNotIn(p["code"], json.dumps(devices()))
        binding = devices()[0]["bindingId"]
        child = family.json()["child_id"]
        path = "/v1/bindings/" + binding + "/profiles/" + child
        enabled = f.client.put(path, headers=parent, json={"enabled": True})
        self.assertEqual(enabled.status_code, 200, enabled.text)
        self.assertEqual(devices()[0]["enabledChildIds"], [child])
        disabled = f.client.put(path, headers=parent, json={"enabled": False})
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(devices()[0]["enabledChildIds"], [])
        again = f.client.put(path, headers=parent, json={"enabled": True})
        self.assertNotEqual(again.json()["profile_id"], enabled.json()["profile_id"])

    def test_unenrolled_parent_schedules_and_reopens_dated_plan(self):
        from app.auth.passwords import hash_password
        f = self.f
        ctx = f._setup_context()
        password = hash_password("test-password")
        f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('parent-test','parent-test')")
        f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES ('credential','parent-test','pbkdf2_sha256',600000,%s,%s)""",
            (password.salt, password.password_digest))
        f.conn.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('member',%s,'parent-test')",
                       (ctx["family_id"],))
        f.conn.execute("INSERT INTO child_access VALUES ('member',%s,%s,'guardian')",
                       (ctx["child_id"], ctx["family_id"]))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        archive = root / "sample.zip"
        build_sample(output_path=archive)
        assets = root / "assets"
        assets.mkdir()
        with zipfile.ZipFile(archive) as z:
            manifest = json.loads(z.read("manifest.json"))
            for asset in manifest["assets"]:
                (assets / asset["sha256"]).write_bytes(z.read(asset["path"]))
        env = patch.dict(os.environ, {"BESIDE_ASSET_STORE": str(assets)})
        env.start()
        self.addCleanup(env.stop)
        pack, _ = f._insert_pack(manifest=manifest)
        login = f.client.post("/v1/auth/parent/login",
                              json={"auth_subject": "parent-test", "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        headers = {"Authorization": "Bearer " + login.json()["token"], "Idempotency-Key": "dated-plan"}
        body = {"pack_id": pack, "segment_ids": [s["segmentId"] for s in manifest["segments"]],
                "start_date": "2028-02-29", "end_date": "2028-03-02"}
        response = f.client.post("/v1/children/" + ctx["child_id"] + "/family-plans",
                                 headers=headers, json=body)
        self.assertIn(response.status_code, (200, 201), response.text)
        self.assertEqual(f.client.post("/v1/children/" + ctx["child_id"] + "/family-plans",
                                       headers=headers, json=body).json(), response.json())
        plans = f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"][0]["plans"]
        self.assertEqual(len(plans), 1)
        self.assertEqual((plans[0]["packId"], plans[0]["startDate"], plans[0]["endDate"]),
                         (pack, body["start_date"], body["end_date"]))
        self.assertEqual(f.conn.execute("SELECT count(*) FROM enrollments").fetchone()[0], 0)
        self.assertEqual(plans[0]["segmentIds"], body["segment_ids"])
        revision = dict(body, expected_revision=plans[0]["revision"], end_date="2028-03-04")
        path = "/v1/family-plans/" + plans[0]["id"]
        updated = f.client.patch(path, headers=headers, json=revision)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(f.client.patch(path, headers=headers, json=revision).status_code, 409)
        current = f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"][0]["plans"][0]
        self.assertEqual(current["revision"], plans[0]["revision"] + 1)
        self.assertEqual(current["endDate"], "2028-03-04")
        self.assertEqual(current["segmentIds"], body["segment_ids"])
        self.assertEqual(f.conn.execute(
            "SELECT end_date::text FROM family_plan_revisions WHERE family_plan_id=%s AND revision=%s",
            (plans[0]["id"], plans[0]["revision"])).fetchone()[0], body["end_date"])
        if os.getenv("BESIDE_P0_K1_SSH"):
            from p0_board_transport import run_board_probe
            run_board_probe(os.environ["BESIDE_P0_K1_SSH"], root, ctx, manifest, family=True)
            self.assertEqual(f.conn.execute(
                "SELECT status FROM family_plan_deliveries WHERE family_plan_id=%s AND revision=%s",
                (current["id"], current["revision"])).fetchone()[0], "ready")
        def transport(method, url, headers, body, timeout):
            u = urlsplit(url)
            path = u.path + ("?" + u.query if u.query else "")
            r = f.client.request(method, path, headers=headers, content=body)
            return FakeResponse(r.status_code, r.content, r.headers)
        from types import SimpleNamespace
        from device.reader import serve
        from device.reader.library.delivery_ack import DeliveryAckClient
        settings = SimpleNamespace(api_url="https://example.invalid", state_dir=root,
            replica_path=root / "replica.sqlite", library_root=root / "library",
            scope=ctx["binding_id"], voice_id=manifest["narrationId"], sync_book_tags=False)
        with patch.object(serve, "ChangePullClient", side_effect=lambda url, token: ChangePullClient(url, token, transport=transport)), \
             patch.object(serve, "PackManifestClient", side_effect=lambda url, token: PackManifestClient(url, token, transport=transport)), \
             patch.object(serve, "AssetDownloader", side_effect=lambda url, token: AssetDownloader(url, token, transport=transport)), \
             patch.object(serve, "DeliveryAckClient", side_effect=lambda url, token: DeliveryAckClient(url, token, transport=transport)):
            self.assertEqual(serve.prepare_authorized_packs(settings, lambda: ctx["token"]), 1)
            self.assertEqual(serve.prepare_authorized_packs(settings, lambda: ctx["token"]), 1)
        self.assertEqual(f.conn.execute(
            "SELECT status FROM family_plan_deliveries WHERE family_plan_id=%s AND revision=%s",
            (current["id"], current["revision"])).fetchone()[0], "ready")
        replica = SyncReplica(":memory:", scope=ctx["binding_id"])
        self.addCleanup(replica.close)
        pull = ChangePullClient("https://example.invalid", lambda: ctx["token"], transport=transport)
        pull.pull_once(replica)
        access = ReplicaReaderAccess(replica)
        grant = access.grants()[0]
        self.assertIsNotNone(grant.binding.family_delivery_id)
        journal = ReadingJournal(root / "family-journal.sqlite")
        self.addCleanup(journal.close)
        from device.reader.session.offline_reader import OfflineReader
        from device.reader.sync.journaled_reader import JournaledReader
        chunks = []
        offline = OfflineReader(library_root=root / "library", book_id=manifest["bookId"],
            edition_id=manifest["editionId"], pack_revision=manifest["packRevision"],
            child_id=ctx["child_id"], session_id="complete-session", sqlite_path=root / "progress.sqlite",
            sink=chunks.append, chunk_frames=1600)
        self.addCleanup(offline.close)
        reader = JournaledReader(offline, journal, grant.binding, grant.grant_id)
        view = AuthorizedJournalView(journal, access)
        uploader = ReadingHttpsClient("https://example.invalid", lambda: ctx["token"], transport=transport)
        self.assertTrue(uploader.sync_once(view).acknowledged)
        def status():
            return f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"][0]["plans"][0]["readingStatus"]
        self.assertEqual(status(), "reading")
        # The installed reader must continue with no network calls while paused
        # and resumed. Its bridge records the actual emitted PCM coverage.
        import socket
        with patch.object(socket, "socket", side_effect=AssertionError("offline reader used network")):
            self.assertGreater(reader.step(), 0)
            self.assertTrue(reader.pause())
            self.assertEqual(reader.step(), 0)
            self.assertTrue(reader.resume())
        self.assertTrue(uploader.sync_once(view).acknowledged)
        self.assertEqual(status(), "reading")
        with patch.object(socket, "socket", side_effect=AssertionError("offline reader used network")):
            from device.reader.adapters.buttons import ButtonEvent
            for index, segment in enumerate(manifest["segments"]):
                self.assertEqual(reader.current_segment_id, segment["segmentId"])
                while reader.step():
                    pass
                if index + 1 < len(manifest["segments"]):
                    self.assertTrue(reader.handle_button(ButtonEvent("next", "short")))
            self.assertTrue(reader.finish())
        self.assertTrue(chunks)
        # The device read while offline. The server accepts the batch, but the
        # acknowledgement is lost before the device can persist it.
        def lose_ack(*args):
            response = transport(*args)
            self.assertEqual(response.status, 200)
            raise OSError("simulated lost acknowledgement")
        lost = ReadingHttpsClient("https://example.invalid", lambda: ctx["token"], transport=lose_ack)
        with self.assertRaises(NetworkError):
            lost.sync_once(view)
        self.assertEqual(status(), "completed")
        def totals():
            return f.conn.execute("SELECT count(*), coalesce(sum(effective_ms),0) FROM reading_session_summaries").fetchone()
        before_retry = totals()
        journal.close()
        journal = ReadingJournal(root / "family-journal.sqlite")
        self.addCleanup(journal.close)
        view = AuthorizedJournalView(journal, access)
        retry = uploader.sync_once(view)
        self.assertTrue(retry.acknowledged)
        self.assertEqual(set(retry.outcomes.values()), {"duplicate"})
        self.assertEqual(totals(), before_retry)
        self.assertEqual(status(), "completed")
        revised = f.client.patch(path, headers=headers, json=dict(
            revision, expected_revision=current["revision"], end_date="2028-03-05"))
        self.assertEqual(revised.status_code, 200, revised.text)
        self.assertEqual(status(), "pending")
        current = f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"][0]["plans"][0]
        pull.pull_once(replica)
        grant = access.grants()[0]
        journal.started(ctx["profile_id"], "offline-session", pack,
                        family_delivery_id=grant.binding.family_delivery_id, local_grant_id=grant.grant_id)
        cancelled = f.client.request("DELETE", path, headers=headers,
                                     json={"expected_revision": current["revision"]})
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        view = AuthorizedJournalView(journal, access)
        result = uploader.sync_once(view)
        self.assertFalse(result.acknowledged)
        self.assertTrue(result.preserved)
        pull.pull_once(replica)
        self.assertEqual(access.grants(), ())
        self.assertEqual(view.pending(), [])
        self.assertTrue(journal.pending())
        self.assertEqual(f.client.get("/v1/app/parent/dashboard", headers=headers).json()
                         ["children"][0]["plans"], [])

    def test_family_revision_and_two_profiles_do_not_share_progress(self):
        from app.auth.passwords import hash_password
        from device.reader.session.child_switch import ChildSessionSwitcher
        f = self.f
        ctx = f._setup_context()
        second = f._create_child(ctx["family_id"])
        second_profile = f._create_profile(ctx["binding_id"], second, ctx["family_id"])
        password = hash_password("test-password")
        f.conn.execute("INSERT INTO accounts(id,auth_subject) VALUES ('parent-test','parent-test')")
        f.conn.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES ('credential','parent-test','pbkdf2_sha256',600000,%s,%s)""",
            (password.salt, password.password_digest))
        f.conn.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('member',%s,'parent-test')",
                       (ctx["family_id"],))
        for child in (ctx["child_id"], second):
            f.conn.execute("INSERT INTO child_access VALUES ('member',%s,%s,'guardian')", (child, ctx["family_id"]))
        login = f.client.post("/v1/auth/parent/login", json={"auth_subject": "parent-test", "password": "test-password"})
        self.assertEqual(login.status_code, 200, login.text)
        headers = {"Authorization": "Bearer " + login.json()["token"]}
        with tempfile.TemporaryDirectory() as directory, ExitStack() as resources:
            root = Path(directory)
            archive = root / "sample.zip"
            build_sample(output_path=archive)
            assets = root / "assets"
            assets.mkdir()
            with zipfile.ZipFile(archive) as z:
                manifest = json.loads(z.read("manifest.json"))
                for asset in manifest["assets"]:
                    (assets / asset["sha256"]).write_bytes(z.read(asset["path"]))
            with patch.dict(os.environ, {"BESIDE_ASSET_STORE": str(assets)}):
                pack, _ = f._insert_pack(manifest=manifest)
                segments = [s["segmentId"] for s in manifest["segments"]]
                body = {"pack_id": pack, "segment_ids": segments, "start_date": "2028-02-29", "end_date": "2028-03-02"}
                for child in (ctx["child_id"], second):
                    r = f.client.post(f"/v1/children/{child}/family-plans",
                                      headers=dict(headers, **{"Idempotency-Key": "plan-" + child}), json=body)
                    self.assertIn(r.status_code, (200, 201), r.text)
                def plans():
                    children = f.client.get("/v1/app/parent/dashboard", headers=headers).json()["children"]
                    return {c["id"]: c["plans"][0] for c in children}
                initial = plans()
                def transport(method, url, request_headers, payload, timeout):
                    u = urlsplit(url)
                    response = f.client.request(method, u.path + ("?" + u.query if u.query else ""),
                                                headers=request_headers, content=payload)
                    return FakeResponse(response.status_code, response.content, response.headers)
                replica = SyncReplica(root / "replica.sqlite", scope=ctx["binding_id"])
                resources.callback(replica.close)
                pull = ChangePullClient("https://example.invalid", lambda: ctx["token"], transport=transport)
                pull.pull_once(replica)
                access = ReplicaReaderAccess(replica)
                grants = {g.binding.child_id: g for g in access.grants()}
                self.assertEqual(set(grants), {ctx["child_id"], second})
                self.assertEqual(grants[second].binding.profile_id, second_profile)
                from device.reader.library.delivery_ack import DeliveryAckClient
                ack = DeliveryAckClient("https://example.invalid", lambda: ctx["token"], transport=transport)
                for grant in grants.values():
                    b = grant.binding
                    ack.acknowledge_delivery(b.family_delivery_id, b.profile_id, b.pack_id)
                journal = ReadingJournal(root / "journal.sqlite")
                resources.callback(journal.close)
                a = grants[ctx["child_id"]]
                journal.started(ctx["profile_id"], "old-a", pack, family_delivery_id=a.binding.family_delivery_id,
                                local_grant_id=a.grant_id)
                switch_events = []
                switcher = ChildSessionSwitcher(lambda child: switch_events.append(("save", child)),
                                                lambda child: switch_events.append(("cancel", child)))
                switcher.switch_to(ctx["child_id"])
                old_token = switcher.issue_token()
                switcher.switch_to(second)
                self.assertFalse(switcher.is_token_valid(old_token))
                self.assertEqual(switch_events, [("save", ctx["child_id"]), ("cancel", ctx["child_id"])])
                plan = initial[ctx["child_id"]]
                update = f.client.patch("/v1/family-plans/" + plan["id"], headers=headers,
                    json=dict(body, expected_revision=plan["revision"], end_date="2028-03-04"))
                self.assertEqual(update.status_code, 200, update.text)
                view = AuthorizedJournalView(journal, access)
                uploader = ReadingHttpsClient("https://example.invalid", lambda: ctx["token"], transport=transport)
                stale = uploader.sync_once(view)
                self.assertFalse(stale.acknowledged)
                self.assertTrue(stale.preserved)
                pull.pull_once(replica)
                current = {g.binding.child_id: g for g in access.grants()}
                self.assertNotEqual(current[ctx["child_id"]].grant_id, a.grant_id)
                self.assertEqual(view.pending(), [])
                b = current[second]
                journal.started(second_profile, "new-b", pack, family_delivery_id=b.binding.family_delivery_id,
                                local_grant_id=b.grant_id)
                for segment in manifest["segments"]:
                    audio = segment["audio"]
                    journal.coverage("new-b", segment["segmentId"], 0, audio["endMs"] - audio["startMs"])
                last = manifest["segments"][-1]
                duration = last["audio"]["endMs"] - last["audio"]["startMs"]
                journal.ended("new-b", last["segmentId"], duration, duration)
                self.assertTrue(uploader.sync_once(view).acknowledged)
                final = plans()
                self.assertEqual(final[ctx["child_id"]]["readingStatus"], "pending")
                self.assertEqual(final[second]["readingStatus"], "completed")
                self.assertTrue(journal.pending())
                self.assertEqual(f.conn.execute("SELECT count(*) FROM reading_sessions WHERE child_id=%s",
                                                (ctx["child_id"],)).fetchone()[0], 0)

    def test_teacher_to_reader_to_dashboards(self):
        from app.auth.passwords import hash_password
        f = self.f
        ctx = f._setup_context()
        db = f.conn
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        archive = root / "sample.zip"
        build_sample(output_path=archive)
        assets = root / "assets"
        assets.mkdir()
        with zipfile.ZipFile(archive) as z:
            manifest = json.loads(z.read("manifest.json"))
            for asset in manifest["assets"]:
                (assets / asset["sha256"]).write_bytes(z.read(asset["path"]))
        pack, _ = f._insert_pack(manifest=manifest)
        from app.ai.reader_qa.reviewed_knowledge import publish_reviewed_knowledge
        first = manifest["segments"][0]
        publish_reviewed_knowledge(db, entry_id="p0-reviewed", pack_id=pack,
            segment_id=first["segmentId"], segment_text=first["text"], quote="水面上",
            answer="纸船落在水面上。", questions=["纸船落在哪里"], review_reference="p0-test-review")
        env = patch.dict(os.environ, {"BESIDE_ASSET_STORE": str(assets)})
        env.start()
        self.addCleanup(env.stop)
        from datetime import datetime, timedelta, timezone
        password = hash_password("test-password")
        for account, role in [("parent-test", "parent"), ("teacher-test", "teacher")]:
            db.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (account, account))
            db.execute("""INSERT INTO account_password_credentials
                (id,account_id,algorithm,iterations,salt,password_digest)
                VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                (account, account, password.salt, password.password_digest))
        db.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('member-test',%s,'parent-test')",
                   (ctx["family_id"],))
        db.execute("INSERT INTO child_access VALUES ('member-test',%s,%s,'guardian')",
                   (ctx["child_id"], ctx["family_id"]))
        db.execute("INSERT INTO classrooms(id,name) VALUES ('class-test','测试班')")
        db.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach-test','teacher-test','class-test','lead')")
        db.execute("INSERT INTO enrollments VALUES ('en-test',%s,'class-test','active')", (ctx["child_id"],))
        db.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
            VALUES ('grant-test','en-test',%s,'class-test','task_feedback','parent-test')""", (ctx["child_id"],))
        def login(role):
            r = f.client.post("/v1/auth/" + role + "/login",
                json={"auth_subject": role + "-test", "password": "test-password"})
            self.assertEqual(r.status_code, 200, r.text)
            return {"Authorization": "Bearer " + r.json()["token"]}
        parent, teacher = login("parent"), login("teacher")
        body = {"classId": "class-test", "packId": pack, "requestKey": "closure-test"}
        r = f.client.post("/v1/teacher/tasks", headers=teacher, json=body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(f.client.post("/v1/teacher/tasks", headers=teacher, json=body).json(), r.json())
        if os.getenv("BESIDE_P0_K1_SSH"):
            from p0_board_transport import run_board_probe
            run_board_probe(os.environ["BESIDE_P0_K1_SSH"], root, ctx, manifest)
            report = f.client.get("/v1/app/parent/dashboard", headers=parent).json()
            board = f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
            self.assertEqual(report["children"][0]["questions"], 1)
            self.assertEqual(board["classes"][0]["tasks"][0]["completed"], 1)
            db.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant-test'")
            return
        def transport(method, url, headers, body, timeout):
            u = urlsplit(url)
            path = u.path + ("?" + u.query if u.query else "")
            response = f.client.request(method, path, headers=headers, content=body)
            return FakeResponse(response.status_code, response.content, response.headers)
        base = "https://example.invalid"
        token = lambda: ctx["token"]
        replica = SyncReplica(root / "replica.sqlite", scope=ctx["binding_id"])
        self.addCleanup(replica.close)
        pull = ChangePullClient(base, token, transport=transport)
        pull.pull_once(replica)
        access = ReplicaReaderAccess(replica)
        grants = access.grants()
        self.assertEqual(len(grants), 1)
        binding = grants[0].binding
        self.assertIsNotNone(binding.assignment_id)
        preparer = FreePackPreparer(PackManifestClient(base, token, transport=transport),
            AssetDownloader(base, token, transport=transport), PackInstaller(root / "library"),
            root / "cache", voice_id=manifest["narrationId"], temp_dir=root)
        installed = preparer.prepare(binding)
        self.assertEqual(installed.manifest, manifest)
        journal = ReadingJournal(root / "journal.sqlite")
        self.addCleanup(journal.close)
        from hardware.reading_scenario import read_assignment
        read_assignment(root, binding, grants[0], access, journal)
        view = AuthorizedJournalView(journal, access)
        uploader = ReadingHttpsClient(base, token, transport=transport)
        while view.pending():
            result = uploader.sync_once(view)
            self.assertTrue(result.acknowledged, result.outcomes)
        report = f.client.get("/v1/app/parent/dashboard", headers=parent).json()
        board = f.client.get("/v1/app/teacher/dashboard", headers=teacher).json()
        self.assertEqual(report["children"][0]["questions"], 1)
        self.assertEqual(board["classes"][0]["tasks"][0]["completed"], 1)
        db.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant-test'")
        pull.pull_once(replica)
        self.assertEqual(access.grants(), ())
