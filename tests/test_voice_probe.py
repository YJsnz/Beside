"""Regression tests for the local-only voice probe's question flow."""

import unittest

from lab.voice.probe import ask_sample_question


class VoiceProbeTests(unittest.TestCase):
    def test_reviewed_question_returns_evidence_answer(self):
        result = ask_sample_question("小船为什么停下来")
        self.assertEqual(result, {"status": "answered", "answer": "因为没有风了。", "enqueued": False})

    def test_unknown_question_is_pending_without_an_answer(self):
        result = ask_sample_question("月亮上有几只大象")
        self.assertEqual(result, {"status": "pending", "answer": None, "enqueued": True})

    def test_homophone_error_does_not_invent_an_answer(self):
        result = ask_sample_question("小川为什么停下来")
        self.assertEqual(result, {"status": "pending", "answer": None, "enqueued": True})

    def test_empty_transcript_never_creates_a_question(self):
        self.assertEqual(ask_sample_question("  "), {
            "status": "no_speech", "answer": None, "enqueued": False,
        })


if __name__ == "__main__":
    unittest.main()
