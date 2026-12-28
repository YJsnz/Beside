-- Private parent assistant conversations, separate from reading facts.
BEGIN;
CREATE TABLE parent_assistant_sessions (
    id text PRIMARY KEY,
    family_id text NOT NULL,
    member_id text NOT NULL,
    child_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (member_id,family_id) REFERENCES family_members(id,family_id),
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id)
);
CREATE INDEX parent_assistant_scope ON parent_assistant_sessions(member_id,child_id,created_at DESC);
CREATE TABLE parent_assistant_turns (
    session_id text NOT NULL REFERENCES parent_assistant_sessions(id),
    sequence integer NOT NULL CHECK (sequence > 0),
    speaker text NOT NULL CHECK (speaker IN ('user','assistant')),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 4000),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(session_id,sequence)
);
COMMIT;
