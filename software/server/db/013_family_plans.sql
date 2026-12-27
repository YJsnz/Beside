-- PostgreSQL / Beside P01-01 family plan data foundation.
--
-- Family plans are family-owned and completely independent of classrooms,
-- teaching, enrollments and class grants.  The base plan pins its family,
-- child and creator family member with composite foreign keys so a member from
-- another family cannot create or own a plan in this family.  A plan revision
-- pins the story pack, inclusive date range and JSON-object rules.  Revisions
-- are immutable history: they can be inserted but never updated or deleted.
--
-- Deliveries are deduplicated per plan revision and device profile and carry
-- the exact child and pack of that revision.  Only an effective (active) device
-- profile may receive a delivery.  Cancelling is represented by persisted
-- status/history rather than by deleting rows; a cancelled plan cannot be
-- restored and cannot receive new deliveries.
BEGIN;

CREATE TABLE family_plans (
    id text PRIMARY KEY
        CHECK (btrim(id) <> ''),
    family_id text NOT NULL
        CHECK (btrim(family_id) <> ''),
    child_id text NOT NULL
        CHECK (btrim(child_id) <> ''),
    created_by_member_id text NOT NULL
        CHECK (btrim(created_by_member_id) <> ''),
    status text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'cancelled')),
    created_at timestamptz NOT NULL DEFAULT now(),
    cancelled_at timestamptz,
    CONSTRAINT family_plans_id_family_unique
        UNIQUE (id, family_id),
    CONSTRAINT family_plans_id_family_child_unique
        UNIQUE (id, family_id, child_id),
    CONSTRAINT family_plans_family_fkey
        FOREIGN KEY (family_id)
        REFERENCES families(id),
    CONSTRAINT family_plans_child_family_fkey
        FOREIGN KEY (child_id, family_id)
        REFERENCES children(id, family_id),
    CONSTRAINT family_plans_created_by_member_fkey
        FOREIGN KEY (created_by_member_id, family_id)
        REFERENCES family_members(id, family_id),
    CONSTRAINT family_plans_status_cancelled_check
        CHECK (
            (status = 'active' AND cancelled_at IS NULL)
            OR (status = 'cancelled' AND cancelled_at IS NOT NULL)
        )
);

-- Identity and creator columns cannot be moved after creation.  Cancellation
-- is one-way and preserves the original cancelled_at timestamp.
CREATE FUNCTION enforce_family_plan_lifecycle() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'family plans cannot be deleted; cancel the plan instead'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.family_id IS DISTINCT FROM OLD.family_id
           OR NEW.child_id IS DISTINCT FROM OLD.child_id
           OR NEW.created_by_member_id IS DISTINCT FROM OLD.created_by_member_id
           OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'family plan identity and creator cannot be changed'
                USING ERRCODE = '23514';
        END IF;

        IF OLD.status = 'cancelled' THEN
            IF NEW.status IS DISTINCT FROM OLD.status
               OR NEW.cancelled_at IS DISTINCT FROM OLD.cancelled_at THEN
                RAISE EXCEPTION 'cancelled family plan cannot be restored or changed'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END IF;
    END IF;

    IF NEW.status = 'cancelled' OR NEW.cancelled_at IS NOT NULL THEN
        NEW.status := 'cancelled';
        IF NEW.cancelled_at IS NULL THEN
            NEW.cancelled_at := now();
        END IF;
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER family_plan_lifecycle
    BEFORE INSERT OR UPDATE OR DELETE ON family_plans
    FOR EACH ROW EXECUTE FUNCTION enforce_family_plan_lifecycle();

