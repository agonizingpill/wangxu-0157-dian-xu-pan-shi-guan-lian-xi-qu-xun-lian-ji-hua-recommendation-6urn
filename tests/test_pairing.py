import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from runtime import storage
from runtime.dispatch import invoke
from runtime.errors import BusinessError
from domain import classroom, pairing
from tests.support import ServiceCase


IDS = classroom.MEMBER_IDS
LESSON = classroom.LESSON_ID

EXPECTED_PAIRS = [
    ("cls-blue-01", "cls-green-03"),
    ("cls-green-01", "cls-orange-02"),
    ("cls-green-02", "cls-orange-03"),
    ("cls-orange-01", "cls-white-03"),
    ("cls-white-01", "cls-blue-02"),
    ("cls-white-02", "cls-blue-03"),
    ("cls-blue-04", "cls-orange-04"),
    ("cls-blue-05", "cls-orange-05"),
    ("cls-green-04", "cls-white-04"),
    ("cls-green-05", "cls-white-05"),
]

EXPECTED_KINDS = {
    "cls-blue-01": "wanted",
    "cls-green-03": "exchange",
    "cls-green-01": "wanted",
    "cls-orange-02": "exchange",
    "cls-green-02": "wanted",
    "cls-orange-03": "exchange",
    "cls-orange-01": "wanted",
    "cls-white-03": "exchange",
    "cls-white-01": "wanted",
    "cls-blue-02": "exchange",
    "cls-white-02": "wanted",
    "cls-blue-03": "exchange",
    "cls-blue-04": "difficulty",
    "cls-orange-04": "difficulty",
    "cls-blue-05": "difficulty",
    "cls-orange-05": "difficulty",
    "cls-green-04": "difficulty",
    "cls-white-04": "difficulty",
    "cls-green-05": "difficulty",
    "cls-white-05": "difficulty",
}


