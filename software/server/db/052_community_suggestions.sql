-- 建议与想法使用相同的明确确认和审核流程。
BEGIN;
ALTER TABLE community_share_intents
    DROP CONSTRAINT community_share_intents_kind_check,
    DROP CONSTRAINT community_share_intents_check;
ALTER TABLE community_share_intents
    ADD CONSTRAINT community_share_intents_kind_check CHECK (kind IN ('question','idea','suggestion')),
    ADD CONSTRAINT community_share_intents_content_check CHECK (
        (kind='question' AND question_id IS NOT NULL AND idea_text IS NULL) OR
        (kind IN ('idea','suggestion') AND question_id IS NULL AND idea_text IS NOT NULL
         AND char_length(idea_text) BETWEEN 1 AND 500));
COMMIT;
