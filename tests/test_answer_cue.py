import struct
import unittest

from device.reader.dialogue.answer_cue import answer_cue_pcm, with_answer_cue
from device.reader.dialogue.question_flow import QuestionFlowStateError


class AnswerCueTests(unittest.TestCase):
    def test_drains_cue_before_answer(self):
        events = []
        class Output:
            def __init__(self, **kwargs):
                self.settings = kwargs
            def write(self, data):
                events.append(("cue", len(data)))
            def close(self):
                events.append("drained")
            def abort(self):
                events.append("aborted")
        play = with_answer_cue(lambda flow: events.append(("answer", flow)),
                               is_current=lambda _: True, output_factory=Output)
        play("flow")
        self.assertEqual(events, [("cue", 8960), "drained", ("answer", "flow")])
        samples = [v[0] for v in struct.iter_unpack("<h", answer_cue_pcm())]
        self.assertEqual(samples[0], 0)
        self.assertLessEqual(max(map(abs, samples)), 1500)
        self.assertTrue(all(v == 0 for v in samples[-1600:]))

    def test_session_change_during_cue_stops_answer(self):
        state, events = [True], []
        class Output:
            def __init__(self, **kwargs): pass
            def write(self, data): state[0] = False
            def close(self): events.append("drained")
            def abort(self): events.append("aborted")
        play = with_answer_cue(lambda _: events.append("answer"),
                               is_current=lambda _: state[0], output_factory=Output)
        with self.assertRaises(QuestionFlowStateError):
            play("flow")
        self.assertEqual(events, ["drained"])

    def test_output_failure_aborts_without_answer(self):
        events = []
        class Output:
            def __init__(self, **kwargs): pass
            def write(self, data): raise OSError("output failed")
            def close(self): events.append("drained")
            def abort(self): events.append("aborted")
        play = with_answer_cue(lambda _: events.append("answer"),
                               is_current=lambda _: True, output_factory=Output)
        with self.assertRaises(OSError):
            play("flow")
        self.assertEqual(events, ["aborted"])


if __name__ == "__main__":
    unittest.main()