class PairingTests(ServiceCase):
    def load_classroom(self):
        with storage.transaction(self.database) as conn:
            classroom.load(conn)

    def body(self, lesson_id=LESSON, policy="balanced"):
        return {"record_id": lesson_id, "day": classroom.DAY_TODAY, "member_ids": IDS, "policy": policy}

    def pair_map(self, result):
        pairs = {}
        for pair in result["pairs"]:
            first, second = pair["members"]
            pairs[(first["member_id"], second["member_id"])] = pair
            pairs[(second["member_id"], first["member_id"])] = pair
        return pairs

    def test_balanced_recommendation_is_complete_deterministic_and_explained(self):
        self.load_classroom()
        preview = invoke(
            "recommend-pairs",
            {"day": classroom.DAY_TODAY, "member_ids": IDS, "policy": "balanced"},
            "viewer",
            self.database,
        )
        self.assertEqual(preview["pair_count"], 10)
        self.assertEqual(preview["member_count"], 20)
        self.assertEqual(preview["summary"], {"wanted": 6, "difficulty": 8, "exchange": 6})
        self.assertEqual(
            [(p["members"][0]["member_id"], p["members"][1]["member_id"]) for p in preview["pairs"]],
            EXPECTED_PAIRS,
        )

        result = invoke("confirm-pairing", self.body(), "operator", self.database)
        self.assertEqual(result["record_id"], LESSON)
        self.assertEqual(result["pair_count"], 10)
        self.assertEqual(result["active_pair_count"], 10)
        self.assertEqual(result["state"], "confirmed")
        self.assertEqual(
            [(p["members"][0]["member_id"], p["members"][1]["member_id"]) for p in result["pairs"]],
            EXPECTED_PAIRS,
        )

        seen = []
        for pair in result["pairs"]:
            members = pair["members"]
            self.assertEqual(len(members), 2)
            self.assertNotEqual(members[0]["member_id"], members[1]["member_id"])
            self.assertEqual(members[0]["learns"]["route_id"], members[1]["teaches"]["route_id"])
            self.assertEqual(members[1]["learns"]["route_id"], members[0]["teaches"]["route_id"])
            self.assertNotEqual(members[0]["teaches"]["route_id"], members[1]["teaches"]["route_id"])
            for member in members:
                seen.append(member["member_id"])
                self.assertEqual(member["learns"]["grade"], 3)
                self.assertEqual(member["need_kind"], EXPECTED_KINDS[member["member_id"]])
        self.assertEqual(sorted(seen), sorted(IDS))

        # The read-only preview did not create a lesson record.
        listing = invoke("list-pairings", {"limit": 100}, "operator", self.database)
        self.assertEqual([item["record_id"] for item in listing["items"]], [LESSON])

    def test_confirmation_retry_is_idempotent(self):
        self.load_classroom()
        first = invoke("confirm-pairing", self.body(), "operator", self.database)
        second = invoke("confirm-pairing", self.body(), "operator", self.database)
        self.assertEqual(first["pairs"], second["pairs"])
        self.assertEqual(first["summary"], second["summary"])

        with storage.transaction(self.database, write=False) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM pair_lessons WHERE record_id=?", (LESSON,)).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM pair_assignments WHERE lesson_id=?", (LESSON,)).fetchone()[0],
                10,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM pair_members WHERE lesson_id=?", (LESSON,)).fetchone()[0],
                20,
            )

    def test_two_coaches_concurrent_confirmation_returns_same_ten_pairs(self):
        self.load_classroom()
        body = self.body("cls-lesson-concurrent")
        barrier = threading.Barrier(2)

        def submit():
            barrier.wait(timeout=5)
            return invoke("confirm-pairing", body, "operator", self.database)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(submit) for _ in range(2)]
            results = [future.result(timeout=10) for future in futures]

        pair_signatures = [
            [(p["pair_id"], [(m["member_id"], m["need_kind"]) for m in p["members"]]) for p in result["pairs"]]
            for result in results
        ]
        self.assertEqual(pair_signatures[0], pair_signatures[1])
        self.assertEqual(results[0]["pair_count"], 10)
        self.assertEqual(results[1]["active_pair_count"], 10)

        queried = invoke("get-pairing", {"record_id": "cls-lesson-concurrent"}, "viewer", self.database)
        self.assertEqual(
            [(p["members"][0]["member_id"], p["members"][1]["member_id"]) for p in queried["pairs"]],
            [(a, b) for a, b in EXPECTED_PAIRS],
        )
        with storage.transaction(self.database, write=False) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM pair_lessons WHERE record_id='cls-lesson-concurrent'"
                ).fetchone()[0],
                1,
            )

    def test_viewer_cannot_confirm(self):
        self.load_classroom()
        with self.assertRaises(BusinessError) as rejected:
            invoke("confirm-pairing", self.body("cls-lesson-forbidden"), "viewer", self.database)
        self.assertEqual(rejected.exception.status, 403)
        self.assertEqual(rejected.exception.code, "forbidden")

    def test_every_personal_recommendation_is_partner_line(self):
        self.load_classroom()
        invoke("confirm-pairing", self.body(), "operator", self.database)
        lesson = invoke("get-pairing", {"record_id": LESSON}, "viewer", self.database)
        expected_route = {}
        expected_partner = {}
        for pair in lesson["pairs"]:
            first, second = pair["members"]
            expected_route[first["member_id"]] = first["learns"]["route_id"]
            expected_route[second["member_id"]] = second["learns"]["route_id"]
            expected_partner[first["member_id"]] = second["member_id"]
            expected_partner[second["member_id"]] = first["member_id"]

        plan_for_member = {
            classroom.MEMBER_ID[(color, index)]: classroom.PLAN_ID[(color, index)]
            for color in classroom.COLORS for index in range(1, 6)
        }
        for member_id in IDS:
            result = invoke(
                "recommend-practice",
                {"record_id": plan_for_member[member_id]},
                "viewer",
                self.database,
            )
            self.assertEqual(result["candidates"][0]["route"], expected_route[member_id])
            self.assertEqual(result["pair_teaching"]["partner_id"], expected_partner[member_id])

    def test_goal_revision_dissolves_one_pair_and_retry_does_not_rematch(self):
        self.load_classroom()
        invoke("confirm-pairing", self.body(), "operator", self.database)

        changed = classroom.CHANGED_MEMBER
        partner = classroom.CHANGED_PARTNER
        self.assertEqual(changed, "cls-blue-05")
        self.assertEqual(partner, "cls-orange-05")

        revised = invoke(
            "revise-goals",
            {"record_id": changed, "expected": 1, "min_grade": 4, "max_grade": 4},
            "operator",
            self.database,
        )
        self.assertEqual(revised["revision"], 2)

        current = invoke("get-pairing", {"record_id": LESSON}, "viewer", self.database)
        self.assertEqual(current["state"], "partial")
        self.assertEqual(current["active_pair_count"], 9)
        self.assertEqual(current["dissolved_pair_count"], 1)
        dissolved = next(pair for pair in current["pairs"] if pair["index"] == 8)
        self.assertEqual(dissolved["status"], "dissolved")
        self.assertEqual(dissolved["dissolve_reason"], "goal_revision:2")
        self.assertEqual({m["member_id"] for m in dissolved["members"]}, {changed, partner})
        self.assertTrue(all(pair["status"] == "active" for pair in current["pairs"] if pair["index"] != 8))

        # Retrying the original confirmation is idempotent and does not rebuild P08.
        retried = invoke("confirm-pairing", self.body(), "operator", self.database)
        self.assertEqual(retried["active_pair_count"], 9)
        self.assertEqual(
            next(pair for pair in retried["pairs"] if pair["index"] == 8)["status"],
            "dissolved",
        )
        with storage.transaction(self.database, write=False) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM pair_assignments WHERE lesson_id=?", (LESSON,)).fetchone()[0],
                10,
            )
            active_members = {
                row[0]
                for row in conn.execute(
                    """
                    SELECT pm.member_id FROM pair_members pm
                    JOIN pair_assignments pa ON pa.record_id=pm.pair_id
                    WHERE pm.lesson_id=? AND pa.status='active'
                    """,
                    (LESSON,),
                )
            }
        self.assertNotIn(changed, active_members)
        self.assertNotIn(partner, active_members)
        self.assertEqual(len(active_members), 18)

        # The changed member's ordinary recommendation now filters all grade-3 lines out.
        changed_plan = invoke(
            "recommend-practice", {"record_id": classroom.PLAN_ID[("blue", 5)]}, "viewer", self.database
        )
        self.assertEqual(changed_plan["candidates"], [])
        self.assertEqual(changed_plan["unfilled"], 1)
        self.assertNotIn("pair_teaching", changed_plan)

        # The dissolved partner returns to the ordinary personal recommendation.
        partner_plan = invoke(
            "recommend-practice", {"record_id": classroom.PLAN_ID[("orange", 5)]}, "viewer", self.database
        )
        self.assertNotIn("pair_teaching", partner_plan)
        self.assertEqual(partner_plan["candidates"][0]["route"], classroom.ROUTE_ID["white"])

        # A remaining pair receives exactly the route its partner teaches.
        paired_plan = invoke(
            "recommend-practice", {"record_id": classroom.PLAN_ID[("blue", 1)]}, "viewer", self.database
        )
        self.assertEqual(paired_plan["candidates"][0]["route"], classroom.ROUTE_ID["green"])
        self.assertEqual(paired_plan["pair_teaching"]["partner_id"], "cls-green-03")
        self.assertEqual(paired_plan["pair_teaching"]["need_kind"], "wanted")

    def test_five_first_pairings_median_is_below_40_milliseconds(self):
        self.load_classroom()
        times_ms = []
        for index in range(5):
            body = self.body(f"cls-lesson-bench-{index}")
            started = time.perf_counter()
            result = invoke("confirm-pairing", body, "operator", self.database)
            elapsed_ms = (time.perf_counter() - started) * 1000
            times_ms.append(elapsed_ms)
            self.assertEqual(result["pair_count"], 10)
        median_ms = statistics.median(times_ms)
        self.assertLess(median_ms, 40.0, f"five pairing times={times_ms}")

    def test_pure_planner_is_fast_and_policy_changes_archetypes(self):
        self.load_classroom()
        with storage.transaction(self.database, write=False) as conn:
            snapshot = pairing.load_snapshot(conn, IDS)
        started = time.perf_counter()
        balanced = pairing.build_plan(snapshot["participants"], "balanced")
        balanced_ms = (time.perf_counter() - started) * 1000
        self.assertLess(balanced_ms, 40.0)
        self.assertEqual(len(balanced), 10)

        difficulty = pairing.build_plan(snapshot["participants"], "difficulty-first")
        summary = pairing._summarize(difficulty)[0]
        self.assertEqual(summary["difficulty"], 20)
        self.assertEqual(summary["wanted"], 0)

        wanted_first = pairing.build_plan(snapshot["participants"], "wanted-first")
        summary = pairing._summarize(wanted_first)[0]
        self.assertEqual(summary["wanted"], 10)
        self.assertEqual(summary["difficulty"], 0)
