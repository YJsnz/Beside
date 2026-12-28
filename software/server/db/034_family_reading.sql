-- R07: private parent–child reading sessions, separate from independent reading events.
BEGIN;
CREATE TABLE family_reading_sessions (
    id text PRIMARY KEY,
    family_id text NOT NULL,
    member_id text NOT NULL,
    child_id text NOT NULL,
    pack_id text NOT NULL REFERENCES story_packs(id),
    client_id text NOT NULL,
    segment_ids jsonb NOT NULL CHECK (jsonb_typeof(segment_ids)='array'),
    script jsonb NOT NULL CHECK (jsonb_typeof(script)='array'),
    cursor_index integer NOT NULL DEFAULT 0 CHECK (cursor_index>=0),
    follow_up boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','completed','exited')),
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE(member_id,child_id,client_id),
    FOREIGN KEY(member_id,family_id) REFERENCES family_members(id,family_id),
    FOREIGN KEY(child_id,family_id) REFERENCES children(id,family_id),
    CHECK ((status='active') = (finished_at IS NULL))
);
CREATE TABLE family_reading_answers (
    session_id text NOT NULL REFERENCES family_reading_sessions(id),
    request_id text NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal>=0),
    follow_up boolean NOT NULL,
    mode text NOT NULL CHECK (mode IN ('oral_summary','text')),
    answer text NOT NULL CHECK (char_length(answer) BETWEEN 1 AND 1000),
    feedback text NOT NULL CHECK (feedback IN ('understood','rethink','unsure')),
    ask_follow_up boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(session_id,request_id),
    UNIQUE(session_id,ordinal,follow_up)
);
COMMIT;
