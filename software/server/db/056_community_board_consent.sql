-- 班级展示许可在分享登记时固定，重新授权不能恢复旧内容。
BEGIN;
CREATE TABLE community_share_board_grants (
    intent_id text PRIMARY KEY REFERENCES community_share_intents(id),
    grant_id text NOT NULL REFERENCES class_grants(id)
);
CREATE FUNCTION guard_community_board_grant() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'board consent binding is immutable' USING ERRCODE='23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM community_share_intents i JOIN class_grants g
        ON g.id=NEW.grant_id AND g.enrollment_id=i.enrollment_id AND g.child_id=i.child_id
          AND g.class_id=i.class_id AND g.purpose='class_board' AND g.revoked_at IS NULL
        WHERE i.id=NEW.intent_id AND g.granted_at<=i.created_at
          AND (g.expires_at IS NULL OR g.expires_at>i.created_at)
          AND NOT EXISTS (SELECT 1 FROM community_material_publications p WHERE p.intent_id=i.id)) THEN
        RAISE EXCEPTION 'invalid board consent binding' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER community_board_grant_guard BEFORE INSERT OR UPDATE OR DELETE ON community_share_board_grants
    FOR EACH ROW EXECUTE FUNCTION guard_community_board_grant();
COMMIT;
