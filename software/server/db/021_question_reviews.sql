-- Review access is provisioned by an operator for a specific family.
BEGIN;
CREATE TABLE question_reviewers (
    account_id text NOT NULL REFERENCES accounts(id),
    family_id text NOT NULL REFERENCES families(id),
    revoked_at timestamptz,
    PRIMARY KEY (account_id, family_id)
);
CREATE TABLE question_answer_reviews (
    id text PRIMARY KEY,
    draft_id text NOT NULL UNIQUE REFERENCES question_answer_drafts(id),
    reviewer_id text NOT NULL REFERENCES accounts(id),
    decision text NOT NULL CHECK (decision IN ('approved','rejected')),
    reason text NOT NULL CHECK (char_length(reason) <= 1000),
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    CHECK (decision <> 'rejected' OR btrim(reason) <> '')
);
CREATE TRIGGER question_answer_review_immutable
    BEFORE UPDATE OR DELETE ON question_answer_reviews
    FOR EACH ROW EXECUTE FUNCTION prevent_question_answer_draft_mutation();
COMMIT;
