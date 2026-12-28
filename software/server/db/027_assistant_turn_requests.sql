BEGIN;
ALTER TABLE parent_assistant_turns ADD COLUMN request_id text;
ALTER TABLE parent_assistant_turns ADD COLUMN pack_id text REFERENCES story_packs(id);
CREATE UNIQUE INDEX assistant_turn_request ON parent_assistant_turns(session_id,request_id,speaker)
    WHERE request_id IS NOT NULL;
COMMIT;
