-- PostgreSQL / Beside FAM-02 family creation and guardian removal.
--
-- Family creation is idempotent per (account, Idempotency-Key): the request
-- row records the canonical request fingerprint and the IDs created by the
-- first successful request.  Foreign keys are deferred so the idempotency
-- claim can be inserted before the family rows in the same transaction while
-- still guaranteeing that committed claims always point at existing rows.
-- A child must always retain at least one effective guardian (an active family
-- member with a guardian child_access row).
BEGIN;

CREATE TABLE family_creation_requests (
    account_id text NOT NULL REFERENCES accounts(id),
    idempotency_key text NOT NULL
        CHECK (char_length(idempotency_key) BETWEEN 1 AND 200),
    request_fingerprint text NOT NULL
        CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    family_id text NOT NULL,
    member_id text NOT NULL,
    child_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, idempotency_key),
    UNIQUE (family_id),
    UNIQUE (member_id),
    UNIQUE (child_id),
    CONSTRAINT family_creation_request_family_fk
        FOREIGN KEY (family_id) REFERENCES families(id)
        DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT family_creation_request_member_fk
        FOREIGN KEY (member_id, family_id)
        REFERENCES family_members(id, family_id)
        DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT family_creation_request_child_fk
        FOREIGN KEY (child_id, family_id)
        REFERENCES children(id, family_id)
        DEFERRABLE INITIALLY DEFERRED
);

CREATE INDEX child_access_child
    ON child_access(child_id, family_id);

-- Defense in depth for the API invariant: removing an effective guardian
-- relation for an active member is rejected when no other active guardian
-- remains for that child in that family.  Every path that can remove an
-- effective guardian (DELETE, role downgrade to companion, or ending the
-- family member) locks the related child rows in ascending id order before
-- checking the remaining effective guardians.  The stable lock order serializes
-- concurrent callers, including callers that bypass the API transaction, and
-- avoids deadlocks between operations touching overlapping children.  Any
-- raised error aborts and rolls back the whole statement transactionally.
CREATE FUNCTION prevent_last_guardian_removal() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_remaining integer;
BEGIN
    IF OLD.role <> 'guardian' THEN
        RETURN OLD;
    END IF;

    -- Lock every child guarded by this member in ascending id order, matching
    -- the role-downgrade and member-end triggers so concurrent removals on
    -- overlapping children always share one lock order.
    PERFORM 1
      FROM children AS c
     WHERE c.family_id = OLD.family_id
       AND c.id IN (
           SELECT ca.child_id
             FROM child_access AS ca
            WHERE ca.member_id = OLD.member_id
              AND ca.family_id = OLD.family_id
              AND ca.role = 'guardian'
       )
     ORDER BY c.id
     FOR UPDATE;

    PERFORM 1
      FROM children
     WHERE id = OLD.child_id
       AND family_id = OLD.family_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RETURN OLD;
    END IF;

    PERFORM 1
      FROM family_members
     WHERE id = OLD.member_id
       AND family_id = OLD.family_id
       AND ended_at IS NULL;
    IF NOT FOUND THEN
        -- The member is already inactive, so this stale relation is not an
        -- effective guardian relationship.
        RETURN OLD;
    END IF;

    SELECT count(*)
      INTO v_remaining
      FROM child_access AS ca
      JOIN family_members AS fm
        ON fm.id = ca.member_id
       AND fm.family_id = ca.family_id
     WHERE ca.child_id = OLD.child_id
       AND ca.family_id = OLD.family_id
       AND ca.role = 'guardian'
       AND fm.ended_at IS NULL
       AND ca.member_id <> OLD.member_id;

    IF v_remaining < 1 THEN
        RAISE EXCEPTION 'last effective guardian cannot be removed'
            USING ERRCODE = '23514';
    END IF;

    RETURN OLD;
END $$;

CREATE TRIGGER child_access_keeps_last_guardian
    BEFORE DELETE ON child_access
    FOR EACH ROW EXECUTE FUNCTION prevent_last_guardian_removal();

