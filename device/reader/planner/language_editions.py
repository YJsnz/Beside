"""Switch installed language editions without sharing their checkpoints."""

from dataclasses import dataclass


@dataclass(frozen=True)
class LanguageEdition:
    book_id: str
    edition_id: str
    revision: int
    language: str

    def __post_init__(self):
        if (any(not isinstance(v, str) or not v.strip() for v in
                (self.book_id, self.edition_id, self.language)) or type(self.revision) is not int or self.revision < 1):
            raise ValueError("invalid language edition")

    @classmethod
    def from_manifest(cls, manifest):
        return cls(manifest["bookId"], manifest["editionId"], manifest["packRevision"], manifest["language"])


class LanguageSwitch:
    """Save the old session before opening an explicitly authorized edition.

    The catalog must come from verified installed manifests. The reader factory
    receives the selected edition and creates a fresh session for the same child.
    """

    def __init__(self, reader, editions, *, authorize, open_reader):
        self.reader, self.authorize, self.open_reader = reader, authorize, open_reader
        self.child_id = reader.child_id
        self.editions = {}
        ids = set()
        for edition in editions:
            if (not isinstance(edition, LanguageEdition) or edition.book_id != reader.book_id
                    or edition.language in self.editions or edition.edition_id in ids):
                raise ValueError("languages require distinct editions of the same book")
            self.editions[edition.language] = edition
            ids.add(edition.edition_id)
        if not callable(authorize) or not callable(open_reader):
            raise TypeError("authorization and reader factory required")

    def switch(self, language):
        target = self.editions.get(language)
        if target is None or self.authorize(target) is not True:
            raise PermissionError("language edition unavailable")
        if self.reader is not None and self.reader.edition_id == target.edition_id and self.reader.pack_revision == target.revision:
            return self.reader
        if self.reader is not None:
            self.reader.finish()
            self.reader.close()
            self.reader = None
        candidate = self.open_reader(target)
        if (candidate.child_id, candidate.book_id, candidate.edition_id, candidate.pack_revision) != (
                self.child_id, target.book_id, target.edition_id, target.revision):
            candidate.close()
            raise ValueError("reader factory returned a different scope")
        self.reader = candidate
        return self.reader
