"""Unit tests for FAM-09 device-side card registry."""

import unittest

from device.reader.session.card_registry import (
    VALID_KINDS,
    VALID_UID_LENGTHS,
    CardBinding,
    CardRegistry,
)


def uid_of(length: int, fill: int = 0x11) -> bytes:
    return bytes([fill]) * length


def snapshot(registry: CardRegistry, uids) -> dict:
    return {uid: registry.resolve(uid) for uid in uids}


class ResolutionTests(unittest.TestCase):
    def test_register_and_resolve_all_uid_lengths_and_kinds(self):
        registry = CardRegistry()
        for length in VALID_UID_LENGTHS:
            child_uid = uid_of(length, 0x10 + length)
            book_uid = uid_of(length, 0x20 + length)
            registry.register(child_uid, "child", f"child-{length}")
            registry.register(book_uid, "book", f"book-{length}")

            child = registry.resolve(child_uid)
            book = registry.resolve(book_uid)

            self.assertIsInstance(child, CardBinding)
            self.assertEqual(child.kind, "child")
            self.assertEqual(child.object_id, f"child-{length}")
            self.assertEqual(book.kind, "book")
            self.assertEqual(book.object_id, f"book-{length}")
        self.assertEqual(len(registry), 2 * len(VALID_UID_LENGTHS))

    def test_resolution_is_immutable(self):
        registry = CardRegistry()
        uid = b"\x01\x02\x03\x04"
        registry.register(uid, "child", "child-1")
        binding = registry.resolve(uid)

        with self.assertRaises(AttributeError):
            binding.kind = "book"
        with self.assertRaises(AttributeError):
            binding.object_id = "other"
        with self.assertRaises(TypeError):
            binding[0] = "book"

        self.assertEqual(binding.kind, "child")
        self.assertEqual(binding.object_id, "child-1")
        self.assertEqual(binding.type, "child")
        self.assertEqual(binding.card_type, "child")
        self.assertEqual(binding.id, "child-1")

    def test_resolve_unknown_valid_card_returns_none(self):
        registry = CardRegistry()
        for length in VALID_UID_LENGTHS:
            self.assertIsNone(registry.resolve(uid_of(length)))

    def test_repeated_identical_registration_is_idempotent(self):
        registry = CardRegistry()
        for length in VALID_UID_LENGTHS:
            for kind in VALID_KINDS:
                uid = uid_of(length, 0x30 + length)
                object_id = f"{kind}-{length}"
                registry.register(uid, kind, object_id)
                first = registry.resolve(uid)

                registry.register(uid, kind, object_id)
                registry.register(uid, kind, object_id)

                self.assertEqual(registry.resolve(uid), first)
                self.assertEqual(len(registry), 1)
                registry.unregister(uid)

    def test_same_object_may_be_bound_to_multiple_cards(self):
        registry = CardRegistry()
        first = b"\x01\x02\x03\x04"
        second = b"\x05\x06\x07\x08\x09\x0a\x0b"
        registry.register(first, "book", "book-1")
        registry.register(second, "book", "book-1")

        self.assertEqual(registry.resolve(first), ("book", "book-1"))
        self.assertEqual(registry.resolve(second), ("book", "book-1"))


class ConflictTests(unittest.TestCase):
    def setUp(self):
        self.registry = CardRegistry()
        self.uid = b"\xaa\xbb\xcc\xdd"
        self.other_uid = b"\x01\x02\x03\x04\x05\x06\x07"
        self.registry.register(self.uid, "child", "child-1")
        self.registry.register(self.other_uid, "book", "book-1")
        self.before = snapshot(self.registry, [self.uid, self.other_uid])

    def assert_unchanged(self):
        self.assertEqual(
            snapshot(self.registry, [self.uid, self.other_uid]),
            self.before,
        )

    def test_same_card_different_kind_conflicts(self):
        for kind, object_id in (
            ("book", "book-1"),
            ("book", "child-1"),
            ("book", "book-2"),
        ):
            with self.subTest(kind=kind, object_id=object_id):
                with self.assertRaises(ValueError):
                    self.registry.register(self.uid, kind, object_id)
                self.assert_unchanged()

    def test_book_card_cannot_be_reused_as_child(self):
        with self.assertRaises(ValueError):
            self.registry.register(self.other_uid, "child", "child-1")
        self.assert_unchanged()

    def test_same_card_different_object_of_same_kind_conflicts(self):
        with self.assertRaises(ValueError):
            self.registry.register(self.uid, "child", "child-2")
        self.assert_unchanged()

        with self.assertRaises(ValueError):
            self.registry.register(self.other_uid, "book", "book-2")
        self.assert_unchanged()

    def test_conflicting_registration_does_not_add_card(self):
        free_uid = uid_of(10)
        self.registry.register(free_uid, "child", "child-1")
        with self.assertRaises(ValueError):
            self.registry.register(free_uid, "book", "book-1")
        self.assertEqual(self.registry.resolve(free_uid), ("child", "child-1"))
        self.assertEqual(len(self.registry), 3)


