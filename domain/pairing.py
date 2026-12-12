"""双人互教课的全班配对、开课确认与配对失效处理。

配对输入全部来自当前事务中的业务记录：

* ``members`` 的难度窗与动作偏好；
* ``routes`` / ``zones`` 中当前开放的三级线；
* ``practice`` 中昨天的登顶回执与未完成尝试；
* 课次请求中的日期、学员集合和配对策略。

默认的 ``balanced`` 策略在四个颜色组、每组五人的固定课型上，枚举满足
“每人只进一对”的颜色组计数，选择让“今天想学”和“昨天卡住”两类需求都有
足够覆盖、且各组机会尽量均衡的确定性方案。
"""
from collections import Counter
from hashlib import sha256

from runtime.errors import BusinessError
from domain import routes

COLOR_ORDER = ("blue", "green", "orange", "white")
COLOR_LABEL = {
    "blue": "蓝",
    "green": "绿",
    "orange": "橙",
    "white": "白",
}
MOVE_LABEL = {
    "balance": "平衡",
    "footwork": "脚法",
    "reach": "伸展",
    "traverse": "横移",
}
NEED_LABEL = {
    "wanted": "今天想学的动作",
    "difficulty": "昨天未爬完的难点",
    "exchange": "搭档登顶、本人尚未通过的轮换线",
}
POLICIES = ("balanced", "wanted-first", "difficulty-first")
NEED_RANK = {"wanted": 3, "difficulty": 2, "exchange": 1}


def _lesson_id(body):
    value = body.get("lesson_id")
    if value is None:
        value = body.get("record_id")
    if type(value) is not str or not 1 <= len(value.strip()) <= 64:
        raise BusinessError("lesson_id must be a non-empty string of at most 64 characters", 400, code="input")
    return value.strip()


def parse_request(body, *, lesson_required):
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    lesson_id = _lesson_id(body) if lesson_required or "lesson_id" in body or "record_id" in body else None
    if lesson_required and lesson_id is None:
        raise BusinessError("lesson_id is required", 400, code="input")

    day = body.get("day")
    if type(day) is not int or not 1 <= day <= 40000:
        raise BusinessError("day must be an integer in 1–40000", 400, code="input")

    policy = body.get("policy", "balanced")
    if policy not in POLICIES:
        raise BusinessError("policy is outside its supported vocabulary", 400, code="input")

    raw_ids = body.get("member_ids")
    member_ids = None
    if raw_ids is not None:
        if not isinstance(raw_ids, list) or not raw_ids:
            raise BusinessError("member_ids must be a non-empty list", 400, code="input")
        if any(type(item) is not str or not item.strip() or len(item.strip()) > 64 for item in raw_ids):
            raise BusinessError("member_ids must contain valid member record IDs", 400, code="input")
        member_ids = [item.strip() for item in raw_ids]
        if len(set(member_ids)) != len(member_ids):
            raise BusinessError("member_ids must not contain duplicates", 400, code="input")
        if len(member_ids) % 2:
            raise BusinessError("A paired class must contain an even number of members", 400, code="input")
    return {"lesson_id": lesson_id, "day": day, "policy": policy, "member_ids": member_ids}


def _route_view(route):
    return {
        "route_id": route["record_id"],
        "color": route["color"],
        "color_label": COLOR_LABEL.get(route["color"], route["color"]),
        "move": route["move"],
        "move_label": MOVE_LABEL.get(route["move"], route["move"]),
        "grade": route["grade"],
        "zone_revision": route["zone_revision"],
    }


