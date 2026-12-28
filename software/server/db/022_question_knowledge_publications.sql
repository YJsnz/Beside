-- Link explicitly published reusable knowledge to its approved proposal.
BEGIN;
CREATE TABLE question_knowledge_publications (
    draft_id text PRIMARY KEY REFERENCES question_answer_drafts(id),
    knowledge_id text NOT NULL UNIQUE REFERENCES reviewed_reader_knowledge(id),
    publisher_id text NOT NULL REFERENCES accounts(id),
    request_hash text NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    published_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER question_knowledge_publication_immutable
    BEFORE UPDATE OR DELETE ON question_knowledge_publications
    FOR EACH ROW EXECUTE FUNCTION prevent_question_answer_draft_mutation();
COMMIT;
