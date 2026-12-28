BEGIN;
CREATE TABLE reading_practice_replies (
    id text PRIMARY KEY,
    session_id text NOT NULL,
    segment_id text NOT NULL,
    child_id text NOT NULL REFERENCES children(id),
    member_id text NOT NULL REFERENCES family_members(id),
    request_key text NOT NULL,
    audio bytea,
    audio_sha256 text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    FOREIGN KEY (session_id,segment_id) REFERENCES reading_practice_reports(session_id,segment_id),
    UNIQUE(member_id,request_key),
    UNIQUE(id,child_id),
    CHECK (revoked_at IS NULL OR audio IS NULL)
);
CREATE TABLE reading_practice_reply_deliveries (
    reply_id text NOT NULL,
    profile_id text NOT NULL,
    child_id text NOT NULL,
    delivered_at timestamptz,
    outcome text CHECK (outcome IN ('played','interrupted')),
    finished_at timestamptz,
    PRIMARY KEY(reply_id,profile_id),
    FOREIGN KEY(reply_id,child_id) REFERENCES reading_practice_replies(id,child_id),
    FOREIGN KEY(profile_id,child_id) REFERENCES device_profiles(id,child_id),
    CHECK ((outcome IS NULL) = (finished_at IS NULL)),
    CHECK (outcome IS NULL OR delivered_at IS NOT NULL)
);
COMMIT;
