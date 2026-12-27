"""Version-scoped visual references for page and spread localization."""

from dataclasses import dataclass
import json


def _id(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("identifier must be nonempty")
    return value


def page_fingerprint(rows):
    """Compute a 64-bit difference hash from a normalized 9 by 8 gray image."""
    if len(rows) != 8 or any(len(row) != 9 for row in rows):
        raise ValueError("expected 8 rows of 9 grayscale values")
    value = 0
    for row in rows:
        if any(type(pixel) is not int or not 0 <= pixel <= 255 for pixel in row):
            raise ValueError("invalid grayscale value")
        for left, right in zip(row, row[1:]):
            value = (value << 1) | int(left > right)
    return value


@dataclass(frozen=True)
class BookVersion:
    book_id: str
    edition_id: str
    revision: int

    def __post_init__(self):
        _id(self.book_id)
        _id(self.edition_id)
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("invalid pack revision")


@dataclass(frozen=True)
class PageReference:
    page_start: int
    page_end: int
    fingerprint: int
    segment_ids: tuple[str, ...]

    def __post_init__(self):
        if (type(self.page_start) is not int or type(self.page_end) is not int
                or self.page_start < 1 or self.page_end not in (self.page_start, self.page_start + 1)
                or type(self.fingerprint) is not int or not 0 <= self.fingerprint < 2**64
                or not isinstance(self.segment_ids, tuple) or not self.segment_ids
                or len(set(self.segment_ids)) != len(self.segment_ids)):
            raise ValueError("invalid page reference")
        for sid in self.segment_ids:
            _id(sid)


class ReferenceIndex:
    def __init__(self, version, references):
        if not isinstance(version, BookVersion):
            raise ValueError("book version required")
        self.version = version
        self.references = tuple(references)
        if not self.references or any(not isinstance(r, PageReference) for r in self.references):
            raise ValueError("page references required")
        if len(set(self.references)) != len(self.references):
            raise ValueError("duplicate page reference")

    def for_version(self, version):
        if version != self.version:
            raise ValueError("reference index belongs to another book version")
        return self.references

    def to_json(self):
        return json.dumps({"format": 1, "bookId": self.version.book_id, "editionId": self.version.edition_id,
            "packRevision": self.version.revision, "references": [
                {"start": r.page_start, "end": r.page_end, "hash": f"{r.fingerprint:016x}",
                 "segments": r.segment_ids} for r in self.references]}, ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw, *, expected_version):
        data = json.loads(raw)
        if data.get("format") != 1:
            raise ValueError("unsupported reference format")
        version = BookVersion(data["bookId"], data["editionId"], data["packRevision"])
        if version != expected_version:
            raise ValueError("reference index belongs to another book version")
        refs = []
        for r in data["references"]:
            h = r["hash"]
            if not isinstance(h, str) or len(h) != 16 or any(c not in "0123456789abcdef" for c in h):
                raise ValueError("invalid reference hash")
            refs.append(PageReference(r["start"], r["end"], int(h, 16), tuple(r["segments"])))
        return cls(version, refs)
