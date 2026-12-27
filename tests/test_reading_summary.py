import unittest

from device.reader.speech.reading_alignment import TimedText, align_reading
from device.reader.speech.reading_summary import summarize_reading


class SummaryTests(unittest.TestCase):
    def test_uncertainty_excluded_and_keywords_checked(self):
        target = "纸船漂向荷叶。"
        aligned = align_reading(target, [TimedText("纸船", 0, 500, 1), TimedText("漂向", 1500, 2000, 1),
                                          TimedText("荷叶", 2000, 2500, 0.2)])
        result = summarize_reading(target, aligned, keywords=("纸船", "荷叶"))
        self.assertAlmostEqual(result.completion, 4 / 6)
        self.assertAlmostEqual(result.characters_per_minute, 96)
        self.assertEqual(result.covered_keywords, ("纸船",))
        self.assertEqual(result.uncertain_ranges, ((4, 6),))
        self.assertEqual(result.pause_count, 1)
        with self.assertRaises(ValueError):
            summarize_reading(target, aligned, keywords=("青蛙",))

    def test_no_recognition_has_no_rate(self):
        result = summarize_reading("纸船", align_reading("纸船", []))
        self.assertEqual(result.completion, 0)
        self.assertIsNone(result.characters_per_minute)
