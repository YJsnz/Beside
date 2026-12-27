"""Optional isolated PostgreSQL verification for the knowledge export query."""
import os
from pathlib import Path
import unittest
import uuid

from software.server.app.ai.reader_qa.knowledge_export import export_knowledge
from software.server.app.ai.reader_qa.reviewed_knowledge import (
    publish_reviewed_knowledge, revoke_reviewed_knowledge)

URL = os.environ.get("BESIDE_TEST_DATABASE_URL")
DB = Path(__file__).resolve().parents[1] / "software/server/db"


@unittest.skipUnless(URL, "isolated PostgreSQL required")
class KnowledgeExportDatabaseTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.db = psycopg.connect(URL, autocommit=True)
        self.schema = "knowledge_export_" + uuid.uuid4().hex[:12]
        self.db.execute(f'CREATE SCHEMA "{self.schema}"')
        self.addCleanup(self.cleanup_database)
        self.db.execute(f'SET search_path TO "{self.schema}", public')
        for name in ("001_core.sql", "005_reviewed_reader_knowledge.sql"):
            self.db.execute((DB / name).read_text(encoding="utf-8"))
        for pack in ("pack-a", "pack-b"):
            self.db.execute("INSERT INTO story_packs (id,book_id,edition_id,revision,manifest_key) "
                            "VALUES (%s,%s,%s,1,%s)", (pack, "book-" + pack, "ed", "manifest-" + pack))
            publish_reviewed_knowledge(self.db, entry_id="qa-" + pack, pack_id=pack, segment_id="seg",
                segment_text="荷叶挡住了纸船。", quote="荷叶挡住了纸船。", answer="荷叶挡住了纸船。",
                questions=["谁挡住了纸船"], review_reference="review")

    def cleanup_database(self):
        try:
            self.db.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
        finally:
            self.db.close()

    def test_export_scoped_and_revoked_entries(self):
        manifest = {"bookId": "book-pack-a", "editionId": "ed", "packRevision": 1,
                    "segments": [{"segmentId": "seg", "text": "荷叶挡住了纸船。"}]}
        exported = export_knowledge(self.db, "pack-a", manifest)
        self.assertEqual([e["id"] for e in exported["entries"]], ["qa-pack-a"])
        revoke_reviewed_knowledge(self.db, "qa-pack-a")
        self.assertEqual(export_knowledge(self.db, "pack-a", manifest)["entries"], [])
        self.assertEqual(len(export_knowledge(self.db, "pack-b", manifest)["entries"]), 1)
        manifest["segments"][0]["text"] = "wrong"
        with self.assertRaises(ValueError):
            export_knowledge(self.db, "pack-b", manifest)
