-- 叠加想法关联已发布的上游素材，关系创建后不可改写。
BEGIN;
CREATE TABLE community_memory_links (
    child_intent_id text PRIMARY KEY REFERENCES community_share_intents(id),
    parent_publication_id text NOT NULL REFERENCES community_material_publications(id)
);
CREATE FUNCTION guard_community_memory_link() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'memory link is immutable' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM community_share_intents child
        JOIN community_material_publications p ON p.id=NEW.parent_publication_id AND p.revoked_at IS NULL
        JOIN community_share_intents parent ON parent.id=p.intent_id
        WHERE child.id=NEW.child_intent_id AND child.class_id=parent.class_id AND child.id<>parent.id
          AND p.published_at<=child.created_at
          AND NOT EXISTS (SELECT 1 FROM community_material_publications own WHERE own.intent_id=child.id)
    ) THEN
        RAISE EXCEPTION 'invalid memory link' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER community_memory_link_guard BEFORE INSERT OR UPDATE OR DELETE ON community_memory_links
    FOR EACH ROW EXECUTE FUNCTION guard_community_memory_link();
COMMIT;
