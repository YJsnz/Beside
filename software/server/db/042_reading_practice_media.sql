-- Private reading summaries and explicitly authorized, bounded audio clips.
BEGIN;
CREATE TABLE reading_practice_reports (
    session_id text NOT NULL REFERENCES reading_sessions(id),
    segment_id text NOT NULL,
    summary jsonb NOT NULL CHECK (jsonb_typeof(summary)='object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id,segment_id)
);
CREATE TABLE reading_practice_consents (
    id text PRIMARY KEY,
    session_id text NOT NULL,
    segment_id text NOT NULL,
    member_id text NOT NULL REFERENCES family_members(id),
    max_seconds integer NOT NULL DEFAULT 10 CHECK (max_seconds BETWEEN 1 AND 10),
    granted_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    audio bytea,
    audio_sha256 text,
    FOREIGN KEY (session_id,segment_id) REFERENCES reading_practice_reports(session_id,segment_id),
    CHECK ((audio IS NULL) = (audio_sha256 IS NULL)),
    CHECK (revoked_at IS NULL OR audio IS NULL)
);
CREATE UNIQUE INDEX active_reading_practice_consent
    ON reading_practice_consents(session_id,segment_id,member_id) WHERE revoked_at IS NULL;
COMMIT;
