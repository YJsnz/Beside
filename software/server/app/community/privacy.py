"""Fail-closed checks for separately reviewed anonymous text.

The reviewer must remove identifying descriptions as well as direct identifiers.
Pattern checks are a second line of defense and cannot replace human review.
"""

from dataclasses import dataclass
import hashlib
import hmac
import re
import unicodedata


_CONTACT = re.compile(
    r"(?:[a-z0-9._%+-]+\s*@\s*[a-z0-9.-]+\.[a-z]{2,}|"
    r"(?:https?://|www\.)\S+|(?:\+?\d[\s-]*){8,18}|"
    r"(?:微信|微信号|手机号|电话号码|身份证|住址|门牌号)\s*[:：])", re.IGNORECASE)
_LOCATION = re.compile(r"(?:[\u4e00-\u9fff]{2,}(?:小学|中学|幼儿园|小区|街道|路\d+号)|"
                       r"[一二三四五六七八九十\d]+年级[一二三四五六七八九十\d]+班)")
_AUDIO = re.compile(r"\.(?:wav|mp3|m4a|aac|ogg|flac|pcm)(?:\b|$)", re.IGNORECASE)


@dataclass(frozen=True)
class PrivacyReview:
    """Issued by the trusted review workflow for the exact approved text."""

    reference: str
    text_sha256: str
    approved: bool


@dataclass(frozen=True)
class AnonymousText:
    text: str
    review_reference: str
    sha256: str


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _compact(text):
    return "".join(c for c in _normalized(text) if c.isalnum())


def draft_redaction(text, *, identifiers):
    """Produce an editable draft, never an approved publication."""
    if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 1000
            or not isinstance(identifiers, (tuple, list)) or not identifiers
            or any(not isinstance(v, str) or not _compact(v) for v in identifiers)):
        return None
    draft = unicodedata.normalize("NFKC", text).strip()
    for name in sorted(identifiers, key=len, reverse=True):
        draft = re.sub(re.escape(unicodedata.normalize("NFKC", name)), "[已隐藏]", draft, flags=re.IGNORECASE)
    draft = _CONTACT.sub("[已隐藏]", draft)
    draft = _LOCATION.sub("[已隐藏]", draft)
    draft = re.sub(r"\S*\.(?:wav|mp3|m4a|aac|ogg|flac|pcm)\b", "[已隐藏]", draft, flags=re.IGNORECASE)
    return draft if not any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in draft) else None


def reviewed_anonymous_text(text, *, identifiers, review):
    """Return approved text only. The caller supplies trusted identity terms.

    No audio, source text, child identifier, or storage URL is accepted.
    """
    if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 500
            or not isinstance(identifiers, (tuple, list)) or not identifiers
            or any(not isinstance(v, str) or not _compact(v) for v in identifiers)
            or not isinstance(review, PrivacyReview) or review.approved is not True
            or not isinstance(review.reference, str) or not review.reference.strip() or len(review.reference) > 256
            or not isinstance(review.text_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", review.text_sha256)):
        return None
    text = text.strip()
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in text):
        return None
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(digest, review.text_sha256):
        return None
    normalized, compact = _normalized(text), _compact(text)
    if (_CONTACT.search(normalized) or _LOCATION.search(normalized) or _AUDIO.search(normalized)
            or any(_compact(name) in compact for name in identifiers)):
        return None
    return AnonymousText(text, review.reference, digest)
