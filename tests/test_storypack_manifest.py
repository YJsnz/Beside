"""Tests for the formal StoryPack manifest v1 validator.

Run from the repository root with either of:

    python -m unittest discover -s tests -v
    python tests/test_storypack_manifest.py

Only the Python standard library is used by the validator and these tests.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from content.storypack.validator.manifest import (
    MANIFEST_VERSION,
    ManifestValidationError,
    main,
    validate_manifest,
    validate_manifest_file,
)

AUDIO_BYTES = b"ID3 storypack fake audio payload"
COVER_BYTES = b"\x89PNG\r\n\x1a\nstorypack fake cover"


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def valid_manifest():
    """Return a fresh, structurally valid manifestVersion 1 fixture.

    It deliberately covers the allowed edge cases: touching intervals inside a
    chapter, an audio timeline restart for a new chapter, and an unreferenced
    asset (the cover image).
    """
    return {
        "manifestVersion": MANIFEST_VERSION,
        "bookId": "book-the-tide",
        "editionId": "edition-en-2026",
        "packRevision": 1,
        "language": "en",
        "narrationId": "narration-en-001",
        "title": "The Tide",
        "rights": {
            "scope": "Worldwide, text and audio, library use",
            "expiresAt": "2030-12-31T23:59:59Z",
            "reviewReference": "rights-review-2026-014",
        },
        "sources": [
            {
                "id": "source-manuscript",
                "provenance": "Publisher manuscript, 2026 edition",
            },
            {
                "id": "source-audio",
                "provenance": "Publisher narration timing sheet, 2026 edition",
            },
        ],
        "assets": [
            {
                "path": "audio/chapter-01.mp3",
                "size": len(AUDIO_BYTES),
                "sha256": sha256_hex(AUDIO_BYTES),
                "durationMs": 7000,
            },
            {
                "path": "images/cover.png",
                "size": len(COVER_BYTES),
                "sha256": sha256_hex(COVER_BYTES),
            },
        ],
        "segments": [
            {
                "segmentId": "seg-001",
                "page": 1,
                "chapterId": "chapter-01",
                "text": "The tide came in.",
                "audio": {
                    "asset": "audio/chapter-01.mp3",
                    "startMs": 0,
                    "endMs": 4000,
                },
                "sourceId": "source-manuscript",
            },
            {
                "segmentId": "seg-002",
                "page": 2,
                "chapterId": "chapter-01",
                "text": "It filled every pool.",
                "audio": {
                    "asset": "audio/chapter-01.mp3",
                    "startMs": 4000,
                    "endMs": 7000,
                },
                "sourceId": "source-manuscript",
            },
            {
                "segmentId": "seg-003",
                "page": 3,
                "chapterId": "chapter-02",
                "text": "By evening the shore was still.",
                "audio": {
                    "asset": "audio/chapter-01.mp3",
                    "startMs": 0,
                    "endMs": 3000,
                },
                "sourceId": "source-audio",
            },
        ],
    }


def repoint_audio_asset(manifest, new_path):
    """Change the first asset's path and every segment reference to it."""
    old_path = manifest["assets"][0]["path"]
    manifest["assets"][0]["path"] = new_path
    for segment in manifest["segments"]:
        if segment["audio"]["asset"] == old_path:
            segment["audio"]["asset"] = new_path


class ManifestAssertions:
    def assertInvalid(self, manifest, *fragments, root=None, verify_files=None):
        with self.assertRaises(ManifestValidationError) as caught:
            validate_manifest(manifest, root=root, verify_files=verify_files)
        errors = caught.exception.errors
        self.assertTrue(errors, "an invalid manifest must report at least one error")
        joined = "\n".join(errors)
        for fragment in fragments:
            self.assertIn(fragment, joined)
        return errors


