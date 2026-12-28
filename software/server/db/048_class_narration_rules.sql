-- 听法规则独立于教学档位，停用后保留版本防止旧写覆盖。
BEGIN;
CREATE TABLE class_narration_rules (
    class_id text NOT NULL REFERENCES classrooms(id),
    basic_pack_id text NOT NULL REFERENCES story_packs(id),
    detail_pack_id text NOT NULL REFERENCES story_packs(id),
    thinking_pack_id text NOT NULL REFERENCES story_packs(id),
    detail_requires text CHECK (detail_requires IS NULL OR detail_requires='basic'),
    thinking_requires text CHECK (thinking_requires IS NULL OR thinking_requires IN ('basic','detail')),
    enabled boolean NOT NULL,
    revision integer NOT NULL CHECK (revision>0),
    PRIMARY KEY(class_id,basic_pack_id),
    CHECK (basic_pack_id<>detail_pack_id AND basic_pack_id<>thinking_pack_id AND detail_pack_id<>thinking_pack_id)
);
COMMIT;
