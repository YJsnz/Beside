import hashlib
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.privacy import PrivacyReview, draft_redaction, reviewed_anonymous_text


def review(text, approved=True):
    return PrivacyReview("review-1", hashlib.sha256(text.strip().encode()).hexdigest(), approved)


class CommunityPrivacyTests(unittest.TestCase):
    def test_direct_identifiers_are_removed_from_draft_and_require_review(self):
        text = "小明在星河小学，电话13800138000，录音 private.wav。"
        draft = draft_redaction(text, identifiers=["小明", "星河小学"])
        for private in ("小明", "星河小学", "13800138000", "private.wav"):
            self.assertNotIn(private, draft)
        self.assertIsNone(reviewed_anonymous_text(draft, identifiers=["小明"], review=None))
        self.assertIsNotNone(reviewed_anonymous_text(draft, identifiers=["小明"], review=review(draft)))

    def test_residual_identifiers_and_audio_fail_closed(self):
        for text in ("小 明喜欢船。", "邮箱 a@example.com", "电话１３８００１３８０００", "听这个 a.wav",
                     "去星河小学玩。", "三年级二班的故事。", "https://example.com/a", "小\u200b明喜欢船。"):
            with self.subTest(text=text):
                self.assertIsNone(reviewed_anonymous_text(text, identifiers=["小明"], review=review(text)))

    def test_review_is_bound_to_exact_text_and_must_approve(self):
        text = "我想知道纸船为什么漂走。"
        approved = review(text)
        self.assertIsNotNone(reviewed_anonymous_text(text, identifiers=["小明"], review=approved))
        self.assertIsNone(reviewed_anonymous_text(text + "后来呢？", identifiers=["小明"], review=approved))
        self.assertIsNone(reviewed_anonymous_text(text, identifiers=["小明"], review=review(text, False)))
        self.assertIsNone(reviewed_anonymous_text(text, identifiers=[], review=approved))
        self.assertIsNone(reviewed_anonymous_text(b"audio", identifiers=["小明"], review=approved))
