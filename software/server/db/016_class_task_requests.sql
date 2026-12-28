BEGIN;
CREATE TABLE class_task_requests (
    account_id text NOT NULL REFERENCES accounts(id),
    request_key text NOT NULL CHECK (char_length(request_key) BETWEEN 1 AND 100),
    fingerprint text NOT NULL CHECK (char_length(fingerprint) = 64),
    task_id text NOT NULL UNIQUE REFERENCES tasks(id),
    PRIMARY KEY (account_id, request_key)
);
COMMIT;
