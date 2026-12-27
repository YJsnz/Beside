-- Keep the exact family delivery on immutable question history.
BEGIN;

ALTER TABLE family_plan_deliveries
    ADD CONSTRAINT family_delivery_question_scope_unique
    UNIQUE (id, profile_id, child_id, pack_id);

ALTER TABLE question_requests
    ADD COLUMN family_delivery_id text,
    ADD CONSTRAINT question_requests_family_delivery_fkey
        FOREIGN KEY (family_delivery_id, profile_id, child_id, pack_id)
        REFERENCES family_plan_deliveries (id, profile_id, child_id, pack_id),
    ADD CONSTRAINT question_requests_source_exclusive
        CHECK (assignment_id IS NULL OR family_delivery_id IS NULL);

CREATE INDEX question_requests_family_delivery
    ON question_requests (family_delivery_id)
    WHERE family_delivery_id IS NOT NULL;

COMMIT;