def load_snapshot(conn, member_ids=None):
    """Read current open routes and each member's latest completed line."""
    active_rows = routes.active(conn, {}, "operator")["routes"]
    active_by_id = {row["record_id"]: dict(row) for row in active_rows}

    if member_ids:
        placeholders = ",".join("?" for _ in member_ids)
        member_rows = conn.execute(
            f"SELECT * FROM members WHERE record_id IN ({placeholders}) ORDER BY record_id",
            member_ids,
        ).fetchall()
    else:
        member_rows = conn.execute("SELECT * FROM members ORDER BY record_id").fetchall()

    participants = []
    for row in member_rows:
        member = dict(row)
        completed_rows = conn.execute(
            "SELECT route_id FROM practice WHERE member_id=? AND outcome='completed'",
            (member["record_id"],),
        ).fetchall()
        completed_route_ids = {item["route_id"] for item in completed_rows}
        latest = conn.execute(
            "SELECT route_id FROM practice WHERE member_id=? AND outcome='completed' "
            "ORDER BY day DESC, record_id DESC LIMIT 1",
            (member["record_id"],),
        ).fetchone()
        if latest is None or latest["route_id"] not in active_by_id:
            raise BusinessError(
                f"Member {member['record_id']} has no current open completed route to teach",
                422,
                code="receipt",
            )
        topped_route = _route_view(active_by_id[latest["route_id"]])

        attempted = conn.execute(
            "SELECT DISTINCT route_id FROM practice WHERE member_id=? AND outcome='attempted'",
            (member["record_id"],),
        ).fetchall()
        failed_colors = sorted({
            active_by_id[item["route_id"]]["color"]
            for item in attempted
            if item["route_id"] in active_by_id
        })

        wanted_routes = [
            route for route in active_by_id.values()
            if route["move"] == member["preferred"]
        ]
        wanted_route = min(wanted_routes, key=lambda item: item["record_id"]) if wanted_routes else None
        participants.append({
            "member_id": member["record_id"],
            "nickname": member["nickname"],
            "min_grade": member["min_grade"],
            "max_grade": member["max_grade"],
            "preferred": member["preferred"],
            "completed_route_ids": completed_route_ids,
            "topped_route": topped_route,
            "topped_color": topped_route["color"],
            "wanted_route_id": wanted_route["record_id"] if wanted_route else None,
            "wanted_color": wanted_route["color"] if wanted_route else None,
            "failed_colors": failed_colors,
        })
    return {"routes": active_by_id, "participants": participants}


def _relation(learner, teacher):
    """Describe what ``learner`` learns from ``teacher``'s topped route."""
    route = teacher["topped_route"]
    if route is None:
        return None
    if not learner["min_grade"] <= route["grade"] <= learner["max_grade"]:
        return None
    if route["route_id"] in learner["completed_route_ids"]:
        return None
    if teacher["topped_route"]["route_id"] not in teacher["completed_route_ids"]:
        return None

    if learner["wanted_route_id"] == route["route_id"]:
        kind = "wanted"
    elif route["color"] in learner["failed_colors"]:
        kind = "difficulty"
    else:
        kind = "exchange"
    return {"route": route, "need_kind": kind, "learner_color": learner["topped_color"]}


def evaluate_pair(member_a, member_b):
    if member_a["member_id"] == member_b["member_id"]:
        return None
    relation_a = _relation(member_a, member_b)
    relation_b = _relation(member_b, member_a)
    if relation_a is None or relation_b is None:
        return None
    return {"a": member_a, "b": member_b, "a_relation": relation_a, "b_relation": relation_b}


def _pair_score(evaluated):
    return NEED_RANK[evaluated["a_relation"]["need_kind"]] + NEED_RANK[evaluated["b_relation"]["need_kind"]]


def _summarize(pairs):
    counts = Counter()
    wanted_by_color = Counter()
    for pair in pairs:
        for relation in (pair["a_relation"], pair["b_relation"]):
            counts[relation["need_kind"]] += 1
            if relation["need_kind"] == "wanted":
                wanted_by_color[relation["learner_color"]] += 1
    return counts, wanted_by_color