class ValidManifestTests(ManifestAssertions, unittest.TestCase):
    def test_valid_fixture_passes_and_is_not_mutated(self):
        manifest = valid_manifest()
        original = copy.deepcopy(manifest)
        result = validate_manifest(manifest)
        self.assertIs(result, manifest)
        self.assertEqual(manifest, original)

    def test_manifest_version_constant_is_one(self):
        self.assertEqual(MANIFEST_VERSION, 1)
        self.assertEqual(valid_manifest()["manifestVersion"], 1)

    def test_unicode_text_and_rights_are_preserved(self):
        manifest = valid_manifest()
        manifest["title"] = "La marée — 潮"
        manifest["segments"][0]["text"] = "La mer monte. 🌊"
        manifest["rights"]["scope"] = "Monde entier — 世界"
        manifest["rights"]["expiresAt"] = "2030-12-31T23:59:59.123456+05:30"
        result = validate_manifest(manifest)
        self.assertIs(result, manifest)
        self.assertEqual(manifest["segments"][0]["text"], "La mer monte. 🌊")

    def test_touching_gapped_repeated_pages_and_page_jumps_are_allowed(self):
        # Touching intervals are already in the fixture. Add a gap and a
        # repeated page, then a forward jump, all within the same chapter.
        manifest = valid_manifest()
        manifest["segments"][1]["page"] = 1
        manifest["segments"][1]["audio"]["startMs"] = 4500
        manifest["segments"][1]["audio"]["endMs"] = 7000
        validate_manifest(manifest)

        manifest["segments"][1]["page"] = 10
        manifest["segments"][2]["page"] = 25
        validate_manifest(manifest)

    def test_new_chapter_may_restart_the_audio_timeline(self):
        manifest = valid_manifest()
        # Chapter 2 starts at 0 ms on the same asset used by chapter 1 even
        # though chapter 1 reaches 7000 ms.
        self.assertEqual(manifest["segments"][2]["chapterId"], "chapter-02")
        self.assertEqual(manifest["segments"][2]["audio"]["startMs"], 0)
        validate_manifest(manifest)

    def test_intervals_on_different_assets_are_not_compared(self):
        manifest = valid_manifest()
        alt_bytes = b"alternate audio payload"
        manifest["assets"].append(
            {
                "path": "audio/alternate.mp3",
                "size": len(alt_bytes),
                "sha256": sha256_hex(alt_bytes),
                "durationMs": 7000,
            }
        )
        manifest["segments"][1]["audio"] = {
            "asset": "audio/alternate.mp3",
            "startMs": 0,
            "endMs": 2000,
        }
        validate_manifest(manifest)


