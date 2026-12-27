-- PostgreSQL / Beside FAM-05 server-side time-limited pairing challenges.
--
-- Factory credentials are trusted provisioning artifacts for devices that do
-- not yet have a binding.  Raw factory tokens are never persisted: only their
-- SHA-256 digest is stored, and a credential can be revoked.  devices.bootstrap_ref
-- is a public identifier and is deliberately not used as an authentication secret.
--
-- Pairing challenges never store the short code or the private confirmation
-- token in clear text.  code_digest is a keyed HMAC-SHA256 digest bound to the
-- challenge id using the server environment key; confirmation_token_digest is
-- the SHA-256 digest of a separate high-entropy token returned to the device
-- once.  A claim only records claimed_by for FAM-06 local confirmation; it does
-- not create a device binding and does not mark the challenge consumed.
BEGIN;

CREATE TABLE device_factory_credentials (
    id text PRIMARY KEY CHECK (btrim(id) <> ''),
    device_id text NOT NULL REFERENCES devices(id),
    token_digest text NOT NULL UNIQUE
        CHECK (token_digest ~ '^[0-9a-f]{64}$'),
    issued_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz,
    revoked_at timestamptz,
    CHECK (revoked_at IS NULL OR revoked_at >= issued_at)
);
CREATE INDEX device_factory_credentials_device
    ON device_factory_credentials(device_id);
CREATE INDEX device_factory_credentials_active
    ON device_factory_credentials(device_id)
    WHERE revoked_at IS NULL;

-- The temporary default only lets this migration apply to a database that
-- already has legacy challenge rows; it is dropped immediately and never used
-- by the service.
ALTER TABLE pairing_challenges
    ADD COLUMN confirmation_token_digest text NOT NULL
        DEFAULT '0000000000000000000000000000000000000000000000000000000000000000',
    ADD COLUMN created_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN invalidated_at timestamptz;

ALTER TABLE pairing_challenges
    ALTER COLUMN confirmation_token_digest DROP DEFAULT;

ALTER TABLE pairing_challenges
    ADD CONSTRAINT pairing_challenges_code_digest_format
        CHECK (code_digest ~ '^[0-9a-f]{64}$'),
    ADD CONSTRAINT pairing_challenges_confirmation_digest_format
        CHECK (confirmation_token_digest ~ '^[0-9a-f]{64}$');

-- At most one live (not invalidated, not consumed) challenge exists per device.
-- Reissuing a challenge invalidates the prior live row in the same transaction.
CREATE UNIQUE INDEX one_live_pairing_challenge_per_device
    ON pairing_challenges(device_id)
    WHERE invalidated_at IS NULL AND consumed_at IS NULL;

CREATE INDEX pairing_challenges_device_created
    ON pairing_challenges(device_id, created_at DESC);

COMMIT;
