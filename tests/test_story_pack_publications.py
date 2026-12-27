"""Tests for PACK-01 trusted StoryPack publication.

The tests run against an isolated temporary PostgreSQL schema containing
migrations 001 through 011 and use only temporary filesystem directories.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

try:
    import psycopg
except ImportError:
    psycopg = None

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = REPOSITORY_ROOT / "software" / "server"
MIGRATIONS_DIR = SERVER_ROOT / "db"
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.catalog import publications  # noqa: E402


def _database_url():
    value = os.environ.get("BESIDE_TEST_DATABASE_URL")
    if value is not None and value.strip():
        return value.strip()
    return None


def _connect(url, schema):
    conn = psycopg.connect(url, autocommit=True)
    conn.execute(f'SET search_path TO "{schema}", public')
    return conn


def _make_manifest(
    base_dir,
    *,
    book_id="book-tiny",
    edition_id="edition-tiny",
    revision=1,
    title="Tiny Story",
    expires_at="2035-12-31T23:59:59Z",
    review_reference="review-test-1",
    asset_path="audio/seg-1.bin",
    asset_bytes=b"tiny-asset-bytes",
    segment_text="Once upon a tiny time.",
):
    pack_root = Path(base_dir) / ("pack-" + uuid.uuid4().hex)
    asset_file = pack_root.joinpath(*asset_path.split("/"))
    asset_file.parent.mkdir(parents=True, exist_ok=True)
    asset_file.write_bytes(asset_bytes)
    manifest = {
        "manifestVersion": 1,
        "bookId": book_id,
        "editionId": edition_id,
        "packRevision": revision,
        "language": "en",
        "narrationId": "narrator-1",
        "title": title,
        "rights": {
            "scope": "test use",
            "expiresAt": expires_at,
            "reviewReference": review_reference,
        },
        "sources": [
            {"id": "source-1", "provenance": "test fixture"}
        ],
        "assets": [
            {
                "path": asset_path,
                "size": len(asset_bytes),
                "sha256": hashlib.sha256(asset_bytes).hexdigest(),
                "durationMs": 1000,
            }
        ],
        "segments": [
            {
                "segmentId": "segment-1",
                "page": 1,
                "chapterId": "chapter-1",
                "text": segment_text,
                "audio": {
                    "asset": asset_path,
                    "startMs": 0,
                    "endMs": 500,
                },
                "sourceId": "source-1",
            }
        ],
    }
    manifest_path = pack_root / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest_path, pack_root, manifest


def _canonical_bytes(manifest):
    return json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _row_count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _insert_family(conn, family_id="family-1"):
    conn.execute(
        "INSERT INTO families (id, label) VALUES (%s, %s)",
        (family_id, "Test Family"),
    )


def _advisory_key(manifest):
    material = json.dumps(
        [
            manifest["bookId"],
            manifest["editionId"],
            manifest["packRevision"],
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return int.from_bytes(
        hashlib.sha256(material).digest()[:8], "big", signed=True
    )


@unittest.skipIf(psycopg is None, "psycopg is unavailable")
class StoryPackPublicationTests(unittest.TestCase):
    def setUp(self):
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self.temp_path = Path(self._temp_dir.name)

        if psycopg is None:
            self.skipTest("psycopg is unavailable")
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "pack01_" + uuid.uuid4().hex
        try:
            admin = psycopg.connect(url, autocommit=True)
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")

        self.addCleanup(self._drop_schema, admin, schema)
        admin.execute(f'CREATE SCHEMA "{schema}"')
        admin.execute(f'SET search_path TO "{schema}", public')
        for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
            admin.execute(migration.read_text(encoding="utf-8"))

        self.database = (url, schema)
        self.conn = _connect(url, schema)
        self.addCleanup(self.conn.close)

    @staticmethod
    def _drop_schema(admin, schema):
        try:
            admin.execute("SET search_path TO public")
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        finally:
            admin.close()

    def test_valid_publish_stores_manifest_metadata_and_assets(self):
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        review_reference = "human review 2026-01"

        pack_id = publications.publish_story_pack(
            self.conn,
            manifest_path=manifest_path,
            asset_root=asset_root,
            store_root=store_root,
            visibility="public",
            family_id=None,
            review_reference=review_reference,
        )

        self.assertIsInstance(pack_id, str)
        self.assertTrue(pack_id)
        pack_row = self.conn.execute(
            """
            SELECT book_id, edition_id, revision, manifest_key
              FROM story_packs
             WHERE id = %s
            """,
            (pack_id,),
        ).fetchone()
        self.assertEqual(
            pack_row,
            (
                "book-tiny",
                "edition-tiny",
                1,
                hashlib.sha256(_canonical_bytes(manifest)).hexdigest(),
            ),
        )

        pub_row = self.conn.execute(
            """
            SELECT manifest_bytes, manifest_sha256, visibility, family_id,
                   review_reference, expires_at
              FROM story_pack_publications
             WHERE pack_id = %s
            """,
            (pack_id,),
        ).fetchone()
        self.assertIsNotNone(pub_row)
        manifest_bytes, manifest_sha256, visibility, family_id, review, expires = (
            pub_row
        )
        self.assertEqual(
            bytes(manifest_bytes), _canonical_bytes(manifest)
        )
        self.assertEqual(
            manifest_sha256,
            hashlib.sha256(manifest_bytes).hexdigest(),
        )
        self.assertEqual(visibility, "public")
        self.assertIsNone(family_id)
        self.assertEqual(review, review_reference)
        self.assertEqual(
            expires.astimezone(timezone.utc),
            datetime(2035, 12, 31, 23, 59, 59, tzinfo=timezone.utc),
        )

        asset = manifest["assets"][0]
        stored_asset = Path(store_root) / asset["sha256"]
        self.assertEqual(
            stored_asset.read_bytes(), b"tiny-asset-bytes"
        )

    def test_duplicate_publish_is_idempotent_and_changed_content_conflicts(
        self,
    ):
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"

        first_id = publications.publish_story_pack(
            self.conn,
            manifest_path,
            asset_root,
            store_root,
            "public",
            None,
            "review-1",
        )
        second_id = publications.publish_story_pack(
            self.conn,
            manifest_path,
            asset_root,
            store_root,
            "public",
            None,
            "review-1",
        )
        self.assertEqual(second_id, first_id)
        self.assertEqual(_row_count(self.conn, "story_packs"), 1)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 1
        )

        # Same book/edition/revision with changed canonical content is rejected.
        manifest["title"] = "Changed Title"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        with self.assertRaises(publications.PublicationConflict):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "review-1",
            )
        self.assertEqual(_row_count(self.conn, "story_packs"), 1)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 1
        )

    def test_same_content_different_scope_or_review_conflicts(self):
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        _insert_family(self.conn, "family-a")

        pack_id = publications.publish_story_pack(
            self.conn,
            manifest_path,
            asset_root,
            store_root,
            "public",
            None,
            "review-1",
        )

        with self.assertRaises(publications.PublicationConflict):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "review-2",
            )
        with self.assertRaises(publications.PublicationConflict):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "family",
                "family-a",
                "review-1",
            )
        self.assertEqual(_row_count(self.conn, "story_packs"), 1)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 1
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id FROM story_packs"
            ).fetchone()[0],
            pack_id,
        )

    def test_missing_review_reference_is_rejected(self):
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"

        for review in (None, "", "   "):
            with self.assertRaises(publications.InvalidPublicationInput):
                publications.publish_story_pack(
                    self.conn,
                    manifest_path,
                    asset_root,
                    store_root,
                    "public",
                    None,
                    review,
                )
        self.assertEqual(_row_count(self.conn, "story_packs"), 0)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 0
        )
        self.assertTrue(
            not store_root.exists() or not any(store_root.iterdir())
        )

    def test_invalid_manifest_and_duplicate_json_keys_are_rejected(self):
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"

        invalid = dict(manifest)
        invalid.pop("title")
        manifest_path.write_text(
            json.dumps(invalid, ensure_ascii=False),
            encoding="utf-8",
        )
        with self.assertRaises(publications.InvalidStoryPackManifest):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "r",
            )

        duplicate_path, duplicate_root, duplicate_manifest = _make_manifest(
            self.temp_path
        )
        raw = json.dumps(duplicate_manifest, ensure_ascii=False)
        duplicated = raw[:-1] + ',"bookId":"other-book"}'
        duplicate_path.write_text(duplicated, encoding="utf-8")
        with self.assertRaises(publications.InvalidStoryPackManifest):
            publications.publish_story_pack(
                self.conn,
                duplicate_path,
                duplicate_root,
                store_root,
                "public",
                None,
                "r",
            )
        self.assertEqual(_row_count(self.conn, "story_packs"), 0)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 0
        )

    def test_tampered_assets_and_corrupt_store_asset_rejected(self):
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        asset_file = asset_root / "audio" / "seg-1.bin"
        original = asset_file.read_bytes()

        # Tampered source asset fails verification.
        asset_file.write_bytes(b"X" * len(original))
        with self.assertRaises(publications.InvalidStoryPackManifest):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "r",
            )
        self.assertEqual(_row_count(self.conn, "story_packs"), 0)

        # Restore source, then pre-create a corrupt content-addressed object.
        asset_file.write_bytes(original)
        store_root.mkdir(parents=True, exist_ok=True)
        digest = manifest["assets"][0]["sha256"]
        corrupt_path = store_root / digest
        corrupt_path.write_bytes(b"corrupt-existing-asset")
        with self.assertRaises(publications.AssetVerificationError):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "r",
            )
        self.assertEqual(
            corrupt_path.read_bytes(), b"corrupt-existing-asset"
        )
        self.assertEqual(_row_count(self.conn, "story_packs"), 0)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 0
        )

    def test_expired_rights_against_database_clock_rejected(self):
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path, expires_at="2000-01-01T00:00:00Z"
        )
        store_root = self.temp_path / "store"

        with self.assertRaises(publications.InvalidPublicationInput):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "r",
            )
        self.assertEqual(_row_count(self.conn, "story_packs"), 0)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 0
        )

    def test_rights_expiry_during_asset_copy_is_rejected(self):
        url, schema = self.database
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path
        )
        deadline = self.conn.execute(
            "SELECT clock_timestamp() + interval '1 second'"
        ).fetchone()[0]
        manifest["rights"]["expiresAt"] = deadline.astimezone(
            timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        store_root = self.temp_path / "store"
        original_copy_assets = publications._copy_verified_assets
        observer = _connect(url, schema)

        def copy_assets_until_expired(
            manifest_value, asset_root_value, store_resolved
        ):
            original_copy_assets(
                manifest_value, asset_root_value, store_resolved
            )
            while observer.execute(
                "SELECT clock_timestamp() < %s", (deadline,)
            ).fetchone()[0]:
                time.sleep(0.02)

        try:
            with mock.patch.object(
                publications,
                "_copy_verified_assets",
                side_effect=copy_assets_until_expired,
            ):
                with self.assertRaises(
                    publications.InvalidPublicationInput
                ):
                    publications.publish_story_pack(
                        self.conn,
                        manifest_path,
                        asset_root,
                        store_root,
                        "public",
                        None,
                        "r",
                    )
        finally:
            observer.close()

        self.assertEqual(_row_count(self.conn, "story_packs"), 0)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 0
        )

    def test_unsupported_atomic_install_fails_closed_without_partial_file(
        self,
    ):
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        digest = manifest["assets"][0]["sha256"]
        dest_path = store_root / digest

        def unsupported(*_args, **_kwargs):
            raise OSError(errno.EOPNOTSUPP, "operation not supported")

        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(publications.os, "link", unsupported)
            )
            if os.name == "nt":
                stack.enter_context(
                    mock.patch.object(
                        publications.os, "rename", unsupported
                    )
                )

            with self.assertRaises(publications.AssetVerificationError):
                publications.publish_story_pack(
                    self.conn,
                    manifest_path,
                    asset_root,
                    store_root,
                    "public",
                    None,
                    "r",
                )

        self.assertFalse(dest_path.exists())
        self.assertEqual(list(store_root.iterdir()), [])
        self.assertEqual(_row_count(self.conn, "story_packs"), 0)
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 0
        )

    @unittest.skipUnless(os.name == "nt", "Windows-only rename fallback")
    def test_windows_atomic_rename_fallback_when_hard_link_unsupported(
        self,
    ):
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        digest = manifest["assets"][0]["sha256"]
        dest_path = store_root / digest

        def unsupported(*_args, **_kwargs):
            raise OSError(errno.EOPNOTSUPP, "operation not supported")

        with mock.patch.object(publications.os, "link", unsupported):
            pack_id = publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "r",
            )

        self.assertIsInstance(pack_id, str)
        self.assertTrue(pack_id)
        self.assertEqual(
            dest_path.read_bytes(), b"tiny-asset-bytes"
        )
        self.assertEqual(
            [path.name for path in store_root.iterdir()], [digest]
        )

    def test_rights_expiry_during_advisory_lock_wait_is_rejected(self):
        url, schema = self.database
        conn = self.conn
        expires_at = (
            conn.execute(
                "SELECT clock_timestamp() + interval '2 seconds'"
            ).fetchone()[0]
        )
        manifest_path, asset_root, manifest = _make_manifest(
            self.temp_path,
            expires_at=expires_at.astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            ),
        )
        store_root = self.temp_path / "store"
        key = _advisory_key(manifest)

        release = threading.Event()
        holder_ready = threading.Event()
        holder = _connect(url, schema)
        publisher = _connect(url, schema)
        publisher_pid = publisher.execute(
            "SELECT pg_backend_pid()"
        ).fetchone()[0]
        result = {}

        def hold_lock():
            try:
                with holder.transaction():
                    holder.execute(
                        "SELECT pg_advisory_xact_lock(%s)", (key,)
                    )
                    holder_ready.set()
                    release.wait(10)
            finally:
                holder.close()

        def publish():
            try:
                result["id"] = publications.publish_story_pack(
                    publisher,
                    manifest_path,
                    asset_root,
                    store_root,
                    "public",
                    None,
                    "r",
                )
            except BaseException as exc:
                result["error"] = exc

        holder_thread = threading.Thread(
            target=hold_lock, daemon=True
        )
        publisher_thread = threading.Thread(
            target=publish, daemon=True
        )
        try:
            holder_thread.start()
            self.assertTrue(holder_ready.wait(5))
            publisher_thread.start()

            deadline = time.monotonic() + 5
            waiting = False
            while time.monotonic() < deadline:
                waiting = (
                    conn.execute(
                        """
                        SELECT count(*)
                          FROM pg_locks
                         WHERE pid = %s
                           AND locktype = 'advisory'
                           AND NOT granted
                        """,
                        (publisher_pid,),
                    ).fetchone()[0]
                    > 0
                )
                if waiting:
                    break
                time.sleep(0.02)
            self.assertTrue(waiting)
            self.assertTrue(
                conn.execute(
                    "SELECT clock_timestamp() < %s", (expires_at,)
                ).fetchone()[0]
            )

            remaining = (
                expires_at
                - conn.execute("SELECT clock_timestamp()").fetchone()[0]
            ).total_seconds()
            if remaining > 0:
                time.sleep(remaining + 0.25)
            release.set()
            holder_thread.join(timeout=5)
            publisher_thread.join(timeout=10)
        finally:
            release.set()
            holder_thread.join(timeout=5)
            publisher_thread.join(timeout=10)
            publisher.close()

        self.assertFalse(publisher_thread.is_alive())
        self.assertIsInstance(
            result.get("error"), publications.InvalidPublicationInput
        )
        self.assertEqual(_row_count(conn, "story_packs"), 0)
        self.assertEqual(
            _row_count(conn, "story_pack_publications"), 0
        )

    def test_family_scope_records_owner_and_validates_family(self):
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        _insert_family(self.conn, "family-1")

        with self.assertRaises(publications.InvalidPublicationInput):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "family",
                None,
                "r",
            )
        with self.assertRaises(publications.InvalidPublicationInput):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "family",
                "missing-family",
                "r",
            )
        with self.assertRaises(publications.InvalidPublicationInput):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                "family-1",
                "r",
            )

        pack_id = publications.publish_story_pack(
            self.conn,
            manifest_path,
            asset_root,
            store_root,
            "family",
            "family-1",
            "r",
        )
        row = self.conn.execute(
            """
            SELECT visibility, family_id
              FROM story_pack_publications
             WHERE pack_id = %s
            """,
            (pack_id,),
        ).fetchone()
        self.assertEqual(row, ("family", "family-1"))

        self.assertEqual(
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "family",
                "family-1",
                "r",
            ),
            pack_id,
        )

    def test_published_database_records_are_immutable(self):
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        pack_id = publications.publish_story_pack(
            self.conn,
            manifest_path,
            asset_root,
            store_root,
            "public",
            None,
            "r",
        )

        forbidden_statements = [
            (
                "UPDATE story_pack_publications SET review_reference = 'changed' "
                "WHERE pack_id = %s",
                (pack_id,),
            ),
            (
                "UPDATE story_pack_publications SET manifest_bytes = 'changed' "
                "WHERE pack_id = %s",
                (pack_id,),
            ),
            (
                "DELETE FROM story_pack_publications WHERE pack_id = %s",
                (pack_id,),
            ),
            (
                "UPDATE story_packs SET book_id = 'other' WHERE id = %s",
                (pack_id,),
            ),
            (
                "UPDATE story_packs SET edition_id = 'other' WHERE id = %s",
                (pack_id,),
            ),
            (
                "UPDATE story_packs SET revision = 99 WHERE id = %s",
                (pack_id,),
            ),
            (
                "UPDATE story_packs SET manifest_key = 'other' WHERE id = %s",
                (pack_id,),
            ),
            ("DELETE FROM story_packs WHERE id = %s", (pack_id,)),
        ]
        for statement, params in forbidden_statements:
            with self.assertRaises(psycopg.Error):
                self.conn.execute(statement, params)

        self.assertEqual(
            self.conn.execute(
                """
                SELECT review_reference
                  FROM story_pack_publications
                 WHERE pack_id = %s
                """,
                (pack_id,),
            ).fetchone()[0],
            "r",
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT revision FROM story_packs WHERE id = %s",
                (pack_id,),
            ).fetchone()[0],
            1,
        )

    def test_legacy_story_pack_without_publication_conflicts(self):
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        self.conn.execute(
            """
            INSERT INTO story_packs (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, %s, %s)
            """,
            ("legacy-pack", "book-tiny", "edition-tiny", 1, "legacy-key"),
        )

        with self.assertRaises(publications.PublicationConflict):
            publications.publish_story_pack(
                self.conn,
                manifest_path,
                asset_root,
                store_root,
                "public",
                None,
                "r",
            )
        self.assertEqual(
            _row_count(self.conn, "story_pack_publications"), 0
        )
        row = self.conn.execute(
            """
            SELECT id, manifest_key
              FROM story_packs
             WHERE book_id = 'book-tiny'
               AND edition_id = 'edition-tiny'
               AND revision = 1
            """
        ).fetchone()
        self.assertEqual(row, ("legacy-pack", "legacy-key"))

    def test_concurrent_publish_same_revision_returns_one_id(self):
        url, schema = self.database
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        workers = 4

        def run(_index):
            connection = _connect(url, schema)
            try:
                return publications.publish_story_pack(
                    connection,
                    manifest_path,
                    asset_root,
                    store_root,
                    "public",
                    None,
                    "r",
                )
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=workers) as executor:
            ids = list(executor.map(run, range(workers)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(ids), workers)

        connection = _connect(url, schema)
        try:
            self.assertEqual(_row_count(connection, "story_packs"), 1)
            self.assertEqual(
                _row_count(connection, "story_pack_publications"), 1
            )
        finally:
            connection.close()

    def test_database_rollback_leaves_no_published_rows(self):
        url, schema = self.database
        manifest_path, asset_root, _manifest = _make_manifest(
            self.temp_path
        )
        store_root = self.temp_path / "store"
        connection = _connect(url, schema)
        try:
            with self.assertRaises(RuntimeError):
                with connection.transaction():
                    publications.publish_story_pack(
                        connection,
                        manifest_path,
                        asset_root,
                        store_root,
                        "public",
                        None,
                        "r",
                    )
                    raise RuntimeError("force rollback")
            self.assertEqual(_row_count(connection, "story_packs"), 0)
            self.assertEqual(
                _row_count(connection, "story_pack_publications"), 0
            )
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