class StructureAndTypeTests(ManifestAssertions, unittest.TestCase):
    def test_top_level_must_be_a_json_object(self):
        for value in ([], "manifest", 1, None, True):
            with self.subTest(value=value):
                with self.assertRaises(ManifestValidationError) as caught:
                    validate_manifest(value)
                self.assertIn(
                    "manifest: expected a JSON object",
                    "\n".join(caught.exception.errors),
                )

    def test_all_top_level_fields_are_required(self):
        fields = (
            "manifestVersion",
            "bookId",
            "editionId",
            "packRevision",
            "language",
            "narrationId",
            "title",
            "rights",
            "sources",
            "assets",
            "segments",
        )
        for field in fields:
            with self.subTest(field=field):
                manifest = valid_manifest()
                del manifest[field]
                self.assertInvalid(manifest, f"{field}: required field is missing")

    def test_nested_required_fields_are_required(self):
        cases = []

        def drop(path_parts):
            manifest = valid_manifest()
            target = manifest
            for part in path_parts[:-1]:
                target = target[part]
            del target[path_parts[-1]]
            return manifest

        cases.append(
            (drop(["rights", "scope"]), "rights.scope: required field is missing")
        )
        cases.append(
            (
                drop(["rights", "expiresAt"]),
                "rights.expiresAt: required field is missing",
            )
        )
        cases.append(
            (
                drop(["rights", "reviewReference"]),
                "rights.reviewReference: required field is missing",
            )
        )
        cases.append(
            (
                drop(["sources", 0, "provenance"]),
                "sources[0].provenance: required field is missing",
            )
        )
        cases.append(
            (
                drop(["assets", 1, "sha256"]),
                "assets[1].sha256: required field is missing",
            )
        )
        cases.append(
            (
                drop(["segments", 0, "text"]),
                "segments[0].text: required field is missing",
            )
        )
        cases.append(
            (
                drop(["segments", 0, "audio", "asset"]),
                "segments[0].audio.asset: required field is missing",
            )
        )
        cases.append(
            (
                drop(["segments", 0, "audio", "startMs"]),
                "segments[0].audio.startMs: required field is missing",
            )
        )
        cases.append(
            (
                drop(["segments", 0, "audio", "endMs"]),
                "segments[0].audio.endMs: required field is missing",
            )
        )
        for manifest, expected in cases:
            with self.subTest(expected=expected):
                self.assertInvalid(manifest, expected)

    def test_manifest_version_must_be_exact_integer_one(self):
        for value in (0, 2, "1", 1.0, True, False, None, [1]):
            with self.subTest(value=value):
                manifest = valid_manifest()
                manifest["manifestVersion"] = value
                self.assertInvalid(manifest, "manifestVersion: expected integer 1")

    def test_pack_revision_must_be_a_positive_integer(self):
        for value in (0, -1, "1", 1.5, 1.0, True, False, None):
            with self.subTest(value=value):
                manifest = valid_manifest()
                manifest["packRevision"] = value
                self.assertInvalid(manifest, "packRevision: expected a positive integer")
        manifest = valid_manifest()
        manifest["packRevision"] = 2
        validate_manifest(manifest)

    def test_nonblank_string_fields(self):
        cases = []

        def mutate(path_parts, value):
            manifest = valid_manifest()
            target = manifest
            for part in path_parts[:-1]:
                target = target[part]
            target[path_parts[-1]] = value
            return manifest

        for field in ("bookId", "editionId", "language", "narrationId", "title"):
            cases.append((mutate([field], " \t\n"), field))
        cases.extend(
            [
                (mutate([field], 7), field)
                for field in ("bookId", "editionId", "language", "narrationId", "title")
            ]
        )
        cases.extend(
            [
                (mutate(["rights", "scope"], ""), "rights.scope"),
                (mutate(["rights", "reviewReference"], "  "), "rights.reviewReference"),
                (mutate(["sources", 0, "id"], ""), "sources[0].id"),
                (mutate(["sources", 0, "provenance"], None), "sources[0].provenance"),
                (mutate(["assets", 1, "path"], ""), "assets[1].path"),
                (mutate(["assets", 0, "path"], 3), "assets[0].path"),
                (mutate(["segments", 0, "segmentId"], " "), "segments[0].segmentId"),
                (mutate(["segments", 0, "chapterId"], None), "segments[0].chapterId"),
                (mutate(["segments", 0, "text"], ""), "segments[0].text"),
                (mutate(["segments", 0, "sourceId"], []), "segments[0].sourceId"),
                (mutate(["segments", 0, "audio", "asset"], ""), "segments[0].audio.asset"),
            ]
        )
        for manifest, path in cases:
            with self.subTest(path=path):
                self.assertInvalid(
                    manifest, f"{path}: expected a non-blank string"
                )

    def test_unknown_fields_are_rejected_at_every_level(self):
        cases = []

        def add(path_parts, key, value):
            manifest = valid_manifest()
            target = manifest
            for part in path_parts:
                target = target[part]
            target[key] = value
            return manifest

        cases.append((add([], "demo", {"slides": []}), "demo: unknown field"))
        cases.append((add(["rights"], "expiry", "2030-01-01"), "rights.expiry: unknown field"))
        cases.append(
            (add(["sources", 0], "url", "https://example.invalid"), "sources[0].url: unknown field")
        )
        cases.append(
            (add(["assets", 1], "mimeType", "image/png"), "assets[1].mimeType: unknown field")
        )
        cases.append(
            (add(["segments", 0], "image", "images/cover.png"), "segments[0].image: unknown field")
        )
        cases.append(
            (
                add(["segments", 0, "audio"], "path", "audio/chapter-01.mp3"),
                "segments[0].audio.path: unknown field",
            )
        )
        for manifest, expected in cases:
            with self.subTest(expected=expected):
                self.assertInvalid(manifest, expected)

    def test_rights_must_be_object_and_expiry_must_be_rfc3339(self):
        manifest = valid_manifest()
        manifest["rights"] = "worldwide"
        self.assertInvalid(manifest, "rights: expected an object")

        for value in (
            "",
            "2030-12-31",
            "2030-12-31T23:59:59",
            "2030-13-01T00:00:00Z",
            "2030-02-30T00:00:00Z",
            "2030-01-01T24:00:00Z",
            "2030-01-01T00:00:60Z",
            "2030-01-01t00:00:00z",
            "2030-01-01T00:00:00+24:00",
            "2030-01-01T00:00:00+05:60",
            "2030-01-01T00:00:00.Z",
            "2030-01-01T00:00:00.1234567890Z",
            123,
            None,
            ["2030-12-31T23:59:59Z"],
        ):
            with self.subTest(value=value):
                manifest = valid_manifest()
                manifest["rights"]["expiresAt"] = value
                self.assertInvalid(
                    manifest,
                    "rights.expiresAt: expected an RFC 3339 timestamp with a timezone",
                )

        for value in (
            "2030-12-31T23:59:59Z",
            "2030-12-31T23:59:59.1Z",
            "2030-12-31T23:59:59.123456789Z",
            "2030-12-31T23:59:59+05:30",
            "2030-12-31T23:59:59-00:00",
        ):
            with self.subTest(valid_value=value):
                manifest = valid_manifest()
                manifest["rights"]["expiresAt"] = value
                validate_manifest(manifest)

    def test_sources_assets_segments_must_be_nonempty_lists(self):
        for field, fragment in (
            ("sources", "sources: must contain at least one source"),
            ("assets", "assets: must contain at least one asset"),
            ("segments", "segments: must contain at least one segment"),
        ):
            with self.subTest(field=field, bad="empty"):
                manifest = valid_manifest()
                manifest[field] = []
                self.assertInvalid(manifest, fragment)
            for bad_value in ("not-a-list", {"items": []}, None, 1):
                with self.subTest(field=field, bad=type(bad_value).__name__):
                    manifest = valid_manifest()
                    manifest[field] = bad_value
                    self.assertInvalid(manifest, f"{field}: expected a list")

    def test_list_items_must_be_objects(self):
        cases = []

        def set_item(path_parts, value):
            manifest = valid_manifest()
            target = manifest
            for part in path_parts[:-1]:
                target = target[part]
            target[path_parts[-1]] = value
            return manifest

        cases.append((set_item(["sources", 0], []), "sources[0]: expected an object"))
        cases.append((set_item(["assets", 0], "cover"), "assets[0]: expected an object"))
        cases.append((set_item(["segments", 1], None), "segments[1]: expected an object"))
        cases.append((set_item(["segments", 0, "audio"], []), "segments[0].audio: expected an object"))
        for manifest, expected in cases:
            with self.subTest(expected=expected):
                self.assertInvalid(manifest, expected)

    def test_booleans_and_non_integer_numbers_are_rejected_as_integers(self):
        manifest = valid_manifest()
        manifest["segments"][0]["page"] = True
        self.assertInvalid(manifest, "segments[0].page: expected a positive integer")

        manifest = valid_manifest()
        manifest["segments"][0]["audio"]["startMs"] = False
        self.assertInvalid(
            manifest,
            "segments[0].audio.startMs: expected a non-negative integer (milliseconds)",
        )

        manifest = valid_manifest()
        manifest["assets"][0]["durationMs"] = True
        self.assertInvalid(
            manifest,
            "assets[0].durationMs: expected a positive integer (milliseconds)",
        )


