"""Class-scoped publication metadata is immutable and cannot change owners."""
import os
from pathlib import Path
import unittest

import test_private_packs as private_fixture
from content.storypack.compiler.build_sample import build_sample


@unittest.skipUnless(private_fixture.fixtures.SERVER_AVAILABLE and os.getenv("BESIDE_TEST_DATABASE_URL"),
                     "需要隔离 PostgreSQL")
class ClassPublicationTests(unittest.TestCase):
    setUp = private_fixture.PrivatePackTests.setUp

    def test_scope_and_idempotency(self):
        import psycopg
        from app.catalog import private_packs, publications
        conn = self.f.conn
        conn.execute("INSERT INTO classrooms(id,name) VALUES ('class-a','A'),('class-b','B')")
        archive = self.root / "sample.zip"
        build_sample(output_path=archive)
        root = self.root / "pack"
        root.mkdir()
        private_packs._extract(archive.read_bytes(), root)
        args = (conn, root / "manifest.json", root, self.root / "store")
        pack = publications.publish_story_pack(*args, "class", None, "review-1", class_id="class-a")
        self.assertEqual(pack, publications.publish_story_pack(*args, "class", None, "review-1", class_id="class-a"))
        with self.assertRaises(publications.PublicationConflict):
            publications.publish_story_pack(*args, "class", None, "review-1", class_id="class-b")
        with self.assertRaises(publications.PublicationConflict):
            publications.publish_story_pack(*args, "public", None, "review-1")
        with self.assertRaises(publications.InvalidPublicationInput):
            publications.publish_story_pack(*args, "class", None, "review-1", class_id="missing")
        self.assertEqual(conn.execute("SELECT visibility,family_id,class_id FROM story_pack_publications").fetchone(),
                         ("class", None, "class-a"))
        with self.assertRaises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE story_pack_publications SET class_id='class-b' WHERE pack_id=%s", (pack,))