def _four_color_candidate(groups, a, b, k):
    """Build one count-family plan.

    The four color groups are cyclic.  For equal group size n, every feasible
    count matrix has two opposite pair counts k=n-a-b and alternating cycle
    counts a/b as implemented here.  Members are assigned to role buckets in
    record-ID order so the result is deterministic.
    """
    out_counts = {"blue": a, "green": b, "orange": a, "white": b}
    in_counts = {"blue": b, "green": a, "orange": b, "white": a}
    buckets = {}
    for color in COLOR_ORDER:
        members = groups[color]
        out_count = out_counts[color]
        in_count = in_counts[color]
        buckets[color] = {
            "out": members[:out_count],
            "in": members[out_count:out_count + in_count],
            "diff": members[out_count + in_count:],
        }
        if len(buckets[color]["diff"]) != k:
            return None

    raw_edges = [
        ("blue-green", "wanted-cycle",
         zip(buckets["blue"]["out"], buckets["green"]["in"])),
        ("green-orange", "wanted-cycle",
         zip(buckets["green"]["out"], buckets["orange"]["in"])),
        ("orange-white", "wanted-cycle",
         zip(buckets["orange"]["out"], buckets["white"]["in"])),
        ("white-blue", "wanted-cycle",
         zip(buckets["white"]["out"], buckets["blue"]["in"])),
        ("blue-orange", "difficulty-reciprocal",
         zip(buckets["blue"]["diff"], buckets["orange"]["diff"])),
        ("green-white", "difficulty-reciprocal",
         zip(buckets["green"]["diff"], buckets["white"]["diff"])),
    ]
    pairs = []
    for edge, pattern, zipped in raw_edges:
        for member_a, member_b in zipped:
            evaluated = evaluate_pair(member_a, member_b)
            if evaluated is None:
                return None
            evaluated["edge"] = edge
            evaluated["pattern"] = pattern
            pairs.append(evaluated)
    return pairs if len(pairs) == sum(len(group) for group in groups.values()) // 2 else None


def _selection_key(policy, a, b, counts, wanted_by_color):
    wanted = counts["wanted"]
    difficulty = counts["difficulty"]
    group_wanted = [wanted_by_color.get(color, 0) for color in COLOR_ORDER]
    fair = min(group_wanted)
    imbalance = max(group_wanted) - fair
    coverage = wanted + difficulty

    if policy == "difficulty-first":
        return (difficulty, wanted, coverage, -a, -b)
    if policy == "wanted-first":
        return (wanted, fair, coverage, -imbalance, -abs(a - b), -a, -b)
    # balanced: first maximize the smaller demand bucket, then distribute the
    # wanted roles across all four color groups and keep ties canonical.
    return (min(wanted, difficulty), fair, coverage, -imbalance, -a, -b)


def _fallback_plan(participants):
    by_id = {member["member_id"]: member for member in participants}
    ids = sorted(by_id)

    def sort_key(member_id):
        evaluated = evaluate_pair(by_id[anchor], by_id[member_id])
        return (-_pair_score(evaluated) if evaluated else 10**9, member_id)

    def search(remaining, chosen):
        if not remaining:
            return chosen
        nonlocal anchor
        anchor = min(remaining)
        others = sorted(remaining - {anchor}, key=sort_key)
        for other_id in others:
            evaluated = evaluate_pair(by_id[anchor], by_id[other_id])
            if evaluated is None:
                continue
            evaluated["edge"] = "cross-color"
            evaluated["pattern"] = "deterministic-search"
            result = search(remaining - {anchor, other_id}, chosen + [evaluated])
            if result is not None:
                return result
        return None

    anchor = None
    return search(set(ids), [])


def build_plan(participants, policy="balanced"):
    if policy not in POLICIES:
        raise BusinessError("policy is outside its supported vocabulary", 400, code="input")
    if len(participants) < 2 or len(participants) % 2:
        raise BusinessError("A paired class must contain an even number of members", 400, code="input")

    groups = {color: sorted(
        (member for member in participants if member["topped_color"] == color),
        key=lambda member: member["member_id"],
    ) for color in COLOR_ORDER}
    uniform_four = (
        all(groups[color] for color in COLOR_ORDER)
        and len({len(groups[color]) for color in COLOR_ORDER}) == 1
        and sum(len(groups[color]) for color in COLOR_ORDER) == len(participants)
    )
    if uniform_four:
        n = len(groups["blue"])
        candidates = []
        for a in range(n + 1):
            for b in range(n + 1 - a):
                k = n - a - b
                pairs = _four_color_candidate(groups, a, b, k)
                if pairs is None:
                    continue
                counts, wanted_by_color = _summarize(pairs)
                key = _selection_key(policy, a, b, counts, wanted_by_color)
                candidates.append((key, pairs))
        if candidates:
            return max(candidates, key=lambda item: item[0])[1]

    plan = _fallback_plan(participants)
    if not plan:
        raise BusinessError("Current goals and receipts cannot form a complete mutual-teaching pairing", 422, code="pairing")
    return plan


