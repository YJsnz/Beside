-- 已发布编排保存不可变快照，展示时仍需复核素材许可。
BEGIN;
CREATE TABLE community_class_publications (
    id text PRIMARY KEY,
    class_id text NOT NULL REFERENCES classrooms(id),
    draft_id text NOT NULL REFERENCES community_drafts(id),
    draft_revision integer NOT NULL CHECK (draft_revision>0),
    version integer NOT NULL CHECK (version>0),
    introduction text NOT NULL CHECK (char_length(introduction)<=500),
    sealed boolean NOT NULL DEFAULT false,
    published_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(class_id,version),
    UNIQUE(draft_id,draft_revision)
);
CREATE TABLE community_class_publication_items (
    publication_id text NOT NULL REFERENCES community_class_publications(id),
    position integer NOT NULL CHECK (position BETWEEN 0 AND 29),
    material_id text NOT NULL REFERENCES community_material_publications(id),
    guidance text NOT NULL CHECK (char_length(guidance)<=500),
    PRIMARY KEY(publication_id,position),
    UNIQUE(publication_id,material_id)
);
CREATE FUNCTION immutable_community_class_publication() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='community_class_publications' AND TG_OP='INSERT' THEN
        IF NOT NEW.sealed THEN RETURN NEW; END IF;
    ELSIF TG_TABLE_NAME='community_class_publications' AND TG_OP='UPDATE' THEN
        IF NOT OLD.sealed AND NEW.sealed AND
           (to_jsonb(NEW)-'sealed') IS NOT DISTINCT FROM (to_jsonb(OLD)-'sealed') AND
           EXISTS (SELECT 1 FROM community_class_publication_items WHERE publication_id=OLD.id) THEN
            RETURN NEW;
        END IF;
    ELSIF TG_TABLE_NAME='community_class_publication_items' AND TG_OP='INSERT' THEN
        IF EXISTS (SELECT 1 FROM community_class_publications WHERE id=NEW.publication_id AND NOT sealed) THEN
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION 'class publication is immutable' USING ERRCODE='23514';
END $$;
CREATE TRIGGER community_class_publication_immutable BEFORE INSERT OR UPDATE OR DELETE ON community_class_publications
    FOR EACH ROW EXECUTE FUNCTION immutable_community_class_publication();
CREATE TRIGGER community_class_publication_item_immutable BEFORE INSERT OR UPDATE OR DELETE ON community_class_publication_items
    FOR EACH ROW EXECUTE FUNCTION immutable_community_class_publication();
COMMIT;
