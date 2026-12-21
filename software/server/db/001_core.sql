-- PostgreSQL / Beside M1. Run once against a new database.
-- IDs are opaque strings issued by the service (UUID in production).
BEGIN;
CREATE TABLE accounts (
    id text PRIMARY KEY,
    auth_subject text NOT NULL UNIQUE,
    disabled_at timestamptz
);
CREATE TABLE families (
    id text PRIMARY KEY,
    label text NOT NULL
);
CREATE TABLE family_members (
    id text PRIMARY KEY,
    family_id text NOT NULL REFERENCES families,
    account_id text NOT NULL REFERENCES accounts,
    is_admin boolean NOT NULL DEFAULT false,
    ended_at timestamptz,
    UNIQUE (id, family_id)
);
CREATE UNIQUE INDEX current_member ON family_members(family_id, account_id) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX current_admin ON family_members(family_id) WHERE is_admin AND ended_at IS NULL;
CREATE TABLE children (
    id text PRIMARY KEY,
    family_id text NOT NULL REFERENCES families,
    nickname text NOT NULL,
    UNIQUE (id, family_id)
);
CREATE TABLE child_access (
    member_id text NOT NULL,
    child_id text NOT NULL,
    family_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('guardian','companion')),
    PRIMARY KEY (member_id,child_id),
    FOREIGN KEY (member_id,family_id) REFERENCES family_members(id,family_id),
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id)
);
CREATE TABLE devices (
    id text PRIMARY KEY,
    bootstrap_ref text NOT NULL UNIQUE,
    state text NOT NULL DEFAULT 'ready' CHECK (state IN ('ready','wipe_pending','lost')),
    last_seen_at timestamptz
);
CREATE TABLE pairing_challenges (
    id text PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices,
    code_digest text NOT NULL,
    expires_at timestamptz NOT NULL,
    failures smallint NOT NULL DEFAULT 0 CHECK (failures BETWEEN 0 AND 5),
    claimed_by text REFERENCES family_members,
    consumed_at timestamptz
);
CREATE TABLE device_bindings (
    id text PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices,
    family_id text NOT NULL REFERENCES families,
    bound_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    UNIQUE (id,family_id),
    CHECK (ended_at IS NULL OR ended_at >= bound_at)
);
CREATE UNIQUE INDEX one_family_per_device ON device_bindings(device_id) WHERE ended_at IS NULL;
CREATE FUNCTION require_ready_device() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM devices WHERE id=NEW.device_id AND state='ready' FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'device needs recovery or wipe' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER binding_ready BEFORE INSERT ON device_bindings
  FOR EACH ROW EXECUTE FUNCTION require_ready_device();
CREATE TABLE device_profiles (
    id text PRIMARY KEY,
    binding_id text NOT NULL,
    child_id text NOT NULL,
    family_id text NOT NULL,
    ended_at timestamptz,
    UNIQUE(id,child_id),
    FOREIGN KEY (binding_id,family_id) REFERENCES device_bindings(id,family_id),
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id)
);
CREATE UNIQUE INDEX enabled_profile ON device_profiles(binding_id,child_id) WHERE ended_at IS NULL;