def _member_view(participant, relation, side):
    return {
        "member_id": participant["member_id"],
        "nickname": participant["nickname"],
        "side": side,
        "topped_color": participant["topped_color"],
        "topped_color_label": COLOR_LABEL.get(participant["topped_color"], participant["topped_color"]),
        "teaches": dict(participant["topped_route"]),
        "learns": dict(relation["route"]),
        "need_kind": relation["need_kind"],
        "need_label": NEED_LABEL[relation["need_kind"]],
    }


def render_plan(plan, policy, day, lesson_id=None):
    pairs = []
    for index, pair in enumerate(plan, start=1):
        pairs.append({
            "index": index,
            "edge": pair.get("edge"),
            "pattern": pair.get("pattern"),
            "members": [
                _member_view(pair["a"], pair["a_relation"], "a"),
                _member_view(pair["b"], pair["b_relation"], "b"),
            ],
        })
    counts, _ = _summarize(plan)
    result = {
        "day": day,
        "policy": policy,
        "member_count": len(plan) * 2,
        "pair_count": len(plan),
        "summary": {key: counts[key] for key in ("wanted", "difficulty", "exchange")},
        "pairs": pairs,
    }
    if lesson_id is not None:
        result["lesson_id"] = lesson_id
    return result


def recommend(conn, body, role):
    request = parse_request(body, lesson_required=False)
    snapshot = load_snapshot(conn, request["member_ids"])
    plan = build_plan(snapshot["participants"], request["policy"])
    return render_plan(plan, request["policy"], request["day"], request["lesson_id"])


def _pair_id(lesson_id, index):
    suffix = f"-P{index:02d}"
    if len(lesson_id) + len(suffix) <= 64:
        return f"{lesson_id}{suffix}"
    digest = sha256(f"{lesson_id}:{index}".encode("utf-8")).hexdigest()[:24]
    return f"pa-{digest}"


def _cohort_digest(member_ids):
    cohort = sorted(set(member_ids))
    return sha256("\n".join(cohort).encode("utf-8")).hexdigest()


def render_lesson(conn, lesson_row):
    lesson = dict(lesson_row)
    assignment_rows = conn.execute(
        "SELECT * FROM pair_assignments WHERE lesson_id=? ORDER BY pair_index",
        (lesson["record_id"],),
    ).fetchall()
    pairs = []
    summary = Counter()
    active_count = 0
    for assignment in assignment_rows:
        assignment = dict(assignment)
        member_rows = conn.execute(
            "SELECT * FROM pair_members WHERE pair_id=? ORDER BY side",
            (assignment["record_id"],),
        ).fetchall()
        members = []
        for row in member_rows:
            row = dict(row)
            member = conn.execute("SELECT * FROM members WHERE record_id=?", (row["member_id"],)).fetchone()
            teaches = conn.execute("SELECT * FROM routes WHERE record_id=?", (row["teaches_route_id"],)).fetchone()
            learns = conn.execute(
                "SELECT r.*, z.revision AS zone_revision FROM routes r JOIN zones z ON z.record_id=r.zone_id "
                "WHERE r.record_id=?",
                (row["learns_route_id"],),
            ).fetchone()
            summary[row["need_kind"]] += 1
            members.append({
                "member_id": row["member_id"],
                "nickname": member["nickname"] if member else row["member_id"],
                "side": row["side"],
                "topped_color": teaches["color"] if teaches else None,
                "topped_color_label": COLOR_LABEL.get(teaches["color"]) if teaches else None,
                "teaches": {
                    "route_id": teaches["record_id"],
                    "color": teaches["color"],
                    "color_label": COLOR_LABEL.get(teaches["color"], teaches["color"]),
                    "move": teaches["move"],
                    "move_label": MOVE_LABEL.get(teaches["move"], teaches["move"]),
                    "grade": teaches["grade"],
                } if teaches else None,
                "learns": {
                    "route_id": learns["record_id"],
                    "color": learns["color"],
                    "color_label": COLOR_LABEL.get(learns["color"], learns["color"]),
                    "move": learns["move"],
                    "move_label": MOVE_LABEL.get(learns["move"], learns["move"]),
                    "grade": learns["grade"],
                    "zone_revision": learns["zone_revision"],
                } if learns else None,
                "need_kind": row["need_kind"],
                "need_label": NEED_LABEL[row["need_kind"]],
            })
        if assignment["status"] == "active":
            active_count += 1
        pairs.append({
            "pair_id": assignment["record_id"],
            "index": assignment["pair_index"],
            "status": assignment["status"],
            "dissolve_reason": assignment["dissolve_reason"],
            "dissolved_at": assignment["dissolved_at"],
            "members": members,
        })

    dissolved_count = len(pairs) - active_count
    lesson.update({
        "pair_count": len(pairs),
        "active_pair_count": active_count,
        "dissolved_pair_count": dissolved_count,
        "state": "confirmed" if dissolved_count == 0 else ("partial" if active_count else "dissolved"),
        "summary": {key: summary[key] for key in ("wanted", "difficulty", "exchange")},
        "pairs": pairs,
    })
    return lesson


