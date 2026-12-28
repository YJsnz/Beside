BEGIN;
CREATE TABLE class_task_tiers (
    class_id text NOT NULL REFERENCES classrooms(id),
    tier text NOT NULL CHECK (tier IN ('basic','advanced','high')),
    difficulty integer NOT NULL CHECK (difficulty BETWEEN 1 AND 5),
    target_minutes integer NOT NULL CHECK (target_minutes BETWEEN 1 AND 120),
    question_count integer NOT NULL CHECK (question_count BETWEEN 0 AND 20),
    revision integer NOT NULL CHECK (revision > 0),
    updated_by text NOT NULL REFERENCES accounts(id),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (class_id, tier)
);
COMMIT;
