import unittest

from device.reader.session.sentence_follow import SentenceFollow
from test_sentence_follow import FollowReader


class FollowQualityTests(unittest.TestCase):
    def test_uncertain_input_never_advances_or_marks_wrong(self):
        follow = SentenceFollow(FollowReader(), clock=lambda: 1)
        follow.step()
        prompt = follow.prompt
        for quality, reason in (({"capture_ok": False}, "capture_unavailable"),
                ({"location_stable": False}, "location_uncertain"),
                ({}, "recognition_uncertain"), ({"confidence": 0.4}, "recognition_uncertain"),
                ({"confidence": float("nan")}, "recognition_uncertain"),
                ({"confidence": True}, "recognition_uncertain")):
            self.assertEqual(follow.submit(prompt, "纸船漂向荷叶", **quality), "retry")
            self.assertEqual(follow.feedback, reason)
            self.assertIs(follow.prompt, prompt)
            self.assertEqual(follow.step(), 0)
        self.assertEqual(follow.submit(prompt, "纸船漂向荷叶", confidence=0.9), "matched")
        self.assertIsNone(follow.feedback)
