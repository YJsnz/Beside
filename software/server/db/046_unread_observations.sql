-- 只将设备实际在线并完成日志对账的历史日期视为已知。
BEGIN;
CREATE TABLE unread_day_observations (
    profile_id text NOT NULL REFERENCES device_profiles(id),
    time_zone text NOT NULL,
    local_day date NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT now(),
    settled_at timestamptz,
    PRIMARY KEY (profile_id, time_zone, local_day)
);
CREATE TABLE unread_reminder_settings (
    child_id text PRIMARY KEY REFERENCES children(id),
    threshold_days integer NOT NULL CHECK (threshold_days BETWEEN 1 AND 30),
    revision integer NOT NULL CHECK (revision > 0)
);
COMMIT;
