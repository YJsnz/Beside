-- PostgreSQL / Beside PLAN-01 idempotent family plan creation requests.
--
-- A plan creation request is uniquely keyed by the authenticated account and
-- caller supplied idempotency key.  Its request fingerprint captures the
-- canonical request content so repeating the same request returns the
-- original family plan while reusing the key with different content can be
-- rejected.  Every request points at an immutable family plan row.
BEGIN;

CREATE TABLE family_plan_requests (
    account_id text NOT NULL
        CHECK (btrim(account_id) <> ''),
    idempotency_key text NOT NULL
        CHECK (btrim(idempotency_key) <> ''),
    request_fingerprint text NOT NULL
        CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    family_plan_id text NOT NULL
        CHECK (btrim(family_plan_id) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, idempotency_key),
    CONSTRAINT family_plan_requests_account_fkey
        FOREIGN KEY (account_id)
        REFERENCES accounts(id),
    CONSTRAINT family_plan_requests_plan_fkey
        FOREIGN KEY (family_plan_id)
        REFERENCES family_plans(id)
);

CREATE INDEX family_plan_requests_plan
    ON family_plan_requests(family_plan_id);

COMMIT;
