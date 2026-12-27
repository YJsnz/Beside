import unittest

from device.reader.planner.source import (AmbiguousReadingSourceError, InvalidReadingSourceError,
    ReadingSourceCandidate as Candidate)
from device.reader.planner.source_grants import SourceGrant, resolve_grant


class SourceGrantTests(unittest.TestCase):
    def test_explicit_selection_preserves_grant(self):
        free = SourceGrant("free", Candidate.free("child", "profile", "pack"))
        family = SourceGrant("family", Candidate.family_delivery("child", "profile", "pack", "delivery"))
        school = SourceGrant("school", Candidate.class_assignment("child", "profile", "pack", "assignment"))
        grants = (free, family, school)
        with self.assertRaises(AmbiguousReadingSourceError):
            resolve_grant("child", "profile", "pack", grants)
        self.assertEqual(resolve_grant("child", "profile", "pack", grants, family.candidate), family)
        self.assertEqual(resolve_grant("child", "profile", "pack", grants, school.candidate), school)
        self.assertEqual(resolve_grant("child", "profile", "pack", (free,)), free)

    def test_rejects_cross_scope_duplicate_and_missing_selection(self):
        free = SourceGrant("grant", Candidate.free("child", "profile", "pack"))
        other = SourceGrant("other", Candidate.free("other", "profile", "pack"))
        for grants in ((free, other), (free, free), ()):
            with self.assertRaises(InvalidReadingSourceError):
                resolve_grant("child", "profile", "pack", grants)
        with self.assertRaises(InvalidReadingSourceError):
            SourceGrant("bad id", free.candidate)
