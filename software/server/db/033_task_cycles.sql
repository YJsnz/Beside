BEGIN;
CREATE TABLE task_reading_cycles (
    task_id text NOT NULL,
    task_revision integer NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date AND end_date-start_date < 31),
    daily_minutes integer NOT NULL CHECK (daily_minutes BETWEEN 1 AND 120),
    updated_by text NOT NULL REFERENCES accounts(id),
    PRIMARY KEY(task_id,task_revision),
    FOREIGN KEY(task_id,task_revision) REFERENCES task_revisions(task_id,revision)
);
COMMIT;