CREATE TABLE schools (id text PRIMARY KEY, name text NOT NULL);
CREATE TABLE classrooms (
    id text PRIMARY KEY,
    school_id text REFERENCES schools,
    name text NOT NULL
);
CREATE TABLE teaching (
    id text PRIMARY KEY,
    account_id text NOT NULL REFERENCES accounts,
    class_id text NOT NULL REFERENCES classrooms,
    role text NOT NULL CHECK (role IN ('lead','teacher')),
    ended_at timestamptz,
    UNIQUE (id,class_id)
);
CREATE UNIQUE INDEX current_teacher ON teaching(class_id,account_id) WHERE ended_at IS NULL;
CREATE TABLE family_invitations (
    id text PRIMARY KEY,
    family_id text NOT NULL REFERENCES families,
    issuer_id text NOT NULL,
    recipient_id text NOT NULL REFERENCES accounts,
    token_digest text UNIQUE NOT NULL,
    expires_at timestamptz NOT NULL,
    consumed_at timestamptz,
    revoked_at timestamptz,
    UNIQUE (id,family_id),
    FOREIGN KEY (issuer_id,family_id) REFERENCES family_members(id,family_id)
);
CREATE TABLE invitation_children (
    invitation_id text NOT NULL,
    child_id text NOT NULL,
    family_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('guardian','companion')),
    approved_by text NOT NULL,
    PRIMARY KEY(invitation_id,child_id),
    FOREIGN KEY (invitation_id,family_id) REFERENCES family_invitations(id,family_id),
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id),
    FOREIGN KEY (approved_by,family_id) REFERENCES family_members(id,family_id)
);
CREATE TABLE class_invites (
    id text PRIMARY KEY,
    class_id text NOT NULL REFERENCES classrooms,
    issuer_id text NOT NULL,
    token_digest text UNIQUE NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    FOREIGN KEY (issuer_id,class_id) REFERENCES teaching(id,class_id)
);
CREATE TABLE enrollments (
    id text PRIMARY KEY,
    child_id text NOT NULL REFERENCES children,
    class_id text NOT NULL REFERENCES classrooms,
    status text NOT NULL CHECK (status IN ('pending','active','ended','rejected')),
    UNIQUE (id,child_id,class_id)
);
CREATE UNIQUE INDEX current_enrollment ON enrollments(child_id,class_id) WHERE status IN ('pending','active');
-- A new agreement gets a new id. The prior consent is never reactivated.
CREATE TABLE class_grants (
    id text PRIMARY KEY,
    enrollment_id text NOT NULL,
    child_id text NOT NULL,
    class_id text NOT NULL,
    purpose text NOT NULL CHECK (purpose IN ('task_feedback','question_text','class_board','memory_replay')),
    given_by text NOT NULL REFERENCES accounts,
    granted_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz,
    revoked_at timestamptz,
    FOREIGN KEY (enrollment_id,child_id,class_id) REFERENCES enrollments(id,child_id,class_id),
    UNIQUE(id,enrollment_id,purpose),
    CHECK (expires_at IS NULL OR expires_at > granted_at)
);
CREATE UNIQUE INDEX one_unrevoked_grant ON class_grants(enrollment_id,purpose) WHERE revoked_at IS NULL;

CREATE TABLE story_packs (
    id text PRIMARY KEY,
    book_id text NOT NULL,
    edition_id text NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    manifest_key text NOT NULL,
    UNIQUE(book_id,edition_id,revision)
);
CREATE TABLE tasks (
    id text PRIMARY KEY,
    class_id text NOT NULL REFERENCES classrooms,
    cancelled_at timestamptz,
    UNIQUE (id,class_id)
);
CREATE TABLE task_revisions (
    task_id text NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    class_id text NOT NULL,
    author_teaching_id text NOT NULL,
    pack_id text NOT NULL REFERENCES story_packs,
    rules jsonb NOT NULL,
    PRIMARY KEY (task_id,revision),
    UNIQUE (task_id,revision,class_id,pack_id),
    FOREIGN KEY (task_id,class_id) REFERENCES tasks(id,class_id),
    FOREIGN KEY (author_teaching_id,class_id) REFERENCES teaching(id,class_id)
);
CREATE TABLE assignments (
    id text PRIMARY KEY,
    task_id text NOT NULL,
    revision integer NOT NULL,
    pack_id text NOT NULL,
    class_id text NOT NULL,
    child_id text NOT NULL,
    enrollment_id text NOT NULL,
    feedback_grant_id text NOT NULL,
    purpose text GENERATED ALWAYS AS ('task_feedback'::text) STORED,
    status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','reading','completed','cancelled')),
    UNIQUE(task_id,revision,child_id),
    UNIQUE(id,child_id,pack_id),
    FOREIGN KEY (task_id,revision,class_id,pack_id) REFERENCES task_revisions(task_id,revision,class_id,pack_id),
    FOREIGN KEY (enrollment_id,child_id,class_id) REFERENCES enrollments(id,child_id,class_id),
    FOREIGN KEY (feedback_grant_id,enrollment_id,purpose) REFERENCES class_grants(id,enrollment_id,purpose)
);
CREATE TABLE deliveries (
    id text PRIMARY KEY,
    assignment_id text NOT NULL,
    profile_id text NOT NULL,
    child_id text NOT NULL,
    pack_id text NOT NULL,
    status text NOT NULL CHECK(status IN ('queued','received','downloading','ready','failed','cancelled')),
    UNIQUE (assignment_id,profile_id),
    FOREIGN KEY (assignment_id,child_id,pack_id) REFERENCES assignments(id,child_id,pack_id),
    FOREIGN KEY (profile_id,child_id) REFERENCES device_profiles(id,child_id)
);

