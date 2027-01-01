-- 审核后的匿名文本独立存放，撤销后不得恢复旧发布。
BEGIN;
CREATE TABLE community_material_publications (
    id text PRIMARY KEY,
    intent_id text NOT NULL REFERENCES community_share_intents(id),
    text_body text NOT NULL CHECK (char_length(text_body) BETWEEN 1 AND 500),
    text_sha256 text NOT NULL CHECK (text_sha256 ~ '^[0-9a-f]{64}$'),
    topic text NOT NULL CHECK (topic IN ('故事情节','角色行为','自然现象','词语理解','表达想法')),
    review_reference text NOT NULL CHECK (btrim(review_reference) <> ''),
    published_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    UNIQUE (intent_id,review_reference),
    CHECK (revoked_at IS NULL OR revoked_at >= published_at)
);
CREATE UNIQUE INDEX one_active_community_publication ON community_material_publications(intent_id)
    WHERE revoked_at IS NULL;
CREATE FUNCTION guard_community_material_publication() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'publication history is immutable' USING ERRCODE='23514';
    ELSIF TG_OP='UPDATE' THEN
        IF OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL OR
           (to_jsonb(NEW) - 'revoked_at') IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_at') THEN
            RAISE EXCEPTION 'only publication revocation is permitted' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'new publication cannot be revoked' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER community_material_publication_guard BEFORE INSERT OR UPDATE OR DELETE ON community_material_publications
    FOR EACH ROW EXECUTE FUNCTION guard_community_material_publication();
COMMIT;
