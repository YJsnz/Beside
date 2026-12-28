-- Private, source-linked encouragements and per-device playback receipts.
BEGIN;
CREATE TABLE history_encouragements (
    id text PRIMARY KEY,
    child_id text NOT NULL REFERENCES children(id),
    sender_id text NOT NULL REFERENCES accounts(id),
    request_key text NOT NULL,
    reading_id text REFERENCES reading_sessions(id),
    discussion_id text REFERENCES family_discussions(id),
    safety_id text REFERENCES safety_completions(id),
    phrase text NOT NULL CHECK (phrase IN ('good_effort','keep_going','proud')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (sender_id, request_key),
    CHECK (num_nonnulls(reading_id,discussion_id,safety_id)=1)
);
CREATE TABLE history_encouragement_deliveries (
    encouragement_id text NOT NULL REFERENCES history_encouragements(id),
    profile_id text NOT NULL,
    child_id text NOT NULL,
    outcome text CHECK (outcome IN ('played','interrupted')),
    acknowledged_at timestamptz,
    PRIMARY KEY (encouragement_id,profile_id),
    FOREIGN KEY (profile_id,child_id) REFERENCES device_profiles(id,child_id),
    CHECK ((outcome IS NULL) = (acknowledged_at IS NULL))
);
CREATE INDEX encouragement_pending ON history_encouragement_deliveries(profile_id)
    WHERE outcome IS NULL;
COMMIT;
