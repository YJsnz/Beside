BEGIN;
ALTER TABLE parent_assistant_turns ADD COLUMN cancelled_at timestamptz;
CREATE TABLE parent_assistant_cancellations (
    session_id text NOT NULL REFERENCES parent_assistant_sessions(id),
    request_id text NOT NULL,
    cancelled_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(session_id,request_id)
);
COMMIT;