-- Downgrading a guardian to companion removes an effective guardian just like
-- deleting the row.  Lock all children currently guarded by this member in
-- ascending child_id order so concurrent downgrade/end/removal paths share one
-- lock order before checking the affected child.
CREATE FUNCTION prevent_last_guardian_downgrade() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_remaining integer;
BEGIN
    IF OLD.role <> 'guardian'
       OR NEW.role IS NOT DISTINCT FROM 'guardian' THEN
        RETURN NEW;
    END IF;

    PERFORM 1
      FROM children AS c
     WHERE c.family_id = OLD.family_id
       AND c.id IN (
           SELECT ca.child_id
             FROM child_access AS ca
            WHERE ca.member_id = OLD.member_id
              AND ca.family_id = OLD.family_id
              AND ca.role = 'guardian'
       )
     ORDER BY c.id
     FOR UPDATE;

    PERFORM 1
      FROM family_members
     WHERE id = OLD.member_id
       AND family_id = OLD.family_id
       AND ended_at IS NULL;
    IF NOT FOUND THEN
        -- The member is already inactive, so this stale relation is not an
        -- effective guardian relationship.
        RETURN NEW;
    END IF;

    SELECT count(*)
      INTO v_remaining
      FROM child_access AS ca
      JOIN family_members AS fm
        ON fm.id = ca.member_id
       AND fm.family_id = ca.family_id
     WHERE ca.child_id = OLD.child_id
       AND ca.family_id = OLD.family_id
       AND ca.role = 'guardian'
       AND fm.ended_at IS NULL
       AND ca.member_id <> OLD.member_id;

    IF v_remaining < 1 THEN
        RAISE EXCEPTION 'last effective guardian cannot be downgraded'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER child_access_keeps_last_guardian_on_downgrade
    BEFORE UPDATE OF role ON child_access
    FOR EACH ROW EXECUTE FUNCTION prevent_last_guardian_downgrade();

-- Ending an active family member removes every effective guardian relation
-- that member held.  Lock all related children in ascending child_id order
-- before evaluating any child so multi-child endings serialize consistently
-- with concurrent guardian removal/downgrade and fully roll back on failure.
CREATE FUNCTION prevent_last_guardian_member_end() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_child_id text;
    v_remaining integer;
BEGIN
    IF OLD.ended_at IS NOT NULL OR NEW.ended_at IS NULL THEN
        RETURN NEW;
    END IF;

    PERFORM 1
      FROM children AS c
     WHERE c.family_id = OLD.family_id
       AND c.id IN (
           SELECT ca.child_id
             FROM child_access AS ca
            WHERE ca.member_id = OLD.id
              AND ca.family_id = OLD.family_id
              AND ca.role = 'guardian'
       )
     ORDER BY c.id
     FOR UPDATE;

    FOR v_child_id IN
        SELECT ca.child_id
          FROM child_access AS ca
         WHERE ca.member_id = OLD.id
           AND ca.family_id = OLD.family_id
           AND ca.role = 'guardian'
         ORDER BY ca.child_id
    LOOP
        SELECT count(*)
          INTO v_remaining
          FROM child_access AS ca
          JOIN family_members AS fm
            ON fm.id = ca.member_id
           AND fm.family_id = ca.family_id
         WHERE ca.child_id = v_child_id
           AND ca.family_id = OLD.family_id
           AND ca.role = 'guardian'
           AND fm.ended_at IS NULL
           AND ca.member_id <> OLD.id;

        IF v_remaining < 1 THEN
            RAISE EXCEPTION 'last effective guardian member cannot be ended'
                USING ERRCODE = '23514';
        END IF;
    END LOOP;

    RETURN NEW;
END $$;

CREATE TRIGGER family_member_keeps_last_guardian
    BEFORE UPDATE OF ended_at ON family_members
    FOR EACH ROW EXECUTE FUNCTION prevent_last_guardian_member_end();

-- Identity columns are immutable.  Without these guards a direct UPDATE could
-- move an existing child_access authorization to another child, member or
-- family, or reassign a family member to another account, family or id.  Role
-- and ended_at updates remain allowed and stay subject to the guardian guards
-- above.
CREATE FUNCTION prevent_child_access_identity_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.child_id IS DISTINCT FROM OLD.child_id
       OR NEW.member_id IS DISTINCT FROM OLD.member_id
       OR NEW.family_id IS DISTINCT FROM OLD.family_id THEN
        RAISE EXCEPTION 'child_access identity columns cannot be changed'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER child_access_identity_immutable
    BEFORE UPDATE OF child_id, member_id, family_id ON child_access
    FOR EACH ROW EXECUTE FUNCTION prevent_child_access_identity_change();

CREATE FUNCTION prevent_family_member_identity_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.family_id IS DISTINCT FROM OLD.family_id
       OR NEW.account_id IS DISTINCT FROM OLD.account_id THEN
        RAISE EXCEPTION 'family_members identity columns cannot be changed'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER family_member_identity_immutable
    BEFORE UPDATE OF id, family_id, account_id ON family_members
    FOR EACH ROW EXECUTE FUNCTION prevent_family_member_identity_change();

COMMIT;
