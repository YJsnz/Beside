-- 每个孩子独立设置每日阅读提醒上限，关闭后保留版本以防旧写覆盖。
BEGIN;
CREATE TABLE daily_reading_limits (
    child_id text PRIMARY KEY REFERENCES children(id),
    limit_minutes integer CHECK (limit_minutes BETWEEN 1 AND 1440),
    time_zone text NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);
COMMIT;
