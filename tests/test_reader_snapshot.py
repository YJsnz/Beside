"""Exercise authenticated free-reading snapshots against isolated PostgreSQL."""

import unittest
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile

import test_published_manifest_access as manifest_tests
from device.reader.sync.change_pull import ChangePullClient
from device.reader.sync.reader_access import ReplicaReaderAccess
from device.reader.sync.replica import SyncReplica
from device.reader.library.asset_download import AssetDownloader
from device.reader.library.free_prepare import FreePackPreparer
from device.reader.library.installer import PackInstaller
from device.reader.library.pack_client import PackManifestClient
from content.storypack.compiler.build_sample import build_sample
from test_question_sync import FakeResponse


@unittest.skipUnless(manifest_tests.SERVER_AVAILABLE, "server dependencies required")
class ReaderSnapshotRouteTests(unittest.TestCase):
    def test_bad_credentials_and_query_are_rejected_before_database(self):
        from app import main
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        with TestClient(main.app) as client, patch("app.sync.routes.load_snapshot") as load:
            self.assertEqual(client.get("/v1/changes").status_code, 401)
            headers = {"Authorization": "Bearer " + "A" * 43}
            for query in ("?scope=other", "?cursor=", "?cursor=a&cursor=b", "?snapshot=0"):
                self.assertEqual(client.get("/v1/changes" + query, headers=headers).status_code, 400)
            load.assert_not_called()


