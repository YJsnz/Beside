"""Transactional device change replica. The reading outbox is independent."""

import json
import sqlite3

KINDS = frozenset({"grant", "plan", "pack", "answer", "reminder", "permission", "book_tag"})


def _id(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or "\x00" in value:
        raise ValueError("invalid synchronization identifier")
    return value


class CursorConflict(ValueError):
    """The response no longer follows the locally committed cursor."""


class SyncReplica:
    """Store authorized metadata and its cursor in the same SQLite transaction.

    Callers must consult the replica before using cached resources. The event
    journal has its own tables and is never modified by snapshot replacement.
    """

    def __init__(self, path, *, scope):
        self.scope = _id(scope)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS replica_meta (singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                scope TEXT NOT NULL, cursor TEXT);
            CREATE TABLE IF NOT EXISTS replica_items (kind TEXT NOT NULL, item_id TEXT NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY(kind,item_id));
        """)
        self.db.execute("INSERT OR IGNORE INTO replica_meta VALUES (1, ?, NULL)", (self.scope,))
        if self.db.execute("SELECT scope FROM replica_meta WHERE singleton=1").fetchone()[0] != self.scope:
            self.db.close()
            raise ValueError("replica belongs to another device binding")

    @property
    def cursor(self):
        return self.db.execute("SELECT cursor FROM replica_meta WHERE singleton=1").fetchone()[0]

    def get(self, kind, item_id):
        row = self.db.execute("SELECT payload FROM replica_items WHERE kind=? AND item_id=?",
                              (kind, item_id)).fetchone()
        return json.loads(row[0]) if row else None

    def items(self, kind):
        if kind not in KINDS:
            raise ValueError("unknown synchronization kind")
        rows = self.db.execute("SELECT item_id, payload FROM replica_items WHERE kind=? ORDER BY item_id",
                               (kind,)).fetchall()
        return [(key, json.loads(payload)) for key, payload in rows]

    def apply(self, page):
        """Apply one delta or complete replacement snapshot, then advance the cursor."""
        if (not isinstance(page, dict) or set(page) != {"version", "scope", "mode", "fromCursor", "nextCursor", "changes"}
                or type(page["version"]) is not int or page["version"] != 1 or page["scope"] != self.scope
                or page["mode"] not in ("delta", "snapshot") or not isinstance(page["changes"], list)
                or len(page["changes"]) > 1000):
            raise ValueError("invalid synchronization page")
        previous = page["fromCursor"]
        if previous is not None:
            _id(previous)
        next_cursor = _id(page["nextCursor"])
        if next_cursor == previous:
            raise ValueError("cursor must advance")
        changes, seen = [], set()
        for change in page["changes"]:
            if (not isinstance(change, dict) or set(change) != {"kind", "id", "value"}
                    or not isinstance(change["kind"], str) or change["kind"] not in KINDS):
                raise ValueError("invalid synchronization change")
            key = (change["kind"], _id(change["id"]))
            if key in seen or (change["value"] is not None and not isinstance(change["value"], dict)):
                raise ValueError("duplicate or invalid synchronization change")
            if page["mode"] == "snapshot" and change["value"] is None:
                raise ValueError("snapshot cannot contain tombstones")
            seen.add(key)
            payload = None if change["value"] is None else json.dumps(change["value"], ensure_ascii=False, allow_nan=False)
            if payload is not None and len(payload.encode("utf-8")) > 65536:
                raise ValueError("synchronization item exceeds limit")
            changes.append((*key, payload))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.cursor != previous:
                raise CursorConflict("cursor changed; fetch again")
            if page["mode"] == "snapshot":
                self.db.execute("DELETE FROM replica_items")
            for kind, item_id, payload in changes:
                if payload is None:
                    self.db.execute("DELETE FROM replica_items WHERE kind=? AND item_id=?", (kind, item_id))
                else:
                    self.db.execute("INSERT OR REPLACE INTO replica_items VALUES (?, ?, ?)", (kind, item_id, payload))
            self.db.execute("UPDATE replica_meta SET cursor=? WHERE singleton=1", (next_cursor,))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def close(self):
        self.db.close()