class MetadataAndReferenceTests(ManifestAssertions, unittest.TestCase):
    def test_page_must_be_a_positive_integer(self):
        for value in (0, -1, "1", 1.5, 1.0, True, None):
            with self.subTest(value=value):
                manifest = valid_manifest()
                manifest["segments"][0]["page"] = value
                self.assertInvalid(manifest, "segments[0].page: expected a positive integer")

    def test_asset_checksum_metadata(self):
        for value in (-1, 1.0, "10", True, None):
            with self.subTest(size=value):
                manifest = valid_manifest()
                manifest["assets"][1]["size"] = value
                self.assertInvalid(
                    manifest,
                    "assets[1].size: expected a non-negative integer number of bytes",
                )

        valid_sha = sha256_hex(COVER_BYTES)
        for value in (
            valid_sha.upper(),
            valid_sha[:-1],
            valid_sha + "0",
            "sha256:" + valid_sha,
            "g" * 64,
            "",
            123,
            None,
        ):
            with self.subTest(sha256=value):
                manifest = valid_manifest()
                manifest["assets"][1]["sha256"] = value
                self.assertInvalid(
                    manifest,
                    "assets[1].sha256: expected 64 lowercase hexadecimal characters (SHA-256)",
                )

        # Zero is a valid declared byte count structurally; only file checks
        # compare it with an actual file.
        manifest = valid_manifest()
        manifest["assets"][1]["size"] = 0
        validate_manifest(manifest)

    def test_asset_duration_metadata_must_be_positive_integer_when_present(self):
        for value in (0, -1, 1.0, "7000", True, None):
            with self.subTest(value=value):
                manifest = valid_manifest()
                manifest["assets"][0]["durationMs"] = value
                self.assertInvalid(
                    manifest,
                    "assets[0].durationMs: expected a positive integer (milliseconds)",
                )

    def test_referenced_audio_asset_must_declare_duration(self):
        manifest = valid_manifest()
        del manifest["assets"][0]["durationMs"]
        errors = self.assertInvalid(
            manifest,
            "segments[0].audio.asset: referenced audio asset "
            "'audio/chapter-01.mp3' must declare durationMs",
        )
        # All three segments reference the asset, and all are reported.
        self.assertEqual(
            sum("must declare durationMs" in error for error in errors), 3
        )

    def test_audio_timing_field_types_and_bounds(self):
        for field in ("startMs", "endMs"):
            for value in (-1, 1.0, "1", True, None):
                with self.subTest(field=field, value=value):
                    manifest = valid_manifest()
                    manifest["segments"][0]["audio"][field] = value
                    self.assertInvalid(
                        manifest,
                        f"segments[0].audio.{field}: expected a non-negative integer (milliseconds)",
                    )

    def test_audio_interval_must_be_nonempty(self):
        manifest = valid_manifest()
        manifest["segments"][0]["audio"]["endMs"] = 0
        self.assertInvalid(
            manifest,
            "segments[0].audio.endMs: must be greater than startMs (audio interval must be non-empty)",
        )

        manifest = valid_manifest()
        manifest["segments"][1]["audio"]["startMs"] = 5000
        manifest["segments"][1]["audio"]["endMs"] = 4500
        self.assertInvalid(
            manifest,
            "segments[1].audio.endMs: must be greater than startMs (audio interval must be non-empty)",
        )

    def test_audio_interval_cannot_exceed_declared_duration(self):
        manifest = valid_manifest()
        manifest["segments"][1]["audio"]["endMs"] = 7001
        self.assertInvalid(
            manifest,
            "segments[1].audio.endMs: 7001 ms exceeds declared durationMs 7000 of audio asset 'audio/chapter-01.mp3'",
        )

        manifest = valid_manifest()
        manifest["segments"][0]["audio"]["startMs"] = 7000
        manifest["segments"][0]["audio"]["endMs"] = 7001
        self.assertInvalid(manifest, "exceeds declared durationMs 7000")

    def test_dangling_source_and_asset_references(self):
        manifest = valid_manifest()
        manifest["segments"][0]["sourceId"] = "missing-source"
        self.assertInvalid(
            manifest,
            "segments[0].sourceId: references unknown source 'missing-source'",
        )

        manifest = valid_manifest()
        manifest["segments"][1]["audio"]["asset"] = "audio/missing.mp3"
        self.assertInvalid(
            manifest,
            "segments[1].audio.asset: references unknown asset 'audio/missing.mp3'",
        )

        manifest = valid_manifest()
        manifest["assets"].pop(0)
        errors = self.assertInvalid(
            manifest,
            "segments[0].audio.asset: references unknown asset 'audio/chapter-01.mp3'",
        )
        self.assertEqual(
            sum("references unknown asset" in error for error in errors), 3
        )

    def test_duplicate_source_asset_and_segment_ids(self):
        manifest = valid_manifest()
        manifest["sources"].append(copy.deepcopy(manifest["sources"][0]))
        errors = self.assertInvalid(
            manifest, "sources[2].id: duplicate source id 'source-manuscript'"
        )
        self.assertEqual(len(errors), 1)

        manifest = valid_manifest()
        manifest["assets"].append(copy.deepcopy(manifest["assets"][0]))
        errors = self.assertInvalid(
            manifest,
            "assets[2].path: duplicate asset path 'audio/chapter-01.mp3'",
        )
        self.assertEqual(len(errors), 1)

        manifest = valid_manifest()
        manifest["segments"][1]["segmentId"] = "seg-001"
        errors = self.assertInvalid(
            manifest, "segments[1].segmentId: duplicate segment id 'seg-001'"
        )
        self.assertEqual(len(errors), 1)

    def test_pages_must_be_non_decreasing(self):
        manifest = valid_manifest()
        manifest["segments"][0]["page"] = 3
        errors = self.assertInvalid(
            manifest,
            "segments[1].page: page 2 is out of order; pages must be non-decreasing",
            "previous segment page was 3",
        )
        self.assertEqual(len(errors), 1)

    def test_chapter_segments_must_be_contiguous(self):
        manifest = valid_manifest()
        # Chapters become chapter-01, chapter-02, chapter-01. Moving seg-003's
        # audio to 4000-5000 keeps the timeline valid for chapter-01 so that
        # only the chapter-order rule is broken.
        manifest["segments"][1]["chapterId"] = "chapter-02"
        manifest["segments"][2]["chapterId"] = "chapter-01"
        manifest["segments"][2]["audio"]["startMs"] = 4000
        manifest["segments"][2]["audio"]["endMs"] = 5000
        errors = self.assertInvalid(
            manifest,
            "segments[2].chapterId: chapter 'chapter-01' is out of order; segments for a chapter must be contiguous",
        )
        self.assertEqual(len(errors), 1)


