-- 家庭语音授权按孩子、接收成员和用途独立保存。
BEGIN;
CREATE TABLE family_voice_grants (
    id text PRIMARY KEY,
    child_id text NOT NULL,
    family_id text NOT NULL,
    recipient_id text NOT NULL,
    guardian_id text NOT NULL,
    purpose text NOT NULL CHECK (purpose IN ('family_voice','question_audio')),
    granted_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id),
    FOREIGN KEY (recipient_id,family_id) REFERENCES family_members(id,family_id),
    FOREIGN KEY (guardian_id,family_id) REFERENCES family_members(id,family_id)
);
CREATE UNIQUE INDEX active_family_voice_grant ON family_voice_grants(child_id,recipient_id,purpose)
    WHERE revoked_at IS NULL;
CREATE TABLE family_voice_shares (
    id text PRIMARY KEY,
    grant_id text NOT NULL REFERENCES family_voice_grants(id),
    session_id text NOT NULL REFERENCES reading_sessions(id),
    action_id text NOT NULL,
    audio bytea,
    audio_sha256 text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(grant_id,session_id,action_id)
);
COMMIT;