class ReplaceTests(unittest.TestCase):
    def test_replace_moves_binding_and_invalidates_old_card(self):
        for length in VALID_UID_LENGTHS:
            for kind in VALID_KINDS:
                with self.subTest(length=length, kind=kind):
                    registry = CardRegistry()
                    old_uid = uid_of(length, 0x41)
                    new_uid = uid_of(length, 0x42)
                    registry.register(old_uid, kind, f"{kind}-1")

                    moved = registry.replace(old_uid, new_uid)

                    self.assertEqual(moved, (kind, f"{kind}-1"))
                    self.assertIsNone(registry.resolve(old_uid))
                    self.assertEqual(
                        registry.resolve(new_uid), (kind, f"{kind}-1")
                    )
                    self.assertEqual(len(registry), 1)

    def test_explicit_replace_card_and_change_card_methods(self):
        registry = CardRegistry()
        first = b"\x01\x02\x03\x04"
        second = b"\x01\x02\x03\x04\x05\x06\x07"
        third = b"\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a"
        registry.register(first, "child", "child-1")

        registry.replace_card(first, second)
        self.assertIsNone(registry.resolve(first))
        self.assertEqual(registry.resolve(second), ("child", "child-1"))

        registry.change_card(second, third)
        self.assertIsNone(registry.resolve(second))
        self.assertEqual(registry.resolve(third), ("child", "child-1"))

    def test_replace_old_unknown_fails_atomically(self):
        registry = CardRegistry()
        old_uid = uid_of(4)
        new_uid = uid_of(7)
        with self.assertRaises(ValueError):
            registry.replace(old_uid, new_uid)
        self.assertIsNone(registry.resolve(old_uid))
        self.assertIsNone(registry.resolve(new_uid))
        self.assertEqual(len(registry), 0)

    def test_replace_occupied_new_card_fails_atomically(self):
        for new_kind, new_object in (
            ("book", "book-1"),
            ("child", "child-2"),
            ("child", "child-1"),
        ):
            with self.subTest(new_kind=new_kind, new_object=new_object):
                registry = CardRegistry()
                old_uid = b"\x01\x02\x03\x04"
                new_uid = b"\x05\x06\x07\x08"
                registry.register(old_uid, "child", "child-1")
                registry.register(new_uid, new_kind, new_object)
                before = snapshot(registry, [old_uid, new_uid])

                with self.assertRaises(ValueError):
                    registry.replace(old_uid, new_uid)

                self.assertEqual(
                    snapshot(registry, [old_uid, new_uid]), before
                )
                self.assertEqual(
                    registry.resolve(old_uid), ("child", "child-1")
                )
                self.assertEqual(
                    registry.resolve(new_uid), (new_kind, new_object)
                )
                self.assertEqual(len(registry), 2)

    def test_replace_with_same_uid_is_rejected_atomically(self):
        registry = CardRegistry()
        uid = b"\x01\x02\x03\x04"
        registry.register(uid, "child", "child-1")

        with self.assertRaises(ValueError):
            registry.replace(uid, uid)

        self.assertEqual(registry.resolve(uid), ("child", "child-1"))
        self.assertEqual(len(registry), 1)

    def test_replace_invalid_new_uid_fails_atomically(self):
        registry = CardRegistry()
        old_uid = b"\x01\x02\x03\x04"
        other_uid = b"\x05\x06\x07\x08"
        registry.register(old_uid, "book", "book-1")
        registry.register(other_uid, "book", "book-2")
        before = snapshot(registry, [old_uid, other_uid])

        invalid_types = (None, "05060708", bytearray(4), 1234)
        for bad_new in invalid_types:
            with self.subTest(bad_new=bad_new):
                with self.assertRaises(TypeError):
                    registry.replace(old_uid, bad_new)
                self.assertEqual(
                    snapshot(registry, [old_uid, other_uid]), before
                )

        invalid_lengths = (b"", b"\x01" * 3, b"\x01" * 5, b"\x01" * 11)
        for bad_new in invalid_lengths:
            with self.subTest(length=len(bad_new)):
                with self.assertRaises(ValueError):
                    registry.replace(old_uid, bad_new)
                self.assertEqual(
                    snapshot(registry, [old_uid, other_uid]), before
                )

    def test_replace_invalid_old_uid_fails_atomically(self):
        registry = CardRegistry()
        new_uid = b"\x05\x06\x07\x08"
        registry.register(new_uid, "child", "child-1")
        before = snapshot(registry, [new_uid])

        for bad_old in (None, "01020304", bytearray(4)):
            with self.subTest(bad_old=bad_old):
                with self.assertRaises(TypeError):
                    registry.replace(bad_old, new_uid)
                self.assertEqual(snapshot(registry, [new_uid]), before)

        for bad_old in (b"", b"\x01" * 5, b"\x01" * 9):
            with self.subTest(length=len(bad_old)):
                with self.assertRaises(ValueError):
                    registry.replace(bad_old, new_uid)
                self.assertEqual(snapshot(registry, [new_uid]), before)


