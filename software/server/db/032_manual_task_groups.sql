BEGIN;
CREATE TABLE task_group_decisions (
    id text PRIMARY KEY,
    task_id text NOT NULL REFERENCES tasks(id),
    source_revision integer NOT NULL,
    target_revision integer NOT NULL,
    teacher_account_id text NOT NULL REFERENCES accounts(id),
    request_key text NOT NULL,
    fingerprint text NOT NULL,
    reason text NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 500),
    before_policy jsonb,
    after_policy jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(teacher_account_id,request_key),
    FOREIGN KEY(task_id,source_revision) REFERENCES task_revisions(task_id,revision),
    FOREIGN KEY(task_id,target_revision) REFERENCES task_revisions(task_id,revision)
);
CREATE TABLE task_group_members (
    decision_id text NOT NULL REFERENCES task_group_decisions(id),
    previous_assignment_id text NOT NULL UNIQUE REFERENCES assignments(id),
    new_assignment_id text NOT NULL UNIQUE REFERENCES assignments(id),
    PRIMARY KEY(decision_id,previous_assignment_id)
);
COMMIT;
