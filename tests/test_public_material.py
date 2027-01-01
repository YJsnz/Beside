import hashlib
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.privacy import PrivacyReview, reviewed_anonymous_text
from app.community.public_material import public_material


def approved(text):
    review = PrivacyReview("private-review", hashlib.sha256(text.encode()).hexdigest(), True)
    return reviewed_anonymous_text(text, identifiers=["小明"], review=review)


class PublicMaterialTests(unittest.TestCase):
    def test_projection_contains_only_text_and_topic(self):
        value = approved("纸船为什么漂走？")
        self.assertEqual(public_material(value, topic="故事情节"), {"text": "纸船为什么漂走？", "topic": "故事情节"})
        self.assertNotIn("private-review", str(public_material(value, topic="故事情节")))

    def test_labels_unknown_topics_and_unreviewed_text_are_rejected(self):
        for text in ("这个孩子很内向。", "他是差生。", "性格很好。"):
            self.assertIsNone(public_material(approved(text), topic="表达想法"))
        self.assertIsNone(public_material(approved("纸船漂走了。"), topic="孩子性格"))
        self.assertIsNone(public_material("未经审核", topic="故事情节"))