-- The server derives device identity from the binding, never from the incoming JSON.
CREATE TABLE reading_sessions (
    id text PRIMARY KEY,
    profile_id text NOT NULL,
    child_id text NOT NULL,
    pack_id text NOT NULL REFERENCES story_packs,
    assignment_id text,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    UNIQUE (id,profile_id),
    FOREIGN KEY (profile_id,child_id) REFERENCES device_profiles(id,child_id),
    FOREIGN KEY (assignment_id,child_id,pack_id) REFERENCES assignments(id,child_id,pack_id),
    CHECK(ended_at IS NULL OR ended_at >= started_at)
);
CREATE INDEX reading_history ON reading_sessions(child_id,started_at DESC);
CREATE TABLE reading_events (
    device_id text NOT NULL REFERENCES devices,
    event_id text NOT NULL,
    session_id text NOT NULL,
    profile_id text NOT NULL,
    seq integer NOT NULL CHECK (seq > 0),
    kind text NOT NULL,
    occurred_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    payload jsonb NOT NULL,
    PRIMARY KEY (device_id,event_id),
    UNIQUE (session_id,seq),
    FOREIGN KEY (session_id,profile_id) REFERENCES reading_sessions(id,profile_id)
);
CREATE FUNCTION require_active_device_profile() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE expected_device text;
BEGIN
    IF TG_TABLE_NAME = 'reading_events' THEN
        expected_device := NEW.device_id;
    END IF;
    PERFORM 1 FROM device_profiles p
      JOIN device_bindings b ON b.id=p.binding_id
      JOIN devices d ON d.id=b.device_id
      WHERE p.id=NEW.profile_id AND p.ended_at IS NULL
        AND b.ended_at IS NULL AND d.state='ready'
        AND (expected_device IS NULL OR d.id=expected_device)
      FOR SHARE OF p,b,d;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'device profile unavailable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER session_profile BEFORE INSERT ON reading_sessions
  FOR EACH ROW EXECUTE FUNCTION require_active_device_profile();
CREATE TRIGGER event_profile BEFORE INSERT ON reading_events
  FOR EACH ROW EXECUTE FUNCTION require_active_device_profile();
CREATE TRIGGER delivery_profile BEFORE INSERT ON deliveries
  FOR EACH ROW EXECUTE FUNCTION require_active_device_profile();

-- This projection deliberately excludes family sessions, free text, audio and device IDs.
-- The API must filter teacher_account_id using the authenticated teacher principal.
CREATE VIEW teaching_progress AS
SELECT t.account_id AS teacher_account_id, a.class_id, a.enrollment_id,
       a.task_id, a.revision, a.id AS assignment_id, a.status
FROM assignments a
JOIN tasks task ON task.id=a.task_id AND task.cancelled_at IS NULL
JOIN teaching t ON t.class_id=a.class_id AND t.ended_at IS NULL
JOIN accounts u ON u.id=t.account_id AND u.disabled_at IS NULL
JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
WHERE a.status <> 'cancelled' AND (g.expires_at IS NULL OR g.expires_at>now());

-- Cursor order is serialized per recipient, not a global sequence allocated before commit.
CREATE TABLE sync_heads (
    scope_id text PRIMARY KEY,
    last_cursor bigint NOT NULL DEFAULT 0 CHECK (last_cursor >= 0)
);
CREATE TABLE changes (
    scope_id text NOT NULL REFERENCES sync_heads,
    cursor_value bigint NOT NULL CHECK (cursor_value > 0),
    kind text NOT NULL,
    resource_id text NOT NULL,
    operation text NOT NULL CHECK (operation IN ('upsert','revoke')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(scope_id,cursor_value)
);
CREATE TABLE notification_outbox (
    id text PRIMARY KEY,
    scope_id text NOT NULL,
    cursor_value bigint NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    next_try_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    FOREIGN KEY(scope_id,cursor_value) REFERENCES changes(scope_id,cursor_value)
);
CREATE INDEX pending_notifications ON notification_outbox(next_try_at) WHERE sent_at IS NULL;
COMMIT;