class PathSafetyTests(ManifestAssertions, unittest.TestCase):
    UNSAFE_PATHS = (
        "../outside.mp3",
        "audio/../../outside.mp3",
        "audio/../chapter.mp3",
        "./audio.mp3",
        "audio/./chapter.mp3",
        "/absolute.mp3",
        "//server/share.mp3",
        "C:/absolute.mp3",
        "C:relative.mp3",
        "audio\\chapter.mp3",
        "..\\outside.mp3",
        "audio//chapter.mp3",
        "audio/chapter.mp3/",
        ".",
        "..",
        "audio/CON.mp3",
        "audio/con",
        "audio/NUL.txt",
        "audio/COM1",
        "audio/lpt9.mp3",
        "audio/trailing.",
        "audio/trailing ",
        "audio/a:b.mp3",
        "audio/a*b.mp3",
        "audio/a?b.mp3",
        "audio/a<b.mp3",
        "audio/a>b.mp3",
        "audio/a|b.mp3",
        'audio/a"b.mp3',
        "audio/\x00hidden.mp3",
        "audio/new\nline.mp3",
        "audio/control\x7f.mp3",
    )

    def test_unsafe_asset_paths_are_rejected(self):
        for bad_path in self.UNSAFE_PATHS:
            with self.subTest(path=bad_path):
                manifest = valid_manifest()
                manifest["assets"][0]["path"] = bad_path
                self.assertInvalid(manifest, "assets[0].path: unsafe relative path")

    def test_unsafe_audio_asset_reference_paths_are_rejected(self):
        for bad_path in self.UNSAFE_PATHS:
            with self.subTest(path=bad_path):
                manifest = valid_manifest()
                manifest["segments"][0]["audio"]["asset"] = bad_path
                self.assertInvalid(
                    manifest, "segments[0].audio.asset: unsafe relative path"
                )

    def test_safe_but_unusual_relative_paths_are_accepted(self):
        for good_path in (
            "audio/chapter-01.mp3",
            "a/b/c.bin",
            "audio/chapitre-é-一.mp3",
            "audio/chapter 01 (final).mp3",
            "audio/.hidden.mp3",
            "audio/console.mp3",
            "audio/COM10.mp3",
        ):
            with self.subTest(path=good_path):
                manifest = valid_manifest()
                repoint_audio_asset(manifest, good_path)
                validate_manifest(manifest)

    def test_asset_path_and_audio_reference_must_match_as_safe_paths(self):
        # A path that is safe but not declared in assets is a dangling
        # reference, not a path-safety error.
        manifest = valid_manifest()
        manifest["segments"][0]["audio"]["asset"] = "audio/other.mp3"
        self.assertInvalid(
            manifest,
            "segments[0].audio.asset: references unknown asset 'audio/other.mp3'",
        )


