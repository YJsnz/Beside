-- Explicit, reviewed classification. Missing rows remain unclassified.
BEGIN;
CREATE TABLE story_pack_categories (
    pack_id text PRIMARY KEY REFERENCES story_packs(id),
    category text NOT NULL CHECK (category IN ('fiction','science','nature','life','history','poetry','other')),
    review_reference text NOT NULL CHECK (length(trim(review_reference)) > 0),
    reviewed_at timestamptz NOT NULL DEFAULT now()
);
COMMIT;
