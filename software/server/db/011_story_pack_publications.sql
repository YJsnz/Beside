-- PostgreSQL / Beside PACK-01 trusted StoryPack publication metadata.
--
-- A publication registers one verified story pack together with an immutable
-- snapshot of its canonical manifest bytes and metadata.  Publication rows are
-- terminal: they cannot be updated or deleted.  A published story pack cannot
-- be deleted or have its identity/content key changed.  Legacy story packs with
-- no publication row are deliberately left alone and can never be promoted by
-- changing them in place.
BEGIN;

CREATE TABLE story_pack_publications (
    pack_id text PRIMARY KEY
        CHECK (btrim(pack_id) <> '')
        REFERENCES story_packs(id),
    manifest_bytes bytea NOT NULL
        CHECK (octet_length(manifest_bytes) > 0),
    manifest_sha256 text NOT NULL
        CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    visibility text NOT NULL
        CHECK (visibility IN ('public', 'family')),
    family_id text REFERENCES families(id),
    review_reference text NOT NULL
        CHECK (btrim(review_reference) <> ''),
    expires_at timestamptz NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT story_pack_publications_scope_family
        CHECK (
            (visibility = 'public' AND family_id IS NULL)
            OR (visibility = 'family' AND family_id IS NOT NULL)
        )
);

CREATE INDEX story_pack_publications_family
    ON story_pack_publications(family_id)
    WHERE visibility = 'family';

-- Publication metadata is immutable once registered.  Updates and deletes are
-- rejected for both the trusted service and direct database callers.
CREATE FUNCTION prevent_story_pack_publication_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'story pack publication records are immutable and cannot be changed or deleted'
        USING ERRCODE = '23514';
END $$;

CREATE TRIGGER story_pack_publication_no_mutation
    BEFORE UPDATE OR DELETE ON story_pack_publications
    FOR EACH ROW EXECUTE FUNCTION prevent_story_pack_publication_mutation();

-- A published story pack's identity and manifest key cannot change, and a
-- published story pack cannot be deleted.  Legacy story packs without a
-- publication row keep their previous behavior.
CREATE FUNCTION prevent_published_story_pack_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM story_pack_publications
         WHERE pack_id = OLD.id
    ) THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'published story pack cannot be deleted'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.book_id IS DISTINCT FROM OLD.book_id
       OR NEW.edition_id IS DISTINCT FROM OLD.edition_id
       OR NEW.revision IS DISTINCT FROM OLD.revision
       OR NEW.manifest_key IS DISTINCT FROM OLD.manifest_key THEN
        RAISE EXCEPTION 'published story pack identity is immutable'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER story_pack_published_no_mutation
    BEFORE UPDATE OR DELETE ON story_packs
    FOR EACH ROW EXECUTE FUNCTION prevent_published_story_pack_mutation();

COMMIT;
