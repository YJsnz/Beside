"""Exercise authenticated free-reading snapshots against isolated PostgreSQL."""

import unittest

import test_published_manifest_access as manifest_tests
from device.reader.sync.change_pull import ChangePullClient
from device.reader.sync.reader_access import ReplicaReaderAccess
from device.reader.sync.replica import SyncReplica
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


if __name__ == "__main__":
    unittest.main()
