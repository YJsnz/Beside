"""PostgreSQL verification for reviewed cross-edition position mappings."""

import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
import uuid

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.position_mapping import publish_position_mapping, resolve_position_mapping, revoke_position_mapping


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class PositionMappingTests(unittest.TestCase):
    def test_reviewed_mapping_and_revocation(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as conn:
            schema = "mapping_test_" + uuid.uuid4().hex
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    conn.execute(path.read_text(encoding="utf8"), prepare=False)
                for pack, book, segments, expired in (
                    ("old", "book", ["s1", "s2"], False), ("new", "book", ["s1", "t2"], False),
                    ("other", "other-book", ["s1"], False), ("expired", "book", ["s1"], True),
                ):
                    manifest = {"bookId": book, "editionId": pack, "packRevision": 1,
                                "segments": [{"segmentId": s, "text": "测试正文"} for s in segments]}
                    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                    digest = hashlib.sha256(raw).hexdigest()
                    conn.execute("INSERT INTO story_packs VALUES (%s,%s,%s,1,%s)", (pack, book, pack, digest))
                    conn.execute("""INSERT INTO story_pack_publications
                        (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
                        VALUES (%s,%s,%s,'public','review',clock_timestamp() + (%s * interval '1 day'))""",
                        (pack, raw, digest, -1 if expired else 1))
                self.assertEqual(resolve_position_mapping(conn, "old", "s1", "old"), "s1")
                self.assertIsNone(resolve_position_mapping(conn, "old", "s1", "new"))
                self.assertIsNone(resolve_position_mapping(conn, "old", "s1", "other"))
                self.assertIsNone(resolve_position_mapping(conn, "old", "s1", "expired"))
                for args in (("old", "s1", "other", "s1"), ("old", "missing", "new", "t2"),
                             ("old", "s1", "new", "missing"), ("old", "s1", "expired", "s1")):
                    with self.assertRaises(ValueError):
                        publish_position_mapping(conn, *args, "review")
                mapping = publish_position_mapping(conn, "old", "s1", "new", "t2", "review")
                self.assertEqual(publish_position_mapping(conn, "old", "s1", "new", "t2", "review"), mapping)
                self.assertEqual(resolve_position_mapping(conn, "old", "s1", "new"), "t2")
                self.assertIsNone(resolve_position_mapping(conn, "new", "t2", "old"))
                with self.assertRaises(ValueError):
                    publish_position_mapping(conn, "old", "s2", "new", "t2", "review")
                with self.assertRaises(psycopg.errors.CheckViolation):
                    conn.execute("UPDATE story_pack_segment_mappings SET target_segment_id='s1' WHERE id=%s", (mapping,))
                with self.assertRaises(psycopg.errors.CheckViolation):
                    conn.execute("DELETE FROM story_pack_segment_mappings WHERE id=%s", (mapping,))
                self.assertTrue(revoke_position_mapping(conn, mapping))
                self.assertTrue(revoke_position_mapping(conn, mapping))
                self.assertIsNone(resolve_position_mapping(conn, "old", "s1", "new"))
                replacement = publish_position_mapping(conn, "old", "s1", "new", "s1", "new-review")
                self.assertNotEqual(mapping, replacement)
                self.assertEqual(resolve_position_mapping(conn, "old", "s1", "new"), "s1")
            finally:
                conn.execute("SET search_path TO public")
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
