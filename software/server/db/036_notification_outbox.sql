-- One pending notification per committed change.
BEGIN;
CREATE UNIQUE INDEX notification_outbox_change ON notification_outbox(scope_id,cursor_value);
ALTER TABLE notification_outbox ADD CONSTRAINT notification_attempts_nonnegative CHECK (attempts>=0);
COMMIT;
