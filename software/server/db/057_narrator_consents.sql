-- 专属朗读许可与家庭语音留言许可分离。仅保存许可元数据。
BEGIN;
CREATE TABLE narrator_consents (
    id text PRIMARY KEY,
    child_id text NOT NULL,
    family_id text NOT NULL,
    owner_member_id text NOT NULL,
    requester_member_id text NOT NULL,
    purpose text NOT NULL CHECK (purpose='reading_narration'),
    scope_sha256 text NOT NULL CHECK (scope_sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz,
    revoked_at timestamptz,
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id),
    FOREIGN KEY (owner_member_id,family_id) REFERENCES family_members(id,family_id),
    FOREIGN KEY (requester_member_id,family_id) REFERENCES family_members(id,family_id),
    CHECK (confirmed_at IS NULL OR confirmed_at>=created_at),
    CHECK (revoked_at IS NULL OR revoked_at>=created_at)
);
CREATE TABLE narrator_consent_packs (
    consent_id text NOT NULL REFERENCES narrator_consents(id),
    pack_id text NOT NULL REFERENCES story_pack_publications(pack_id),
    PRIMARY KEY (consent_id,pack_id)
);
CREATE FUNCTION guard_narrator_consent() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN RAISE EXCEPTION 'consent cannot be deleted' USING ERRCODE='23514'; END IF;
    IF (NEW.id,NEW.child_id,NEW.family_id,NEW.owner_member_id,NEW.requester_member_id,NEW.purpose,NEW.scope_sha256,NEW.created_at)
       IS DISTINCT FROM (OLD.id,OLD.child_id,OLD.family_id,OLD.owner_member_id,OLD.requester_member_id,OLD.purpose,OLD.scope_sha256,OLD.created_at)
       OR OLD.revoked_at IS NOT NULL OR (OLD.confirmed_at IS NOT NULL AND NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at)
       OR (NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at AND NEW.revoked_at IS NOT NULL) THEN
        RAISE EXCEPTION 'consent identity or terminal state cannot change' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER narrator_consent_guard BEFORE UPDATE OR DELETE ON narrator_consents
    FOR EACH ROW EXECUTE FUNCTION guard_narrator_consent();
CREATE FUNCTION guard_narrator_consent_pack() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'scope is immutable' USING ERRCODE='23514'; END IF;
    PERFORM 1 FROM narrator_consents WHERE id=NEW.consent_id AND confirmed_at IS NULL AND revoked_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'scope is closed' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER narrator_consent_pack_guard BEFORE INSERT OR UPDATE OR DELETE ON narrator_consent_packs
    FOR EACH ROW EXECUTE FUNCTION guard_narrator_consent_pack();
COMMIT;
