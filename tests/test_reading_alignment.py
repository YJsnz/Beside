import unittest

from device.reader.speech.reading_alignment import TimedText, align_reading


class AlignmentTests(unittest.TestCase):
    def test_matches_pauses_repeats_and_uncertainty(self):
        spans = [TimedText("纸船", 0, 400, 0.99), TimedText("纸船", 400, 800, 0.99),
                 TimedText("漂向", 1800, 2200, 0.99), TimedText("荷叶", 2200, 2600, 0.3)]
        result = align_reading("纸船漂向荷叶旁边。", spans)
        kinds = {s.kind for s in result}
        self.assertTrue({"match", "repeat", "pause", "uncertain", "omission"} <= kinds)
        self.assertTrue(all(s.end_ms >= s.start_ms for s in result if s.start_ms is not None))

    def test_invalid_or_overlapping_inputs_rejected(self):
        for spans in ([TimedText("纸", 0, 10, float("nan"))],
                      [TimedText("纸", 0, 20, 1), TimedText("船", 10, 30, 1)]):
            with self.assertRaises(ValueError):
                align_reading("纸船", spans)
