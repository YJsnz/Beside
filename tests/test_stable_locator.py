import unittest

from device.reader.location.reference_index import BookVersion, PageReference, ReferenceIndex
from device.reader.location.stable_locator import StableLocator


class LocatorTests(unittest.TestCase):
    def setUp(self):
        self.version = BookVersion("b", "e", 1)
        self.refs = [PageReference(1, 1, 0, ("a",)), PageReference(2, 2, 2**64 - 1, ("b",)),
                     PageReference(5, 5, 0xAAAAAAAAAAAAAAAA, ("e",))]
        self.locator = StableLocator(ReferenceIndex(self.version, self.refs), self.version, current=self.refs[0])

    def obs(self, value, t, visibility=1):
        return self.locator.observe(value, visibility=visibility, timestamp=t)

    def test_confirmation_occlusion_and_repeated_frames(self):
        value = self.refs[1].fingerprint
        self.assertEqual(self.obs(value, 1).status, "waiting")
        self.assertEqual(self.obs(value, 2, 0.2).status, "low_confidence")
        self.assertEqual(self.obs(value, 3).status, "waiting")
        self.assertEqual(self.obs(value, 3).status, "stale")
        self.assertEqual(self.obs(value, 4).status, "waiting")
        self.assertEqual(self.obs(value, 4.2).status, "waiting")
        result = self.obs(value, 4.4)
        self.assertEqual((result.status, result.reference), ("confirmed", self.refs[1]))
        self.assertEqual(self.obs(value, 4.6).status, "unchanged")

    def test_jump_ambiguity_and_gap(self):
        self.assertEqual(self.obs(self.refs[2].fingerprint, 1).status, "jump_requires_confirmation")
        self.assertEqual(self.obs(2**32 - 1, 2).status, "low_confidence")
        self.assertEqual(self.obs(self.refs[1].fingerprint, 3).status, "waiting")
        self.assertEqual(self.obs(self.refs[1].fingerprint, 5).status, "waiting")
        close = [self.refs[0], PageReference(2, 2, 1, ("b",))]
        self.locator = StableLocator(ReferenceIndex(self.version, close), self.version)
        self.assertEqual(self.obs(0, 1).status, "ambiguous")
