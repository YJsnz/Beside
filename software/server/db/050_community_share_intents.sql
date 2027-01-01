-- 共读分享意愿独立于教学提问，绑定当次许可与明确确认的内容。
BEGIN;
CREATE TABLE community_share_intents (
    id text PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices(id),
    source_event_id text NOT NULL CHECK (btrim(source_event_id) <> ''),
    profile_id text NOT NULL,
    child_id text NOT NULL,
    family_id text NOT NULL,
    assignment_id text NOT NULL,
    pack_id text NOT NULL,
    segment_id text NOT NULL CHECK (btrim(segment_id) <> ''),
    enrollment_id text NOT NULL,
    class_id text NOT NULL,
    grant_id text NOT NULL,
    purpose text NOT NULL DEFAULT 'memory_replay' CHECK (purpose='memory_replay'),
    kind text NOT NULL CHECK (kind IN ('question','idea')),
    question_id text,
    idea_text text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (device_id,source_event_id),
    FOREIGN KEY (profile_id,child_id) REFERENCES device_profiles(id,child_id),
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id),
    FOREIGN KEY (assignment_id,child_id,pack_id) REFERENCES assignments(id,child_id,pack_id),
    FOREIGN KEY (enrollment_id,child_id,class_id) REFERENCES enrollments(id,child_id,class_id),
    FOREIGN KEY (grant_id,enrollment_id,purpose) REFERENCES class_grants(id,enrollment_id,purpose),
    FOREIGN KEY (question_id,child_id,family_id,pack_id) REFERENCES question_requests(id,child_id,family_id,pack_id),
    CHECK ((kind='question' AND question_id IS NOT NULL AND idea_text IS NULL) OR
           (kind='idea' AND question_id IS NULL AND idea_text IS NOT NULL AND char_length(idea_text) BETWEEN 1 AND 500))
);
CREATE FUNCTION immutable_community_share_intent() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'share intent is immutable' USING ERRCODE='23514';
END $$;
CREATE TRIGGER community_share_intent_immutable BEFORE UPDATE OR DELETE ON community_share_intents
    FOR EACH ROW EXECUTE FUNCTION immutable_community_share_intent();
COMMIT;
