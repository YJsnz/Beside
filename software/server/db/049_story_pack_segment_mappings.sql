-- 已审核的跨书版段落对应关系，撤销后须重新审核建立新记录。
BEGIN;
CREATE TABLE story_pack_segment_mappings (
    id text PRIMARY KEY,
    source_pack_id text NOT NULL REFERENCES story_pack_publications(pack_id),
    target_pack_id text NOT NULL REFERENCES story_pack_publications(pack_id),
    source_segment_id text NOT NULL CHECK (btrim(source_segment_id) <> ''),
    target_segment_id text NOT NULL CHECK (btrim(target_segment_id) <> ''),
    review_reference text NOT NULL CHECK (btrim(review_reference) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    CHECK (source_pack_id <> target_pack_id),
    CHECK (revoked_at IS NULL OR revoked_at >= created_at)
);
CREATE UNIQUE INDEX active_source_segment_mapping ON story_pack_segment_mappings
    (source_pack_id,target_pack_id,source_segment_id) WHERE revoked_at IS NULL;
CREATE UNIQUE INDEX active_target_segment_mapping ON story_pack_segment_mappings
    (source_pack_id,target_pack_id,target_segment_id) WHERE revoked_at IS NULL;

CREATE FUNCTION guard_story_pack_segment_mapping() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'mapping history is immutable' USING ERRCODE='23514';
    ELSIF TG_OP='UPDATE' THEN
        IF OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL OR
           (to_jsonb(NEW) - 'revoked_at') IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_at') THEN
            RAISE EXCEPTION 'only mapping revocation is permitted' USING ERRCODE='23514';
        END IF;
    ELSE
        IF NEW.revoked_at IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM story_packs a JOIN story_packs b ON a.book_id=b.book_id
            WHERE a.id=NEW.source_pack_id AND b.id=NEW.target_pack_id
        ) THEN
            RAISE EXCEPTION 'mapping requires two published packs of the same book' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER story_pack_segment_mapping_guard BEFORE INSERT OR UPDATE OR DELETE ON story_pack_segment_mappings
    FOR EACH ROW EXECUTE FUNCTION guard_story_pack_segment_mapping();
COMMIT;
