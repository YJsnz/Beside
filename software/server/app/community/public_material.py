"""Project reviewed anonymous text into a minimal classroom material view."""

import hashlib
import hmac
import re

from .privacy import AnonymousText, _normalized

TOPICS = frozenset({"故事情节", "角色行为", "自然现象", "词语理解", "表达想法"})
_PERSONALITY = re.compile(r"内向|外向|性格|人格|胆小|孤僻|叛逆|多动症|自闭症|智商|天才|笨蛋|优等生|差生")


def public_material(text, *, topic):
    """Return only approved text and a fixed topic, or no public projection.

    The trusted reviewer selects a topic for the content, never for a child.
    """
    if (not isinstance(text, AnonymousText) or not isinstance(topic, str) or topic not in TOPICS
            or not isinstance(text.text, str) or not isinstance(text.sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", text.sha256)):
        return None
    digest = hashlib.sha256(text.text.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(digest, text.sha256) or _PERSONALITY.search(_normalized(text.text)):
        return None
    return {"text": text.text, "topic": topic}
