-- 私有声音样本只在独立许可有效后保存，撤回时清除。
BEGIN;
CREATE TABLE narrator_samples (
    consent_id text PRIMARY KEY REFERENCES narrator_consents(id),
    audio bytea NOT NULL CHECK (octet_length(audio) BETWEEN 44 AND 324096),
    audio_sha256 text NOT NULL CHECK (audio_sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE FUNCTION guard_narrator_sample() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' THEN RAISE EXCEPTION 'sample cannot be changed' USING ERRCODE='23514'; END IF;
    PERFORM 1 FROM narrator_consents WHERE id=NEW.consent_id AND confirmed_at IS NOT NULL AND revoked_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'sample consent unavailable' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER narrator_sample_guard BEFORE INSERT OR UPDATE ON narrator_samples
    FOR EACH ROW EXECUTE FUNCTION guard_narrator_sample();
CREATE FUNCTION clear_revoked_narrator_sample() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.revoked_at IS NOT NULL AND OLD.revoked_at IS NULL THEN
        DELETE FROM narrator_samples WHERE consent_id=NEW.id;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER narrator_sample_clear AFTER UPDATE OF revoked_at ON narrator_consents
    FOR EACH ROW EXECUTE FUNCTION clear_revoked_narrator_sample();
COMMIT;
