BEGIN;
ALTER TABLE deliveries ADD COLUMN ready_at timestamptz;
CREATE TABLE device_sync_snapshots (
    binding_id text NOT NULL REFERENCES device_bindings(id),
    cursor_value text NOT NULL,
    issued_at timestamptz NOT NULL DEFAULT now(),
    acknowledged_at timestamptz,
    PRIMARY KEY (binding_id,cursor_value)
);
COMMIT;
