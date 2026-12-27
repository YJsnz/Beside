-- PostgreSQL / Beside PAIR-01 pairing completion mapping.
--
-- One consumed pairing challenge maps to the single device binding and device
-- credential created by device confirmation.  The completion row is the
-- idempotency anchor for retries after a lost response: the same challenge and
-- private confirmation token return the same binding and credential instead
-- of creating another one.  Raw tokens and confirmation secrets are never
-- stored here.
BEGIN;

CREATE TABLE pairing_confirmations (
    challenge_id text PRIMARY KEY
        CHECK (btrim(challenge_id) <> '')
        REFERENCES pairing_challenges(id),
    binding_id text NOT NULL UNIQUE
        CHECK (btrim(binding_id) <> '')
        REFERENCES device_bindings(id),
    credential_id text NOT NULL UNIQUE
        CHECK (btrim(credential_id) <> '')
        REFERENCES device_credentials(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX pairing_confirmations_binding
    ON pairing_confirmations(binding_id);
CREATE INDEX pairing_confirmations_credential
    ON pairing_confirmations(credential_id);

COMMIT;
