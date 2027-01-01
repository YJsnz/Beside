-- 每位教师在每个班级保留一份可修订的共读草稿。
BEGIN;
CREATE TABLE community_drafts (
    id text PRIMARY KEY,
    class_id text NOT NULL REFERENCES classrooms(id),
    teacher_id text NOT NULL REFERENCES accounts(id),
    revision integer NOT NULL DEFAULT 0 CHECK (revision>=0),
    introduction text NOT NULL DEFAULT '' CHECK (char_length(introduction)<=500),
    UNIQUE(class_id,teacher_id)
);
CREATE TABLE community_draft_items (
    draft_id text NOT NULL REFERENCES community_drafts(id),
    position integer NOT NULL CHECK (position BETWEEN 0 AND 29),
    publication_id text NOT NULL REFERENCES community_material_publications(id),
    guidance text NOT NULL CHECK (char_length(guidance)<=500),
    PRIMARY KEY(draft_id,position),
    UNIQUE(draft_id,publication_id)
);
COMMIT;
