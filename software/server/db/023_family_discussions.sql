-- A discussion has one source and exactly two participants.
BEGIN;
CREATE TABLE family_discussions (
    id text PRIMARY KEY,
    assignment_id text REFERENCES assignments(id),
    question_id text REFERENCES question_requests(id),
    guardian_id text NOT NULL REFERENCES accounts(id),
    teacher_id text NOT NULL REFERENCES accounts(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((assignment_id IS NULL) <> (question_id IS NULL)),
    CHECK (guardian_id <> teacher_id)
);
CREATE UNIQUE INDEX discussion_task_participants ON family_discussions
    (assignment_id,guardian_id,teacher_id) WHERE assignment_id IS NOT NULL;
CREATE UNIQUE INDEX discussion_question_participants ON family_discussions
    (question_id,guardian_id,teacher_id) WHERE question_id IS NOT NULL;
CREATE TRIGGER discussion_immutable BEFORE UPDATE OR DELETE ON family_discussions
    FOR EACH ROW EXECUTE FUNCTION prevent_question_answer_draft_mutation();
COMMIT;