@unittest.skipUnless(manifest_tests.SERVER_AVAILABLE, "server dependencies required")
class ReaderSnapshotDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = manifest_tests.PublishedManifestIntegrationTests(
            "test_public_manifest_requires_active_grant_and_returns_bytes")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        # The published-manifest fixture predates family plans.
        for name in ("012_question_requests.sql", "013_family_plans.sql", "014_family_plan_requests.sql",
                     "015_question_family_delivery.sql", "019_device_sync_receipts.sql", "035_class_reminders.sql"):
            self.fixture.conn.execute((manifest_tests.DB_DIR / name).read_text(encoding="utf-8"))

    def test_pull_scopes_grants_and_removes_revoked_access(self):
        f = self.fixture
        first, other = f._setup_context(), f._setup_context()
        manifest = {"bookId": "book", "editionId": "edition", "packRevision": 1,
                    "segments": [{"segmentId": "seg", "text": "纸船停在荷叶旁。"}]}
        pack, _ = f._insert_pack(manifest=manifest)
        grant = f._insert_grant(first["profile_id"], pack)
        f._insert_grant(other["profile_id"], pack)
        from app.ai.reader_qa.reviewed_knowledge import publish_reviewed_knowledge
        publish_reviewed_knowledge(f.conn, entry_id="answer", pack_id=pack, segment_id="seg",
            segment_text="纸船停在荷叶旁。", quote="荷叶旁", answer="纸船停在荷叶旁。",
            questions=["纸船在哪里"], review_reference="review")

        def transport(method, url, headers, body, timeout):
            from urllib.parse import urlsplit
            response = f.client.get(urlsplit(url).path + ("?" + urlsplit(url).query if urlsplit(url).query else ""),
                                    headers=headers)
            return FakeResponse(response.status_code, response.content)

        replica = SyncReplica(":memory:", scope=first["binding_id"])
        self.addCleanup(replica.close)
        client = ChangePullClient("https://example.invalid", lambda: first["token"], transport=transport)
        client.pull_once(replica)
        access = ReplicaReaderAccess(replica)
        result = access.resolve_access(first["child_id"], "book")
        self.assertEqual(result.binding.pack_id, pack)
        self.assertEqual(result.knowledge_entries[0]["id"], "answer")
        self.assertFalse(access.authorize_child(other["child_id"]))
        f.conn.execute("UPDATE device_pack_grants SET revoked_at=now() WHERE id=%s", (grant,))
        client.pull_once(replica)
        self.assertIsNone(access.resolve_access(first["child_id"], "book"))
        f.conn.execute("UPDATE device_credentials SET revoked_at=now() WHERE id=%s", (first["credential_id"],))
        self.assertEqual(f.client.get("/v1/changes", headers={"Authorization": "Bearer " + first["token"]}).status_code, 401)

    def test_same_book_sources_are_independent_and_revoked_sources_disappear(self):
        from test_family_delivery_list import FamilyDeliveryListIntegrationTests
        f = self.fixture
        family = FamilyDeliveryListIntegrationTests()
        family.conn = f.conn
        context, other = f._setup_context(), f._setup_context()
        manifest = {"bookId": "book", "editionId": "edition", "packRevision": 1,
                    "segments": [{"segmentId": "seg", "text": "纸船停在荷叶旁。"}]}
        pack, _ = f._insert_pack(manifest=manifest)
        free = f._insert_grant(context["profile_id"], pack)
        assignment, grant = f._insert_assignment(context["child_id"], pack)
        plan, delivery = family._create_family_delivery(context, pack)
        family._create_family_delivery(other, pack)

        def snapshot():
            response = f.client.get("/v1/changes", headers={"Authorization": "Bearer " + context["token"]})
            self.assertEqual(response.status_code, 200, response.text)
            return {item["id"]: item["value"] for item in response.json()["changes"]}

        values = snapshot()
        self.assertEqual(set(values), {free, assignment, delivery})
        self.assertIsNone(values[free]["binding"]["assignment_id"])
        self.assertEqual(values[assignment]["binding"]["assignment_id"], assignment)
        self.assertEqual(values[delivery]["binding"]["family_delivery_id"], delivery)
        expiry = f.conn.execute("SELECT expires_at FROM class_grants WHERE id=%s", (grant,)).fetchone()[0]
        self.assertLessEqual(values[assignment]["expiresAtMs"], int(expiry.timestamp() * 1000))
        f.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (grant,))
        f.conn.execute("UPDATE family_plans SET status='cancelled' WHERE id=%s", (plan,))
        self.assertEqual(set(snapshot()), {free})

    def test_family_pending_question_reauthorizes_and_deduplicates(self):
        from test_family_delivery_list import FamilyDeliveryListIntegrationTests
        from device.reader.dialogue.pending_questions import PendingQuestionStore
        from device.reader.dialogue.question_sync import QuestionSyncClient
        f = self.fixture
        family = FamilyDeliveryListIntegrationTests()
        family.conn = f.conn
        context = f._setup_context()
        manifest = {"bookId": "book", "editionId": "edition", "packRevision": 1,
                    "segments": [{"segmentId": "seg", "text": "纸船停在荷叶旁。"}]}
        pack, _ = f._insert_pack(manifest=manifest)
        f._insert_grant(context["profile_id"], pack)
        plan, delivery = family._create_family_delivery(context, pack)
        store = PendingQuestionStore(":memory:")
        self.addCleanup(store.close)
        store.enqueue("event", context["child_id"], "book", "edition", "seg", "纸船在哪里",
            upload_context={"profile_id": context["profile_id"], "pack_id": pack,
                            "family_delivery_id": delivery})
        sent = []
        def transport(method, url, headers, body, timeout):
            sent.append(json.loads(body))
            response = f.client.post("/v1/questions", headers=headers, content=body)
            return FakeResponse(response.status_code, response.content)
        client = QuestionSyncClient("https://example.invalid", lambda: context["token"],
                                    transport=transport, store=store)
        result = client.sync_once(context["child_id"], "book", "edition", "seg",
                                  context_resolver=store.get_upload_context)
        self.assertEqual(result.confirmed, ["event"])
        self.assertEqual(sent[0]["delivery_id"], delivery)
        self.assertEqual(f.conn.execute("SELECT family_delivery_id FROM question_requests").fetchone()[0], delivery)
        headers = {"Authorization": "Bearer " + context["token"]}
        self.assertFalse(f.client.post("/v1/questions", headers=headers, json=sent[0]).json()["created"])
        unscoped = dict(sent[0])
        del unscoped["delivery_id"]
        self.assertEqual(f.client.post("/v1/questions", headers=headers, json=unscoped).status_code, 409)
        conflict = dict(sent[0], assignment_id="assignment")
        self.assertEqual(f.client.post("/v1/questions", headers=headers, json=conflict).status_code, 400)
        wrong = dict(sent[0], delivery_id="other")
        self.assertEqual(f.client.post("/v1/questions", headers=headers, json=wrong).status_code, 404)
        f.conn.execute("UPDATE family_plans SET status='cancelled' WHERE id=%s", (plan,))
        self.assertEqual(f.client.post("/v1/questions", headers=headers, json=sent[0]).status_code, 404)

    def test_selected_sources_survive_host_and_revocation_round_trip(self):
        import test_reader_runtime
        from test_family_delivery_list import FamilyDeliveryListIntegrationTests
        from test_spoken_question import Recognizer, Microphone, endpoint
        from device.reader.sync.authorized_journal import AuthorizedJournalView
        from device.reader.sync.https_client import ReadingHttpsClient
        from device.reader.sync.journaled_reader import JournaledReader
        from device.reader.sync.reading_journal import ReadingJournal
        f = self.fixture
        fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        context = f._setup_context()
        manifest = {"bookId": fixture.books[0], "editionId": fixture.sample["editionId"],
                    "packRevision": 1, "segments": [dict(s, audio={"asset": "audio/book.wav",
                        "startMs": i * 400, "endMs": (i + 1) * 400})
                        for i, s in enumerate(fixture.sample["segments"])]}
        pack, _ = f._insert_pack(manifest=manifest)
        f._insert_grant(context["profile_id"], pack)
        assignment, _ = f._insert_assignment(context["child_id"], pack)
        family = FamilyDeliveryListIntegrationTests()
        family.conn = f.conn
        plan, delivery = family._create_family_delivery(context, pack)

        def transport(method, url, headers, body, timeout):
            parts = urlsplit(url)
            path = parts.path + ("?" + parts.query if parts.query else "")
            response = (f.client.get(path, headers=headers) if method == "GET" else
                        f.client.post(parts.path, headers=headers, content=body))
            return FakeResponse(response.status_code, response.content)

        replica = SyncReplica(":memory:", scope=context["binding_id"])
        self.addCleanup(replica.close)
        pull = ChangePullClient("https://example.invalid", lambda: context["token"], transport=transport)
        pull.pull_once(replica)
        access = ReplicaReaderAccess(replica)
        journal = ReadingJournal(":memory:")
        self.addCleanup(journal.close)
        runtime = fixture.runtime
        self.addCleanup(runtime.close)
        from device.reader.host import make_alsa_reader_factory
        from device.reader.session.offline_reader import OfflineReader
        factory = make_alsa_reader_factory(library_root=fixture.library,
                                           sqlite_path=fixture.root / "progress.sqlite3")
        def simulated_reader(**kwargs):
            return OfflineReader(**{key: kwargs[key] for key in ("library_root", "sqlite_path", "book_id",
                "edition_id", "pack_revision", "child_id", "session_id")}, sink=fixture.frames.append, chunk_frames=100)
        def open_reader(binding):
            source = next(g for g in access.source_grants(binding.child_id, binding.book_id)
                          if access.access_for_grant(binding.child_id, binding.book_id, g.grant_id).binding == binding)
            with patch("device.reader.host.AlsaOfflineReader", side_effect=simulated_reader):
                return JournaledReader(factory(binding), journal, binding, source.grant_id)
        runtime.source_access, runtime.authorize_child, runtime.reader_factory = access, access.authorize_child, open_reader
        runtime.select_child(context["child_id"])
        self.assertEqual(runtime.scan(fixture.uids[0]), "source_choice_required")
        runtime.source_move(1)
        self.assertEqual(runtime.source_confirm(), "opened")
        self.assertEqual(runtime.access.binding.family_delivery_id, delivery)
        runtime.step()
        result = runtime.ask(Recognizer("火星上有几颗星星"), Microphone(), event_id="pending",
                             endpoint_factory=endpoint, play_answer=lambda _: None)
        self.assertTrue(result.flow.is_pending)
        f.conn.execute("UPDATE family_plans SET status='cancelled' WHERE id=%s", (plan,))
        pull.pull_once(replica)
        with self.assertRaises(PermissionError):
            runtime.step()
        self.assertEqual(runtime.scan(fixture.uids[0]), "source_choice_required")
        runtime.source_move(1)
        self.assertEqual(runtime.source_confirm(), "opened")
        self.assertEqual(runtime.access.binding.assignment_id, assignment)
        runtime.step()
        runtime.close_book()
        view = AuthorizedJournalView(journal, access)
        self.assertTrue(view.pending())
        uploader = ReadingHttpsClient("https://example.invalid", lambda: context["token"], transport=transport)
        for _ in range(10):
            if not view.pending():
                break
            result = uploader.sync_once(view)
            self.assertTrue(result.acknowledged, result.outcomes)
        self.assertEqual(view.pending(), [])
        self.assertTrue(journal.pending())  # revoked family events remain local
        self.assertEqual(f.conn.execute("SELECT count(*) FROM reading_sessions WHERE assignment_id=%s",
                                        (assignment,)).fetchone()[0], 1)

    def test_authorized_download_install_and_revocation(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        store = root / "store"
        store.mkdir()
        env = patch.dict(os.environ, {"BESIDE_ASSET_STORE": str(store)})
        env.start()
        self.addCleanup(env.stop)
        archive = root / "sample.zip"
        build_sample(output_path=archive)
        with zipfile.ZipFile(archive) as z:
            manifest = json.loads(z.read("manifest.json"))
            for asset in manifest["assets"]:
                (store / asset["sha256"]).write_bytes(z.read(asset["path"]))
        f = self.fixture
        context = f._setup_context()
        pack_id, _ = f._insert_pack(manifest=manifest)
        grant = f._insert_grant(context["profile_id"], pack_id)
        def transport(method, url, headers, body, timeout):
            parts = urlsplit(url)
            response = f.client.get(parts.path + ("?" + parts.query if parts.query else ""), headers=headers)
            return FakeResponse(response.status_code, response.content, response.headers)
        replica = SyncReplica(":memory:", scope=context["binding_id"])
        self.addCleanup(replica.close)
        ChangePullClient("https://example.invalid", lambda: context["token"], transport=transport).pull_once(replica)
        binding = ReplicaReaderAccess(replica).resolve_access(context["child_id"], manifest["bookId"]).binding
        installer = PackInstaller(root / "library")
        preparer = FreePackPreparer(PackManifestClient("https://example.invalid", lambda: context["token"],
                transport=transport), AssetDownloader("https://example.invalid", lambda: context["token"],
                transport=transport), installer, root / "cache", voice_id=manifest["narrationId"], temp_dir=root)
        installed = preparer.prepare(binding)
        self.assertEqual(installed.manifest, manifest)
        f.conn.execute("UPDATE device_pack_grants SET revoked_at=now() WHERE id=%s", (grant,))
        from device.reader.library.pack_client import HttpStatusError
        with self.assertRaises(HttpStatusError):
            preparer.prepare(binding)


if __name__ == "__main__":
    unittest.main()
