-- R14: immutable teacher request identities and per-profile reminder deliveries.
BEGIN;
CREATE TABLE class_reminder_requests (
    id text PRIMARY KEY,
    account_id text NOT NULL REFERENCES accounts(id),
    request_key text NOT NULL,
    fingerprint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(account_id,request_key)
);
CREATE TABLE class_reminders (
    id text PRIMARY KEY,
    request_id text NOT NULL REFERENCES class_reminder_requests(id),
    assignment_id text NOT NULL,
    profile_id text NOT NULL,
    child_id text NOT NULL,
    pack_id text NOT NULL,
    due_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    audio_id text NOT NULL CHECK (audio_id='task-unread'),
    outcome text CHECK (outcome IN ('played','interrupted')),
    acknowledged_at timestamptz,
    UNIQUE(request_id,profile_id,assignment_id),
    FOREIGN KEY(assignment_id,child_id,pack_id) REFERENCES assignments(id,child_id,pack_id),
    FOREIGN KEY(profile_id,child_id) REFERENCES device_profiles(id,child_id),
    CHECK (expires_at>due_at),
    CHECK ((outcome IS NULL) = (acknowledged_at IS NULL))
);
CREATE INDEX class_reminders_recent ON class_reminders(assignment_id,due_at DESC);
COMMIT;
