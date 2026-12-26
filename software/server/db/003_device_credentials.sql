-- PostgreSQL / Beside SYNC-08 device credentials.
-- Raw credentials are never persisted: only their SHA-256 digest is stored.
BEGIN;
CREATE TABLE device_credentials (
    id text PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices,
    binding_id text NOT NULL REFERENCES device_bindings,
    token_digest text NOT NULL UNIQUE,
    issued_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);
CREATE INDEX device_credentials_binding ON device_credentials(binding_id);
CREATE INDEX device_credentials_device ON device_credentials(device_id);
COMMIT;
