-- PostgreSQL / Beside SYNC-03 reading session summary projection.
BEGIN;
CREATE TABLE reading_session_summaries (
    session_id text PRIMARY KEY REFERENCES reading_sessions(id) ON DELETE CASCADE,
    last_contiguous_seq integer NOT NULL DEFAULT 0 CHECK (last_contiguous_seq >= 0),
    effective_ms bigint NOT NULL DEFAULT 0 CHECK (effective_ms >= 0),
    question_count integer NOT NULL DEFAULT 0 CHECK (question_count >= 0),
    latest_segment_id text,
    latest_offset_ms integer,
    ended boolean NOT NULL DEFAULT false,
    invalid_seq integer,
    CHECK (invalid_seq IS NULL OR invalid_seq >= 1),
    CHECK (latest_offset_ms IS NULL OR latest_offset_ms >= 0),
    CHECK ((latest_segment_id IS NULL) = (latest_offset_ms IS NULL))
);
COMMIT;
