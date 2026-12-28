-- Messages are immutable. Read positions belong to each participant independently.
BEGIN;
CREATE TABLE discussion_messages (
    discussion_id text NOT NULL REFERENCES family_discussions(id),
    sequence bigint NOT NULL CHECK (sequence > 0),
    sender_id text NOT NULL REFERENCES accounts(id),
    client_id text NOT NULL CHECK (char_length(client_id) BETWEEN 1 AND 128),
    body text NOT NULL CHECK (btrim(body) <> '' AND char_length(body) <= 2000),
    sent_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (discussion_id, sequence),
    UNIQUE (discussion_id, sender_id, client_id)
);
CREATE TRIGGER discussion_message_immutable BEFORE UPDATE OR DELETE ON discussion_messages
    FOR EACH ROW EXECUTE FUNCTION prevent_question_answer_draft_mutation();
CREATE TABLE discussion_read_positions (
    discussion_id text NOT NULL REFERENCES family_discussions(id),
    account_id text NOT NULL REFERENCES accounts(id),
    sequence bigint NOT NULL CHECK (sequence >= 0),
    PRIMARY KEY (discussion_id, account_id)
);
COMMIT;
