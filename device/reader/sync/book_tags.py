"""Resolve synchronized, expiring book tags without treating UIDs as credentials."""
from dataclasses import dataclass
import re
import time

from contracts.book_tags import tag_digest


@dataclass(frozen=True)
class BookTagBinding:
    object_id: str
    pack_id: str
    edition_id: str
    kind: str = "book"


class SyncedBookTags:
    def __init__(self, local, replica, *, clock=time.time):
        self.local, self.replica, self.clock = local, replica, clock

    def resolve(self, uid):
        # Local identity cards take precedence. Configured local books are disallowed
        # when synchronization is enabled so a revoked mapping cannot reappear.
        local = self.local.resolve(uid)
        if local is not None:
            return local if local.kind == "child" else None
        digest = tag_digest(uid.hex())
        value = self.replica.get("book_tag", digest)
        if (not isinstance(value, dict) or set(value) != {"bookId", "editionId", "packId", "expiresAtMs"}
                or type(value["expiresAtMs"]) is not int or value["expiresAtMs"] <= self.clock() * 1000
                or any(not isinstance(value[k], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value[k])
                       for k in ("bookId", "editionId", "packId"))):
            return None
        return BookTagBinding(value["bookId"], value["packId"], value["editionId"])
