BEGIN;
ALTER TABLE story_pack_publications
    DROP CONSTRAINT story_pack_publications_visibility_check,
    DROP CONSTRAINT story_pack_publications_scope_family,
    ADD COLUMN class_id text REFERENCES classrooms(id),
    ADD CONSTRAINT story_pack_publications_visibility_check CHECK (visibility IN ('public','family','class')),
    ADD CONSTRAINT story_pack_publications_scope_owner CHECK (
        (visibility='public' AND family_id IS NULL AND class_id IS NULL) OR
        (visibility='family' AND family_id IS NOT NULL AND class_id IS NULL) OR
        (visibility='class' AND family_id IS NULL AND class_id IS NOT NULL));
CREATE INDEX story_pack_publications_class ON story_pack_publications(class_id) WHERE visibility='class';
COMMIT;
