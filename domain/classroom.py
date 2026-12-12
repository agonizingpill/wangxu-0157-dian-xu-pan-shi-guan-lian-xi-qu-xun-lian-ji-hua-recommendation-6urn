"""Deterministic 20-person dual-teaching classroom fixture.

The narrative is stored as ordinary business records rather than as a separate
pairing-only snapshot: one open wall, four grade-3 routes, twenty goal-3
members, one completed and one attempted receipt per member yesterday, and one
personal rotation plan for today.
"""
from domain import members, practice, routes, session as sessions, zones

WALL_ID = "cls-zone-wall"
DAY_YESTERDAY = 8
DAY_TODAY = 9

COLORS = ("blue", "green", "orange", "white")
COLOR_MOVE = {
    "blue": "balance",
    "green": "footwork",
    "orange": "reach",
    "white": "traverse",
}
# Each color group's registered action for today is on the next color line.
WANT_MOVE = {
    "blue": "footwork",
    "green": "reach",
    "orange": "traverse",
    "white": "balance",
}
# Yesterday's unfinished attempt was the color two steps forward.
FAILED_COLOR = {
    "blue": "orange",
    "green": "white",
    "orange": "blue",
    "white": "green",
}
ROUTE_ID = {color: f"cls-route-{color}" for color in COLORS}
MEMBER_ID = {
    (color, index): f"cls-{color}-{index:02d}"
    for color in COLORS
    for index in range(1, 6)
}
MEMBER_IDS = [MEMBER_ID[(color, index)] for color in COLORS for index in range(1, 6)]
PLAN_ID = {
    (color, index): f"cls-plan-{color}-{index:02d}"
    for color in COLORS
    for index in range(1, 6)
}
LESSON_ID = "cls-lesson-20261212"
CHANGED_MEMBER = MEMBER_ID[("blue", 5)]
CHANGED_PARTNER = MEMBER_ID[("orange", 5)]


def load(conn):
    """Insert the classroom records idempotently in the caller's transaction."""
    zones.create(conn, {
        "record_id": WALL_ID,
        "name": "互教墙",
        "area": "vertical",
        "capacity": 20,
        "status": "open",
    }, "operator")

    for color in COLORS:
        routes.create(conn, {
            "record_id": ROUTE_ID[color],
            "zone_id": WALL_ID,
            "move": COLOR_MOVE[color],
            "grade": 3,
            "color": color,
            "status": "ready",
        }, "operator")

    for color in COLORS:
        for index in range(1, 6):
            member_id = MEMBER_ID[(color, index)]
            members.create(conn, {
                "record_id": member_id,
                "nickname": f"{'蓝绿橙白'[COLORS.index(color)]}组{index:02d}",
                "min_grade": 3,
                "max_grade": 3,
                # The member's registered today action is the next color's move.
                "preferred": WANT_MOVE[color],
            }, "operator")

            practice.create(conn, {
                "record_id": f"cls-p-{color}-done-{index:02d}",
                "member_id": member_id,
                "route_id": ROUTE_ID[color],
                "day": DAY_YESTERDAY,
                "outcome": "completed",
            }, "operator")
            practice.create(conn, {
                "record_id": f"cls-p-{color}-fail-{index:02d}",
                "member_id": member_id,
                "route_id": ROUTE_ID[FAILED_COLOR[color]],
                "day": DAY_YESTERDAY,
                "outcome": "attempted",
            }, "operator")

            sessions.create(conn, {
                "record_id": PLAN_ID[(color, index)],
                "member_id": member_id,
                "day": DAY_TODAY,
                "limit_count": 1,
                "rotation": "preferred",
            }, "operator")

    return {
        "zone_id": WALL_ID,
        "route_ids": [ROUTE_ID[color] for color in COLORS],
        "member_ids": MEMBER_IDS,
        "plan_ids": [PLAN_ID[key] for key in PLAN_ID],
        "lesson_id": LESSON_ID,
    }


def confirmation_body(policy="balanced"):
    return {
        "record_id": LESSON_ID,
        "day": DAY_TODAY,
        "member_ids": MEMBER_IDS,
        "policy": policy,
    }
