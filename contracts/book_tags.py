"""Physical NFC lookup identifiers. UIDs are not authentication credentials."""
import hashlib
import re


def tag_digest(uid: str) -> str:
    if not isinstance(uid, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{14}|[0-9a-fA-F]{20})", uid):
        raise ValueError("invalid NFC UID")
    return hashlib.sha256(b"beside-book-tag-v1\0" + bytes.fromhex(uid)).hexdigest()
