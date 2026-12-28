BEGIN;
ALTER TABLE plan_suggestions ADD COLUMN confirmation_fingerprint text;
ALTER TABLE plan_suggestions ADD CONSTRAINT suggestion_confirmation_fingerprint
    CHECK ((status='confirmed') = (confirmation_fingerprint IS NOT NULL));
COMMIT;
