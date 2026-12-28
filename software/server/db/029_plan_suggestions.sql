BEGIN;
CREATE TABLE plan_suggestion_batches (
    id text PRIMARY KEY,
    family_id text NOT NULL,
    member_id text NOT NULL,
    child_id text NOT NULL,
    request_id text NOT NULL,
    fingerprint text NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    daily_minutes integer NOT NULL CHECK (daily_minutes BETWEEN 1 AND 120),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (member_id,family_id) REFERENCES family_members(id,family_id),
    FOREIGN KEY (child_id,family_id) REFERENCES children(id,family_id),
    UNIQUE(member_id,child_id,request_id)
);
CREATE TABLE plan_suggestions (
    id text PRIMARY KEY,
    batch_id text NOT NULL REFERENCES plan_suggestion_batches(id),
    pack_id text NOT NULL REFERENCES story_packs(id),
    segment_ids text[] NOT NULL CHECK (cardinality(segment_ids)>0),
    reason text NOT NULL,
    position integer NOT NULL CHECK (position BETWEEN 1 AND 3),
    status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','confirmed','discarded')),
    plan_id text REFERENCES family_plans(id),
    UNIQUE(batch_id,position),
    UNIQUE(batch_id,pack_id),
    CHECK ((status='confirmed') = (plan_id IS NOT NULL))
);
COMMIT;
