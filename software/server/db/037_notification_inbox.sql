-- Materialized account notifications are unique per outbox entry.
BEGIN;
ALTER TABLE notification_outbox ADD COLUMN discarded_at timestamptz;
ALTER TABLE notification_outbox ADD CONSTRAINT notification_terminal_state
    CHECK (sent_at IS NULL OR discarded_at IS NULL);
CREATE INDEX notification_outbox_available ON notification_outbox(next_try_at,id)
    WHERE sent_at IS NULL AND discarded_at IS NULL;
CREATE TABLE account_notifications (
    outbox_id text PRIMARY KEY REFERENCES notification_outbox(id),
    account_id text NOT NULL REFERENCES accounts(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    read_at timestamptz
);
CREATE INDEX account_notifications_inbox ON account_notifications(account_id,created_at DESC,outbox_id);
COMMIT;
