-- Guardian selections are limited to an existing authorized task assignment.
BEGIN;
CREATE TABLE task_practice_selections (
    assignment_id text NOT NULL REFERENCES assignments(id),
    member_id text NOT NULL REFERENCES family_members(id),
    revision integer NOT NULL CHECK (revision > 0),
    segment_ids jsonb NOT NULL CHECK (jsonb_typeof(segment_ids)='array'
        AND jsonb_array_length(segment_ids) BETWEEN 1 AND 50),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (assignment_id, member_id)
);
COMMIT;