CREATE TABLE family_plan_revisions (
    family_plan_id text NOT NULL
        CHECK (btrim(family_plan_id) <> ''),
    revision integer NOT NULL
        CHECK (revision > 0),
    family_id text NOT NULL
        CHECK (btrim(family_id) <> ''),
    child_id text NOT NULL
        CHECK (btrim(child_id) <> ''),
    pack_id text NOT NULL
        CHECK (btrim(pack_id) <> ''),
    start_date date NOT NULL,
    end_date date NOT NULL,
    rules jsonb NOT NULL
        CHECK (jsonb_typeof(rules) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (family_plan_id, revision),
    CONSTRAINT family_plan_revisions_plan_scope_unique
        UNIQUE (family_plan_id, revision, child_id, pack_id),
    CONSTRAINT family_plan_revisions_plan_family_scope_unique
        UNIQUE (family_plan_id, revision, family_id, child_id, pack_id),
    CONSTRAINT family_plan_revisions_plan_fkey
        FOREIGN KEY (family_plan_id, family_id, child_id)
        REFERENCES family_plans(id, family_id, child_id),
    CONSTRAINT family_plan_revisions_child_family_fkey
        FOREIGN KEY (child_id, family_id)
        REFERENCES children(id, family_id),
    CONSTRAINT family_plan_revisions_pack_fkey
        FOREIGN KEY (pack_id)
        REFERENCES story_packs(id),
    CONSTRAINT family_plan_revisions_date_range_check
        CHECK (end_date >= start_date)
);

-- Revisions normally carry their plan's family and child, and callers may rely
-- on the plan-derived values when those scope columns are omitted.  Supplied
-- values are never overwritten, so mismatched family/child values are still
-- rejected by the composite foreign keys above.
CREATE FUNCTION prepare_family_plan_revision() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_family_id text;
    v_child_id text;
BEGIN
    IF NEW.family_id IS NULL OR NEW.child_id IS NULL THEN
        SELECT p.family_id, p.child_id
          INTO v_family_id, v_child_id
          FROM family_plans AS p
         WHERE p.id = NEW.family_plan_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'family plan does not exist'
                USING ERRCODE = '23503';
        END IF;
        IF NEW.family_id IS NULL THEN
            NEW.family_id := v_family_id;
        END IF;
        IF NEW.child_id IS NULL THEN
            NEW.child_id := v_child_id;
        END IF;
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER family_plan_revision_prepare
    BEFORE INSERT ON family_plan_revisions
    FOR EACH ROW EXECUTE FUNCTION prepare_family_plan_revision();

CREATE FUNCTION prevent_family_plan_revision_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'family plan revisions are immutable and cannot be changed or deleted'
        USING ERRCODE = '23514';
END $$;

CREATE TRIGGER family_plan_revision_no_mutation
    BEFORE UPDATE OR DELETE ON family_plan_revisions
    FOR EACH ROW EXECUTE FUNCTION prevent_family_plan_revision_mutation();

CREATE TABLE family_plan_deliveries (
    id text PRIMARY KEY
        CHECK (btrim(id) <> ''),
    family_plan_id text NOT NULL
        CHECK (btrim(family_plan_id) <> ''),
    revision integer NOT NULL
        CHECK (revision > 0),
    family_id text NOT NULL
        CHECK (btrim(family_id) <> ''),
    profile_id text NOT NULL
        CHECK (btrim(profile_id) <> ''),
    child_id text NOT NULL
        CHECK (btrim(child_id) <> ''),
    pack_id text NOT NULL
        CHECK (btrim(pack_id) <> ''),
    status text NOT NULL
        CHECK (status IN (
            'queued', 'received', 'downloading', 'ready', 'failed', 'cancelled'
        )),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT family_plan_deliveries_revision_profile_unique
        UNIQUE (family_plan_id, revision, profile_id),
    CONSTRAINT family_plan_deliveries_revision_scope_fkey
        FOREIGN KEY (family_plan_id, revision, child_id, pack_id)
        REFERENCES family_plan_revisions(
            family_plan_id, revision, child_id, pack_id
        ),
    CONSTRAINT family_plan_deliveries_revision_family_fkey
        FOREIGN KEY (family_plan_id, revision, family_id, child_id, pack_id)
        REFERENCES family_plan_revisions(
            family_plan_id, revision, family_id, child_id, pack_id
        ),
    CONSTRAINT family_plan_deliveries_profile_child_fkey
        FOREIGN KEY (profile_id, child_id)
        REFERENCES device_profiles(id, child_id)
);

-- A delivery is addressed by (plan revision, active profile).  Derived
-- family/child/pack values are filled before constraints are checked;
-- explicitly supplied mismatched values are left intact so the composite
-- foreign keys reject them.  Cancelling a delivery is terminal, and a
-- cancelled plan cannot receive new deliveries.
CREATE FUNCTION prepare_family_plan_delivery() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_plan_status text;
    v_family_id text;
    v_child_id text;
    v_pack_id text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'family plan deliveries cannot be deleted'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.family_plan_id IS DISTINCT FROM OLD.family_plan_id
           OR NEW.revision IS DISTINCT FROM OLD.revision
           OR NEW.family_id IS DISTINCT FROM OLD.family_id
           OR NEW.profile_id IS DISTINCT FROM OLD.profile_id
           OR NEW.child_id IS DISTINCT FROM OLD.child_id
           OR NEW.pack_id IS DISTINCT FROM OLD.pack_id
           OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'family plan delivery identity cannot be changed'
                USING ERRCODE = '23514';
        END IF;
        IF OLD.status = 'cancelled' THEN
            RAISE EXCEPTION 'cancelled family plan delivery cannot be restored or changed'
                USING ERRCODE = '23514';
        END IF;
        NEW.updated_at := now();
        RETURN NEW;
    END IF;

    SELECT p.status
      INTO v_plan_status
      FROM family_plans AS p
     WHERE p.id = NEW.family_plan_id
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'family plan does not exist'
            USING ERRCODE = '23503';
    END IF;
    IF v_plan_status = 'cancelled' THEN
        RAISE EXCEPTION 'cancelled family plan cannot receive new deliveries'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.family_id IS NULL OR NEW.child_id IS NULL OR NEW.pack_id IS NULL THEN
        SELECT r.family_id, r.child_id, r.pack_id
          INTO v_family_id, v_child_id, v_pack_id
          FROM family_plan_revisions AS r
         WHERE r.family_plan_id = NEW.family_plan_id
           AND r.revision = NEW.revision;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'family plan revision does not exist'
                USING ERRCODE = '23503';
        END IF;
        IF NEW.family_id IS NULL THEN
            NEW.family_id := v_family_id;
        END IF;
        IF NEW.child_id IS NULL THEN
            NEW.child_id := v_child_id;
        END IF;
        IF NEW.pack_id IS NULL THEN
            NEW.pack_id := v_pack_id;
        END IF;
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER family_plan_delivery_prepare
    BEFORE INSERT OR UPDATE OR DELETE ON family_plan_deliveries
    FOR EACH ROW EXECUTE FUNCTION prepare_family_plan_delivery();

-- Reuse the existing active-profile guard so each delivery targets an
-- effective profile of an active binding on a ready device.
CREATE TRIGGER family_plan_delivery_profile
    BEFORE INSERT ON family_plan_deliveries
    FOR EACH ROW EXECUTE FUNCTION require_active_device_profile();

ALTER TABLE reading_sessions
    ADD COLUMN family_plan_id text,
    ADD COLUMN family_plan_revision integer;

ALTER TABLE reading_sessions
    ADD CONSTRAINT reading_sessions_family_plan_pair_check
        CHECK ((family_plan_id IS NULL) = (family_plan_revision IS NULL)),
    ADD CONSTRAINT reading_sessions_single_source_check
        CHECK (assignment_id IS NULL OR family_plan_id IS NULL),
    ADD CONSTRAINT reading_sessions_family_plan_revision_fkey
        FOREIGN KEY (family_plan_id, family_plan_revision, child_id, pack_id)
        REFERENCES family_plan_revisions(
            family_plan_id, revision, child_id, pack_id
        );

CREATE INDEX reading_sessions_family_plan
    ON reading_sessions(family_plan_id, family_plan_revision)
    WHERE family_plan_id IS NOT NULL;

COMMIT;