class UnregisterTests(unittest.TestCase):
    def test_unregister_removes_card_and_allows_later_reregistration(self):
        registry = CardRegistry()
        uid = b"\x10\x20\x30\x40"
        registry.register(uid, "child", "child-1")

        registry.unregister(uid)

        self.assertIsNone(registry.resolve(uid))
        self.assertEqual(len(registry), 0)
        registry.register(uid, "book", "book-1")
        self.assertEqual(registry.resolve(uid), ("book", "book-1"))

    def test_unregister_unknown_card_raises_and_keeps_state(self):
        registry = CardRegistry()
        known = b"\x01\x02\x03\x04"
        unknown = b"\x05\x06\x07\x08"
        registry.register(known, "book", "book-1")

        with self.assertRaises(ValueError):
            registry.unregister(unknown)

        self.assertEqual(registry.resolve(known), ("book", "book-1"))
        self.assertIsNone(registry.resolve(unknown))
        self.assertEqual(len(registry), 1)

    def test_unregister_invalid_uid_keeps_state(self):
        registry = CardRegistry()
        known = b"\x01\x02\x03\x04"
        registry.register(known, "child", "child-1")
        before = snapshot(registry, [known])

        for bad_uid in (None, "1234", bytearray(4), 1234):
            with self.subTest(bad_uid=bad_uid):
                with self.assertRaises(TypeError):
                    registry.unregister(bad_uid)
                self.assertEqual(snapshot(registry, [known]), before)

        for bad_uid in (b"", b"\x01" * 3, b"\x01" * 6, b"\x01" * 11):
            with self.subTest(length=len(bad_uid)):
                with self.assertRaises(ValueError):
                    registry.unregister(bad_uid)
                self.assertEqual(snapshot(registry, [known]), before)


class InvalidInputTests(unittest.TestCase):
    def setUp(self):
        self.registry = CardRegistry()
        self.anchor_uid = b"\xde\xad\xbe\xef"
        self.registry.register(self.anchor_uid, "child", "child-anchor")
        self.before = snapshot(self.registry, [self.anchor_uid])

    def assert_unchanged(self):
        self.assertEqual(snapshot(self.registry, [self.anchor_uid]), self.before)
        self.assertEqual(len(self.registry), 1)

    def test_register_rejects_non_bytes_uid(self):
        for bad_uid in (
            None,
            "01020304",
            bytearray(4),
            memoryview(b"0102"),
            1234,
            [1, 2, 3, 4],
            True,
        ):
            with self.subTest(bad_uid=bad_uid):
                with self.assertRaises(TypeError):
                    self.registry.register(bad_uid, "child", "child-1")
                self.assert_unchanged()

    def test_register_rejects_invalid_uid_lengths(self):
        for bad_uid in (
            b"",
            b"\x01" * 3,
            b"\x01" * 5,
            b"\x01" * 6,
            b"\x01" * 8,
            b"\x01" * 9,
            b"\x01" * 11,
        ):
            with self.subTest(length=len(bad_uid)):
                with self.assertRaises(ValueError):
                    self.registry.register(bad_uid, "child", "child-1")
                self.assert_unchanged()

    def test_register_rejects_invalid_kind(self):
        uid = b"\x01\x02\x03\x04"
        for bad_kind in (None, 1, b"child", ["child"]):
            with self.subTest(bad_kind=bad_kind):
                with self.assertRaises(TypeError):
                    self.registry.register(uid, bad_kind, "child-1")
                self.assert_unchanged()

        for bad_kind in ("", "Child", "BOOK", "student", " child"):
            with self.subTest(bad_kind=bad_kind):
                with self.assertRaises(ValueError):
                    self.registry.register(uid, bad_kind, "child-1")
                self.assert_unchanged()

    def test_register_rejects_invalid_object_id(self):
        uid = b"\x01\x02\x03\x04"
        for bad_id in (None, 1, b"child-1", ["child-1"]):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(TypeError):
                    self.registry.register(uid, "child", bad_id)
                self.assert_unchanged()

        for bad_id in ("", " ", "\t\n", "   "):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    self.registry.register(uid, "child", bad_id)
                self.assert_unchanged()

    def test_resolve_rejects_invalid_uid_and_keeps_state(self):
        for bad_uid in (None, "01020304", bytearray(4), 1234):
            with self.subTest(bad_uid=bad_uid):
                with self.assertRaises(TypeError):
                    self.registry.resolve(bad_uid)
                self.assert_unchanged()

        for bad_uid in (b"", b"\x01" * 5, b"\x01" * 10 + b"\x01"):
            with self.subTest(length=len(bad_uid)):
                with self.assertRaises(ValueError):
                    self.registry.resolve(bad_uid)
                self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
