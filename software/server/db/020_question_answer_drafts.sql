-- Immutable answer proposals. A proposal never grants playback permission.
BEGIN;
CREATE TABLE question_answer_drafts (
    id text PRIMARY KEY,
    question_id text NOT NULL REFERENCES question_requests(id),
    author_id text NOT NULL REFERENCES accounts(id),
    author_role text NOT NULL CHECK (author_role IN ('parent','teacher')),
    revision integer NOT NULL CHECK (revision > 0),
    answer text NOT NULL CHECK (btrim(answer) <> '' AND char_length(answer) <= 1000),
    quote text NOT NULL CHECK (btrim(quote) <> '' AND char_length(quote) <= 2000),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (question_id, revision)
);
CREATE FUNCTION prevent_question_answer_draft_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'answer drafts are immutable' USING ERRCODE = '23514';
END $$;
CREATE TRIGGER question_answer_draft_immutable
    BEFORE UPDATE OR DELETE ON question_answer_drafts
    FOR EACH ROW EXECUTE FUNCTION prevent_question_answer_draft_mutation();
COMMIT;