def confirm(conn, body, role):
    request = parse_request(body, lesson_required=True)
    lesson_id = request["lesson_id"]
    cohort_ids = request["member_ids"] or []
    cohort_digest = _cohort_digest(cohort_ids) if cohort_ids else None

    old = conn.execute("SELECT * FROM pair_lessons WHERE record_id=?", (lesson_id,)).fetchone()
    if old is not None:
        old = dict(old)
        if old["day"] != request["day"] or old["policy"] != request["policy"] or (
            cohort_digest is not None and old["cohort_digest"] != cohort_digest
        ):
            raise BusinessError("Lesson confirmation already exists with different data", 409, code="duplicate")
        return render_lesson(conn, old)

    snapshot = load_snapshot(conn, request["member_ids"])
    participants = snapshot["participants"]
    if request["member_ids"]:
        if {member["member_id"] for member in participants} != set(request["member_ids"]):
            raise BusinessError("One or more requested members are unknown", 422, code="reference")
        cohort = sorted(request["member_ids"])
    else:
        cohort = sorted(member["member_id"] for member in participants)
    cohort_digest = _cohort_digest(cohort)

    plan = build_plan(participants, request["policy"])
    if len(plan) * 2 != len(cohort):
        raise BusinessError("Pairing result does not cover the complete cohort", 409, code="pairing")

    conn.execute(
        "INSERT INTO pair_lessons (record_id, day, policy, cohort_digest, member_count, created_by_role) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (lesson_id, request["day"], request["policy"], cohort_digest, len(cohort), role),
    )
    for index, pair in enumerate(plan, start=1):
        pair_id = _pair_id(lesson_id, index)
        pair_a = pair["a"]
        pair_b = pair["b"]
        conn.execute(
            "INSERT INTO pair_assignments "
            "(record_id, lesson_id, pair_index, member_a, member_b, teaches_a_route_id, teaches_b_route_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                pair_id, lesson_id, index,
                pair_a["member_id"], pair_b["member_id"],
                pair_a["topped_route"]["route_id"], pair_b["topped_route"]["route_id"],
            ),
        )
        for participant, relation, side in (
            (pair_a, pair["a_relation"], "a"),
            (pair_b, pair["b_relation"], "b"),
        ):
            conn.execute(
                "INSERT INTO pair_members "
                "(pair_id, lesson_id, member_id, side, teaches_route_id, learns_route_id, need_kind, need_color) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pair_id, lesson_id, participant["member_id"], side,
                    participant["topped_route"]["route_id"],
                    relation["route"]["route_id"],
                    relation["need_kind"],
                    relation["route"]["color"],
                ),
            )

    lesson_row = conn.execute("SELECT * FROM pair_lessons WHERE record_id=?", (lesson_id,)).fetchone()
    return render_lesson(conn, lesson_row)


def get(conn, body, role):
    lesson_id = _lesson_id(body)
    row = conn.execute("SELECT * FROM pair_lessons WHERE record_id=?", (lesson_id,)).fetchone()
    if row is None:
        raise BusinessError("Unknown 课次配对确认", 404, code="not_found")
    return render_lesson(conn, row)


