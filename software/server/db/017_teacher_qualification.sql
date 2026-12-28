BEGIN;
-- Provisioned by trusted operations after verifying teaching eligibility.
CREATE TABLE teacher_qualifications (
    account_id text PRIMARY KEY REFERENCES accounts(id),
    verified_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);
COMMIT;
