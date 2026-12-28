-- Published safety lessons and explicit device-reported completion records.
BEGIN;
CREATE TABLE safety_topics (
    id text NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
    summary text NOT NULL CHECK (char_length(summary) BETWEEN 1 AND 1000),
    approval_reference text NOT NULL CHECK (btrim(approval_reference) <> ''),
    published_at timestamptz NOT NULL DEFAULT now(),
    withdrawn_at timestamptz,
    PRIMARY KEY (id, revision),
    CHECK (withdrawn_at IS NULL OR withdrawn_at >= published_at)
);
CREATE FUNCTION protect_safety_topic_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'safety topic revisions cannot be deleted';
    END IF;
    IF (NEW.id, NEW.revision, NEW.title, NEW.summary, NEW.approval_reference, NEW.published_at)
       IS DISTINCT FROM (OLD.id, OLD.revision, OLD.title, OLD.summary, OLD.approval_reference, OLD.published_at)
       OR OLD.withdrawn_at IS NOT NULL OR NEW.withdrawn_at IS NULL THEN
        RAISE EXCEPTION 'safety topic revisions are immutable except for withdrawal';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER safety_topic_revision_guard BEFORE UPDATE OR DELETE ON safety_topics
    FOR EACH ROW EXECUTE FUNCTION protect_safety_topic_revision();
CREATE TABLE safety_completions (
    id text PRIMARY KEY,
    profile_id text NOT NULL,
    child_id text NOT NULL,
    client_id text NOT NULL CHECK (char_length(client_id) BETWEEN 1 AND 128),
    topic_id text NOT NULL,
    topic_revision integer NOT NULL,
    completed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (profile_id, client_id),
    FOREIGN KEY (profile_id, child_id) REFERENCES device_profiles(id, child_id),
    FOREIGN KEY (topic_id, topic_revision) REFERENCES safety_topics(id, revision)
);
CREATE INDEX safety_completion_history ON safety_completions(child_id, completed_at DESC, id DESC);
CREATE TRIGGER safety_completion_immutable BEFORE UPDATE OR DELETE ON safety_completions
    FOR EACH ROW EXECUTE FUNCTION prevent_question_answer_draft_mutation();
COMMIT;
