BEGIN;
CREATE TABLE class_teacher_invitations (
    id text PRIMARY KEY,
    class_id text NOT NULL REFERENCES classrooms(id),
    issuer_id text NOT NULL,
    recipient_id text NOT NULL REFERENCES accounts(id),
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '7 days'),
    accepted_at timestamptz,
    revoked_at timestamptz,
    FOREIGN KEY (issuer_id,class_id) REFERENCES teaching(id,class_id)
);
CREATE UNIQUE INDEX current_class_teacher_invitation ON class_teacher_invitations(class_id,recipient_id)
    WHERE accepted_at IS NULL AND revoked_at IS NULL;
COMMIT;
