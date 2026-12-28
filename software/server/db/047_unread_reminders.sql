-- 同一阅读周期只产生一次提醒，每个获准监护人独立投递。
BEGIN;
CREATE TABLE unread_reminders (
    id text PRIMARY KEY,
    child_id text NOT NULL REFERENCES children(id),
    cycle_key text NOT NULL,
    consecutive_days integer NOT NULL CHECK (consecutive_days > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (child_id,cycle_key)
);
CREATE TABLE unread_reminder_recipients (
    reminder_id text NOT NULL REFERENCES unread_reminders(id),
    account_id text NOT NULL REFERENCES accounts(id),
    PRIMARY KEY (reminder_id,account_id)
);
COMMIT;