def make_temp_directory(testcase):
    """Create a writable temporary directory and register cleanup.

    A plain default-mode mkdir is used instead of tempfile.TemporaryDirectory:
    on Windows, mkdtemp creates a 0o700 directory whose restrictive ACL can be
    unusable for child directories in constrained/sandboxed environments.
    """
    last_error = None
    for base in (Path(tempfile.gettempdir()), ROOT):
        candidate = base / f"storypack-manifest-test-{uuid.uuid4().hex}"
        try:
            candidate.mkdir()
        except OSError as exc:
            last_error = exc
            continue
        testcase.addCleanup(shutil.rmtree, candidate, ignore_errors=True)
        return candidate
    raise RuntimeError(f"cannot create a temporary test directory: {last_error}")


class PackOnDiskTestCase(ManifestAssertions, unittest.TestCase):
    def setUp(self):
        self.base = make_temp_directory(self)
        self.pack = self.base / "pack"
        self.pack.mkdir()
        self.manifest = valid_manifest()
        self.write_asset("audio/chapter-01.mp3", AUDIO_BYTES)
        self.write_asset("images/cover.png", COVER_BYTES)

    def write_asset(self, relative_path, data, root=None):
        target = (self.pack if root is None else Path(root)).joinpath(
            *relative_path.split("/")
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def write_manifest_file(self, manifest=None, name="manifest.json"):
        path = self.base / name
        path.write_text(
            json.dumps(self.manifest if manifest is None else manifest, ensure_ascii=False),
            encoding="utf-8",
        )
        return path


class FileVerificationTests(PackOnDiskTestCase):
    def test_root_verifies_matching_files(self):
        self.assertIs(
            validate_manifest(self.manifest, root=self.pack), self.manifest
        )
        self.assertIs(
            validate_manifest(self.manifest, root=self.pack, verify_files=True),
            self.manifest,
        )
        # root is also accepted as the second positional argument.
        self.assertIs(validate_manifest(self.manifest, self.pack), self.manifest)

    def test_root_alone_enables_file_checks(self):
        (self.pack / "images" / "cover.png").unlink()
        self.assertInvalid(
            self.manifest,
            "assets[1].path: file not found under pack root: 'images/cover.png'",
            root=self.pack,
        )
        with self.assertRaises(ManifestValidationError) as caught:
            validate_manifest(self.manifest, self.pack)
        self.assertIn(
            "file not found under pack root",
            "\n".join(caught.exception.errors),
        )

    def test_verify_files_true_requires_root(self):
        self.assertInvalid(
            self.manifest,
            "root: required when verify_files is enabled",
            verify_files=True,
        )

    def test_verify_files_false_never_reads_asset_files(self):
        (self.pack / "images" / "cover.png").unlink()
        (self.pack / "audio" / "chapter-01.mp3").unlink()
        self.assertIs(
            validate_manifest(self.manifest, root=self.pack, verify_files=False),
            self.manifest,
        )

    def test_missing_asset_file_is_reported(self):
        (self.pack / "audio" / "chapter-01.mp3").unlink()
        errors = self.assertInvalid(
            self.manifest,
            "assets[0].path: file not found under pack root: 'audio/chapter-01.mp3'",
            root=self.pack,
        )
        self.assertEqual(len(errors), 1)

    def test_wrong_declared_size_with_correct_hash_is_size_error_only(self):
        self.manifest["assets"][1]["size"] += 1
        errors = self.assertInvalid(
            self.manifest,
            "assets[1].path: actual size",
            f"does not match declared size {self.manifest['assets'][1]['size']}",
            root=self.pack,
        )
        self.assertFalse(any(".sha256:" in error for error in errors))

    def test_modified_file_with_same_size_is_hash_error_only(self):
        target = self.pack / "images" / "cover.png"
        original = target.read_bytes()
        tampered = bytes([original[0] ^ 0xFF]) + original[1:]
        self.assertEqual(len(tampered), len(original))
        target.write_bytes(tampered)
        errors = self.assertInvalid(
            self.manifest,
            "assets[1].sha256: actual SHA-256",
            "does not match declared sha256",
            root=self.pack,
        )
        self.assertFalse(any("actual size" in error for error in errors))

    def test_modified_file_with_different_size_reports_size_and_hash(self):
        target = self.pack / "audio" / "chapter-01.mp3"
        target.write_bytes(AUDIO_BYTES + b"corrupt")
        self.assertInvalid(
            self.manifest,
            "assets[0].path: actual size",
            "assets[0].sha256: actual SHA-256",
            root=self.pack,
        )

    def test_directory_in_place_of_asset_is_not_a_regular_file(self):
        target = self.pack / "images" / "cover.png"
        target.unlink()
        target.mkdir()
        self.assertInvalid(
            self.manifest,
            "assets[1].path: asset target is not a regular file",
            root=self.pack,
        )

    def test_missing_or_non_directory_root_is_reported(self):
        missing_root = self.base / "does-not-exist"
        errors = self.assertInvalid(self.manifest, "root:", root=missing_root)
        self.assertTrue(any("cannot resolve pack root" in error for error in errors))

        file_root = self.pack / "audio" / "chapter-01.mp3"
        self.assertInvalid(
            self.manifest,
            "is not a directory",
            root=file_root,
        )

    def test_traversal_path_never_reads_a_file_outside_root(self):
        outside_bytes = b"outside payload that must not be read"
        outside = self.base / "outside.bin"
        outside.write_bytes(outside_bytes)
        manifest = valid_manifest()
        relative_path = "../outside.bin"
        manifest["assets"][0]["path"] = relative_path
        manifest["assets"][0]["size"] = len(outside_bytes)
        manifest["assets"][0]["sha256"] = sha256_hex(outside_bytes)
        for segment in manifest["segments"]:
            segment["audio"]["asset"] = relative_path

        errors = self.assertInvalid(
            manifest, "unsafe relative path", root=self.pack
        )
        self.assertTrue(
            any(error.startswith("assets[0].path: unsafe relative path") for error in errors)
        )
        self.assertTrue(
            any(
                error.startswith("segments[0].audio.asset: unsafe relative path")
                for error in errors
            )
        )
        # No file comparison was attempted for the unsafe path.
        self.assertFalse(any("does not match" in error for error in errors))
        self.assertFalse(any("file not found" in error for error in errors))

    def test_symlink_escaping_root_is_rejected_without_reading(self):
        outside_bytes = b"outside symlink payload"
        outside = self.base / "outside.bin"
        outside.write_bytes(outside_bytes)
        link = self.pack / "audio" / "link.mp3"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest(f"cannot create symlinks on this platform: {exc}")

        manifest = valid_manifest()
        repoint_audio_asset(manifest, "audio/link.mp3")
        manifest["assets"][0]["size"] = len(outside_bytes)
        manifest["assets"][0]["sha256"] = sha256_hex(outside_bytes)
        errors = self.assertInvalid(
            manifest,
            "assets[0].path: resolved asset path escapes pack root: 'audio/link.mp3'",
            root=self.pack,
        )
        # The escaping target was rejected before hashing or size comparison.
        self.assertFalse(any("does not match" in error for error in errors))

    def test_symlink_remaining_inside_root_is_allowed(self):
        original = self.pack / "audio" / "chapter-01.mp3"
        link = self.pack / "audio" / "alias.mp3"
        try:
            os.symlink(original, link)
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest(f"cannot create symlinks on this platform: {exc}")

        manifest = valid_manifest()
        repoint_audio_asset(manifest, "audio/alias.mp3")
        self.assertIs(
            validate_manifest(manifest, root=self.pack), manifest
        )

    def test_unicode_asset_path_is_joined_and_verified(self):
        manifest = valid_manifest()
        unicode_path = "audio/chapitre-é-一.mp3"
        repoint_audio_asset(manifest, unicode_path)
        manifest["title"] = "La marée — 潮"
        manifest["segments"][0]["text"] = "La mer monte. 🌊"
        self.write_asset(unicode_path, AUDIO_BYTES)
        self.assertIs(validate_manifest(manifest, root=self.pack), manifest)

    def test_file_check_does_not_modify_manifest_or_assets(self):
        original_manifest = copy.deepcopy(self.manifest)
        original_audio = (self.pack / "audio" / "chapter-01.mp3").read_bytes()
        original_cover = (self.pack / "images" / "cover.png").read_bytes()
        validate_manifest(self.manifest, root=self.pack)
        self.assertEqual(self.manifest, original_manifest)
        self.assertEqual(
            (self.pack / "audio" / "chapter-01.mp3").read_bytes(), original_audio
        )
        self.assertEqual(
            (self.pack / "images" / "cover.png").read_bytes(), original_cover
        )


class ManifestFileTests(PackOnDiskTestCase):
    def assertFileInvalid(self, text, *fragments):
        path = self.base / "candidate.json"
        path.write_text(text, encoding="utf-8")
        with self.assertRaises(ManifestValidationError) as caught:
            validate_manifest_file(path)
        joined = "\n".join(caught.exception.errors)
        for fragment in fragments:
            self.assertIn(fragment, joined)
        return caught.exception.errors

    def test_manifest_file_round_trip_with_and_without_root(self):
        path = self.write_manifest_file()
        parsed = validate_manifest_file(path)
        self.assertEqual(parsed, self.manifest)

        parsed_with_files = validate_manifest_file(path, root=self.pack)
        self.assertEqual(parsed_with_files, self.manifest)

    def test_manifest_file_accepts_utf8_bom_and_unicode(self):
        manifest = valid_manifest()
        manifest["title"] = "La marée — 潮"
        manifest_path = self.base / "bom-manifest.json"
        payload = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        manifest_path.write_bytes(b"\xef\xbb\xbf" + payload)
        parsed = validate_manifest_file(manifest_path)
        self.assertEqual(parsed["title"], "La marée — 潮")

    def test_manifest_file_reports_unreadable_and_malformed_input(self):
        missing = self.base / "missing.json"
        with self.assertRaises(ManifestValidationError) as caught:
            validate_manifest_file(missing)
        self.assertIn(
            "manifest file: cannot read", "\n".join(caught.exception.errors)
        )

        self.assertFileInvalid(
            "{ this is not JSON", "manifest file: invalid JSON"
        )
        self.assertFileInvalid(
            '{"manifestVersion": 1, "manifestVersion": 1}',
            "invalid JSON",
            "duplicate JSON object key 'manifestVersion'",
        )
        self.assertFileInvalid(
            '{"manifestVersion": NaN}',
            "invalid JSON",
            "non-standard JSON constant 'NaN'",
        )
        self.assertFileInvalid(
            "[1, 2, 3]", "manifest: expected a JSON object"
        )

    def test_manifest_file_verifies_files_when_root_is_given(self):
        (self.pack / "images" / "cover.png").unlink()
        path = self.write_manifest_file()
        with self.assertRaises(ManifestValidationError) as caught:
            validate_manifest_file(path, root=self.pack)
        self.assertIn(
            "file not found under pack root",
            "\n".join(caught.exception.errors),
        )

    def test_cli_returns_zero_for_valid_and_one_for_invalid(self):
        path = self.write_manifest_file()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                main([str(path), "--root", str(self.pack)]), 0
            )
        self.assertIn("valid:", stdout.getvalue())

        (self.pack / "images" / "cover.png").unlink()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            self.assertEqual(
                main([str(path), "--root", str(self.pack)]), 1
            )
        self.assertIn("error:", stderr.getvalue())
        self.assertIn("file not found under pack root", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
