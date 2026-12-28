-- Family-owned physical book stickers. UID digests are lookup keys, never credentials.
BEGIN;
CREATE TABLE family_book_tags (
    family_id text NOT NULL REFERENCES families(id),
    uid_digest text NOT NULL CHECK (uid_digest ~ '^[0-9a-f]{64}$'),
    pack_id text NOT NULL REFERENCES story_packs(id),
    revision integer NOT NULL CHECK (revision > 0),
    updated_by text NOT NULL REFERENCES accounts(id),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (family_id, uid_digest)
);
COMMIT;