def list_records(conn, body, role):
    limit = body.get("limit", 25)
    after = body.get("after", "")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise BusinessError("limit must be an integer between 1 and 100", 400, code="input")
    if type(after) is not str or len(after) > 64:
        raise BusinessError("after must be a lesson record ID", 400, code="input")
    rows = conn.execute(
        "SELECT * FROM pair_lessons WHERE record_id>? ORDER BY record_id LIMIT ?",
        (after, limit + 1),
    ).fetchall()
    items = []
    for row in rows[:limit]:
        item = dict(row)
        item["pair_count"] = conn.execute(
            "SELECT COUNT(*) FROM pair_assignments WHERE lesson_id=?", (item["record_id"],),
        ).fetchone()[0]
        item["active_pair_count"] = conn.execute(
            "SELECT COUNT(*) FROM pair_assignments WHERE lesson_id=? AND status='active'",
            (item["record_id"],),
        ).fetchone()[0]
        items.append(item)
    return {"items": items, "next": rows[limit - 1]["record_id"] if len(rows) > limit else None}


def active_teaching(conn, member_id, day):
    """Return the current pair route that the partner should teach this day."""
    row = conn.execute(
        """
        SELECT pm.pair_id, pm.lesson_id, pm.need_kind, pm.learns_route_id
        FROM pair_members AS pm
        JOIN pair_assignments AS pa ON pa.record_id = pm.pair_id
        JOIN pair_lessons AS pl ON pl.record_id = pm.lesson_id
        WHERE pm.member_id=? AND pl.day=? AND pa.status='active'
        ORDER BY pl.created_at DESC, pa.pair_index ASC
        LIMIT 1
        """,
        (member_id, day),
    ).fetchone()
    if row is None:
        return None
    route_row = conn.execute(
        """
        SELECT r.record_id, r.move, r.grade, r.color, z.revision AS zone_revision
        FROM routes AS r JOIN zones AS z ON z.record_id=r.zone_id
        WHERE r.record_id=? AND r.status='ready' AND z.status='open'
        """,
        (row["learns_route_id"],),
    ).fetchone()
    member = conn.execute("SELECT min_grade, max_grade FROM members WHERE record_id=?", (member_id,)).fetchone()
    if route_row is None or member is None:
        return None
    if not member["min_grade"] <= route_row["grade"] <= member["max_grade"]:
        return None
    partner = conn.execute(
        "SELECT member_id FROM pair_members WHERE pair_id=? AND member_id<>? LIMIT 1",
        (row["pair_id"], member_id),
    ).fetchone()
    return {
        "route": route_row["record_id"],
        "move": route_row["move"],
        "grade": route_row["grade"],
        "zone_revision": route_row["zone_revision"],
        "color": route_row["color"],
        "pair_id": row["pair_id"],
        "lesson_id": row["lesson_id"],
        "partner_id": partner["member_id"] if partner else None,
        "need_kind": row["need_kind"],
    }


def dissolve_goal_incompatible_pairs(conn, member_id, min_grade, max_grade, revision):
    """Dissolve active pairs whose learned grade-3 line leaves the goal window."""
    rows = conn.execute(
        """
        SELECT pm.pair_id, pm.learns_route_id
        FROM pair_members AS pm
        JOIN pair_assignments AS pa ON pa.record_id=pm.pair_id
        WHERE pm.member_id=? AND pa.status='active'
        """,
        (member_id,),
    ).fetchall()
    dissolved = []
    for row in rows:
        route = conn.execute(
            """
            SELECT r.status AS route_status, r.grade, z.status AS zone_status
            FROM routes AS r LEFT JOIN zones AS z ON z.record_id=r.zone_id
            WHERE r.record_id=?
            """,
            (row["learns_route_id"],),
        ).fetchone()
        incompatible = (
            route is None
            or route["route_status"] != "ready"
            or route["zone_status"] != "open"
            or not min_grade <= route["grade"] <= max_grade
        )
        if incompatible:
            conn.execute(
                "UPDATE pair_assignments SET status='dissolved', dissolved_at=CURRENT_TIMESTAMP, "
                "dissolve_reason=? WHERE record_id=? AND status='active'",
                (f"goal_revision:{revision}", row["pair_id"]),
            )
            dissolved.append(row["pair_id"])
    return dissolved
