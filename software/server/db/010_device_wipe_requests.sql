-- PostgreSQL / Beside PAIR-04 durable device wipe requests.
--
-- Each ended binding that requires device wipe has one durable request row.
-- The request identity is immutable, a confirmed request is terminal, and at
-- most one unconfirmed request may exist per device.  The composite foreign key
-- ties the request to the exact binding/device pair.
BEGIN;

ALTER TABLE device_bindings
    ADD CONSTRAINT device_bindings_id_device_id_unique
        UNIQUE (id, device_id);

CREATE TABLE device_wipe_requests (
    binding_id text PRIMARY KEY
        CHECK (btrim(binding_id) <> ''),
    device_id text NOT NULL
        REFERENCES devices(id)
        CHECK (btrim(device_id) <> ''),
    requested_at timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz,
    CONSTRAINT device_wipe_requests_binding_device_fkey
        FOREIGN KEY (binding_id, device_id)
        REFERENCES device_bindings(id, device_id),
    CONSTRAINT device_wipe_requests_confirmed_after_requested
        CHECK (confirmed_at IS NULL OR confirmed_at >= requested_at)
);

-- At most one pending (unconfirmed) wipe request exists for a device.  A
-- confirmed request stays historical and never blocks a later wipe request.
CREATE UNIQUE INDEX one_pending_wipe_request_per_device
    ON device_wipe_requests(device_id)
    WHERE confirmed_at IS NULL;

CREATE INDEX device_wipe_requests_device
    ON device_wipe_requests(device_id, requested_at DESC);

-- Request identity is immutable, confirmed rows are terminal, and history is
-- never deleted.
CREATE FUNCTION prevent_device_wipe_request_mutation()
RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'device wipe request cannot be deleted'
            USING ERRCODE = '23514';
    END IF;

    IF OLD.confirmed_at IS NOT NULL THEN
        RAISE EXCEPTION 'confirmed device wipe request is terminal'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.binding_id IS DISTINCT FROM OLD.binding_id
       OR NEW.device_id IS DISTINCT FROM OLD.device_id
       OR NEW.requested_at IS DISTINCT FROM OLD.requested_at THEN
        RAISE EXCEPTION 'device wipe request identity is immutable'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END $$;

CREATE TRIGGER device_wipe_request_no_mutation
    BEFORE UPDATE OR DELETE ON device_wipe_requests
    FOR EACH ROW EXECUTE FUNCTION prevent_device_wipe_request_mutation();

-- Backfill existing wipe_pending devices.  Only a device with no active
-- binding and exactly one latest ended binding (by ended_at) is unambiguous.
-- Any wipe_pending device with missing or ambiguous history fails the entire
-- migration closed.  Devices in other states are deliberately untouched.
DO $$
DECLARE
    pending_device record;
    active_count bigint;
    ended_count bigint;
    latest_ended_at timestamptz;
    latest_count bigint;
    latest_binding_id text;
BEGIN
    FOR pending_device IN
        SELECT id
        FROM devices
        WHERE state = 'wipe_pending'
        ORDER BY id
    LOOP
        SELECT count(*)
          INTO active_count
          FROM device_bindings
         WHERE device_id = pending_device.id
           AND ended_at IS NULL;
        IF active_count > 0 THEN
            RAISE EXCEPTION
                'wipe_pending device % has an active binding',
                pending_device.id
                USING ERRCODE = '23514';
        END IF;

        SELECT count(*), max(ended_at)
          INTO ended_count, latest_ended_at
          FROM device_bindings
         WHERE device_id = pending_device.id
           AND ended_at IS NOT NULL;
        IF ended_count = 0 OR latest_ended_at IS NULL THEN
            RAISE EXCEPTION
                'wipe_pending device % has no ended binding history',
                pending_device.id
                USING ERRCODE = '23514';
        END IF;

        SELECT count(*)
          INTO latest_count
          FROM device_bindings
         WHERE device_id = pending_device.id
           AND ended_at = latest_ended_at;
        IF latest_count <> 1 THEN
            RAISE EXCEPTION
                'wipe_pending device % has ambiguous latest ended binding',
                pending_device.id
                USING ERRCODE = '23514';
        END IF;

        SELECT id
          INTO latest_binding_id
          FROM device_bindings
         WHERE device_id = pending_device.id
           AND ended_at = latest_ended_at;

        INSERT INTO device_wipe_requests
            (binding_id, device_id, requested_at, confirmed_at)
        VALUES
            (latest_binding_id, pending_device.id, latest_ended_at, NULL);
    END LOOP;
END $$;

COMMIT;
