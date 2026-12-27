-- PostgreSQL / Beside Q-01 trusted question persistence and teacher-consent routing.
--
-- A question request is an immutable child-authored text question bound to the
-- exact active device/profile/child/family/pack/segment context and optional
-- authorized assignment.  The (device_id, source_event_id) pair is the durable
-- idempotency key.  No audio is stored here.
--
-- Teacher routing is a separate, immutable delivery row.  It is created at
-- intake time only for an assignment question that has a currently active
-- 'question_text' class grant given by an active guardian of the child in the
-- child's family.  The delivery persists the exact grant/enrollment/class
-- identity with composite foreign keys and a purpose constraint.  Revoking a
-- grant never deletes or changes the original question or delivery rows; future
-- readers must recheck the current class grant (and the current active guardian
-- relationship) rather than treating the delivery row as standing consent.
BEGIN;

-- The composite grant foreign key below needs the complete immutable grant
-- scope to be uniquely addressable.  The primary key already guarantees
-- uniqueness of id; declaring the composite key lets PostgreSQL enforce that
-- the delivery's enrollment, child, class and purpose all match the grant.
ALTER TABLE class_grants
    ADD CONSTRAINT class_grants_id_scope_purpose_unique
        UNIQUE (id, enrollment_id, child_id, class_id, purpose);

CREATE TABLE question_requests (
    id text PRIMARY KEY
        CHECK (btrim(id) <> ''),
    device_id text NOT NULL
        REFERENCES devices(id),
    source_event_id text NOT NULL
        CHECK (
            btrim(source_event_id) <> ''
            AND char_length(source_event_id) <= 128
        ),
    profile_id text NOT NULL
        CHECK (btrim(profile_id) <> ''),
    child_id text NOT NULL
        CHECK (btrim(child_id) <> ''),
    family_id text NOT NULL
        CHECK (btrim(family_id) <> ''),
    pack_id text NOT NULL
        REFERENCES story_packs(id),
    segment_id text NOT NULL
        CHECK (btrim(segment_id) <> ''),
    assignment_id text,
    question_text text NOT NULL
        CHECK (
            btrim(question_text) <> ''
            AND char_length(question_text) <= 500
        ),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT question_requests_device_event_unique
        UNIQUE (device_id, source_event_id),
    CONSTRAINT question_requests_question_scope_unique
        UNIQUE (id, child_id, family_id, pack_id),
    CONSTRAINT question_requests_profile_child_fkey
        FOREIGN KEY (profile_id, child_id)
        REFERENCES device_profiles(id, child_id),
    CONSTRAINT question_requests_child_family_fkey
        FOREIGN KEY (child_id, family_id)
        REFERENCES children(id, family_id),
    CONSTRAINT question_requests_assignment_fkey
        FOREIGN KEY (assignment_id, child_id, pack_id)
        REFERENCES assignments(id, child_id, pack_id)
);

CREATE INDEX question_requests_family_child
    ON question_requests(family_id, child_id, created_at DESC);
CREATE INDEX question_requests_assignment
    ON question_requests(assignment_id)
    WHERE assignment_id IS NOT NULL;

CREATE TABLE question_teacher_deliveries (
    id text PRIMARY KEY
        CHECK (btrim(id) <> ''),
    question_id text NOT NULL
        CHECK (btrim(question_id) <> ''),
    child_id text NOT NULL
        CHECK (btrim(child_id) <> ''),
    family_id text NOT NULL
        CHECK (btrim(family_id) <> ''),
    pack_id text NOT NULL,
    grant_id text NOT NULL
        CHECK (btrim(grant_id) <> ''),
    enrollment_id text NOT NULL
        CHECK (btrim(enrollment_id) <> ''),
    class_id text NOT NULL
        CHECK (btrim(class_id) <> ''),
    purpose text NOT NULL DEFAULT 'question_text'
        CHECK (purpose = 'question_text'),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT question_teacher_deliveries_one_per_question
        UNIQUE (question_id),
    CONSTRAINT question_teacher_deliveries_question_scope_fkey
        FOREIGN KEY (question_id, child_id, family_id, pack_id)
        REFERENCES question_requests(id, child_id, family_id, pack_id),
    CONSTRAINT question_teacher_deliveries_enrollment_fkey
        FOREIGN KEY (enrollment_id, child_id, class_id)
        REFERENCES enrollments(id, child_id, class_id),
    CONSTRAINT question_teacher_deliveries_grant_fkey
        FOREIGN KEY (grant_id, enrollment_id, child_id, class_id, purpose)
        REFERENCES class_grants(id, enrollment_id, child_id, class_id, purpose)
);

CREATE INDEX question_teacher_deliveries_grant
    ON question_teacher_deliveries(grant_id);
CREATE INDEX question_teacher_deliveries_family_child
    ON question_teacher_deliveries(family_id, child_id, created_at DESC);

-- Both question rows and teacher delivery rows are immutable history.  Consent
-- changes live only on the separately referenced class grant; they must never
-- rewrite or remove what was originally recorded.
CREATE FUNCTION prevent_question_request_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'question requests are immutable and cannot be changed or deleted'
        USING ERRCODE = '23514';
END $$;

CREATE TRIGGER question_request_no_mutation
    BEFORE UPDATE OR DELETE ON question_requests
    FOR EACH ROW EXECUTE FUNCTION prevent_question_request_mutation();

CREATE FUNCTION prevent_question_teacher_delivery_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'question teacher deliveries are immutable and cannot be changed or deleted'
        USING ERRCODE = '23514';
END $$;

CREATE TRIGGER question_teacher_delivery_no_mutation
    BEFORE UPDATE OR DELETE ON question_teacher_deliveries
    FOR EACH ROW EXECUTE FUNCTION prevent_question_teacher_delivery_mutation();

COMMIT;
