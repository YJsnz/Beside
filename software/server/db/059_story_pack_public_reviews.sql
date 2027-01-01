-- Public applications are separate from family-private publications.
BEGIN;
CREATE TABLE story_content_reviewers (
    account_id text PRIMARY KEY REFERENCES accounts(id),
    enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE story_public_applications (
    id text PRIMARY KEY,
    applicant_id text NOT NULL REFERENCES accounts(id),
    manifest_bytes bytea NOT NULL,
    manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    reviewer_id text REFERENCES accounts(id),
    review_reference text,
    review_reason text,
    rights_verified boolean NOT NULL DEFAULT false,
    privacy_verified boolean NOT NULL DEFAULT false,
    published_pack_id text REFERENCES story_packs(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    reviewed_at timestamptz,
    UNIQUE (applicant_id, manifest_sha256),
    CHECK ((status='pending' AND reviewer_id IS NULL AND reviewed_at IS NULL AND published_pack_id IS NULL)
        OR (status='rejected' AND reviewer_id IS NOT NULL AND reviewed_at IS NOT NULL AND published_pack_id IS NULL)
        OR (status='approved' AND reviewer_id IS NOT NULL AND reviewed_at IS NOT NULL
            AND published_pack_id IS NOT NULL AND rights_verified AND privacy_verified)),
    CHECK (reviewer_id IS NULL OR reviewer_id <> applicant_id),
    CHECK (status='pending' OR (review_reference IS NOT NULL AND review_reason IS NOT NULL
        AND length(btrim(review_reference))>0 AND length(btrim(review_reason))>0))
);
CREATE FUNCTION guard_story_public_application() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'public application history is immutable' USING ERRCODE='23514';
    END IF;
    IF OLD.status<>'pending' OR NEW.status NOT IN ('approved','rejected')
       OR NEW.id IS DISTINCT FROM OLD.id OR NEW.applicant_id IS DISTINCT FROM OLD.applicant_id
       OR NEW.manifest_bytes IS DISTINCT FROM OLD.manifest_bytes
       OR NEW.manifest_sha256 IS DISTINCT FROM OLD.manifest_sha256
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'public application content is immutable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER story_public_application_guard BEFORE UPDATE OR DELETE ON story_public_applications
    FOR EACH ROW EXECUTE FUNCTION guard_story_public_application();
COMMIT;
