-- 双人互教课的课次确认、搭档分配与成员级教学线。
CREATE TABLE pair_lessons (
    record_id TEXT PRIMARY KEY CHECK (length(trim(record_id)) BETWEEN 1 AND 64),
    day INTEGER NOT NULL CHECK (day BETWEEN 1 AND 40000),
    policy TEXT NOT NULL CHECK (policy IN ('balanced', 'wanted-first', 'difficulty-first')),
    cohort_digest TEXT NOT NULL CHECK (length(cohort_digest) = 64),
    member_count INTEGER NOT NULL CHECK (member_count >= 2),
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'active', 'closed')),
    created_by_role TEXT NOT NULL CHECK (created_by_role IN ('admin', 'operator', 'viewer')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE pair_assignments (
    record_id TEXT PRIMARY KEY CHECK (length(trim(record_id)) BETWEEN 1 AND 64),
    lesson_id TEXT NOT NULL REFERENCES pair_lessons(record_id),
    pair_index INTEGER NOT NULL CHECK (pair_index >= 1),
    member_a TEXT NOT NULL REFERENCES members(record_id),
    member_b TEXT NOT NULL REFERENCES members(record_id),
    teaches_a_route_id TEXT NOT NULL REFERENCES routes(record_id),
    teaches_b_route_id TEXT NOT NULL REFERENCES routes(record_id),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'dissolved')),
    dissolve_reason TEXT,
    dissolved_at TEXT,
    UNIQUE (lesson_id, pair_index)
);

CREATE INDEX pair_assignments_lesson_status
    ON pair_assignments (lesson_id, status);

CREATE TABLE pair_members (
    pair_id TEXT NOT NULL REFERENCES pair_assignments(record_id),
    lesson_id TEXT NOT NULL REFERENCES pair_lessons(record_id),
    member_id TEXT NOT NULL REFERENCES members(record_id),
    side TEXT NOT NULL CHECK (side IN ('a', 'b')),
    teaches_route_id TEXT NOT NULL REFERENCES routes(record_id),
    learns_route_id TEXT NOT NULL REFERENCES routes(record_id),
    need_kind TEXT NOT NULL CHECK (need_kind IN ('wanted', 'difficulty', 'exchange')),
    need_color TEXT,
    PRIMARY KEY (pair_id, member_id),
    UNIQUE (lesson_id, member_id)
);

CREATE INDEX pair_members_lesson_member
    ON pair_members (lesson_id, member_id);
