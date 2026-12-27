import unittest

from device.reader.location.reference_index import BookVersion, PageReference, ReferenceIndex, page_fingerprint


class ReferenceTests(unittest.TestCase):
    def test_hash_and_spread_round_trip(self):
        descending = [list(range(9, 0, -1)) for _ in range(8)]
        ascending = [list(range(9)) for _ in range(8)]
        self.assertEqual(page_fingerprint(descending), 2**64 - 1)
        self.assertEqual(page_fingerprint(ascending), 0)
        version = BookVersion("book", "edition", 2)
        refs = [PageReference(1, 2, page_fingerprint(descending), ("a", "b")),
                PageReference(3, 3, page_fingerprint(ascending), ("c",))]
        index = ReferenceIndex.from_json(ReferenceIndex(version, refs).to_json(), expected_version=version)
        self.assertEqual(index.for_version(version), tuple(refs))
        with self.assertRaises(ValueError):
            ReferenceIndex.from_json(index.to_json(), expected_version=BookVersion("book", "other", 2))
        with self.assertRaises(ValueError):
            index.for_version(BookVersion("book", "edition", 3))

    def test_invalid_reference_and_image(self):
        for rows in ([], [[0] * 9] * 7, [[256] * 9] * 8):
            with self.assertRaises(ValueError):
                page_fingerprint(rows)
        with self.assertRaises(ValueError):
            PageReference(1, 3, 0, ("a",))
        ref = PageReference(1, 1, 0, ("a",))
        with self.assertRaises(ValueError):
            ReferenceIndex(BookVersion("b", "e", 1), [ref, ref])
