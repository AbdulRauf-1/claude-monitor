"""Not tracked: when and how much of an account's use no monitored laptop
explains (2026-11-10, server/untracked.py).

Run:  python -m unittest tests.test_untracked -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import db  # noqa: E402
import engine  # noqa: E402
import store  # noqa: E402
import untracked  # noqa: E402
import weights  # noqa: E402

UTC = timezone.utc
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
B = 1000.0          # the account's weekly budget: $10 = 1 point


class Base(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "u.db")
        db.init()
        self.c = db.connect()

    def tearDown(self):
        self.c.close()
        db.DB_PATH = self.old
        weights.reset()
        store.invalidate()
        shutil.rmtree(self.dir, ignore_errors=True)

    def samples(self, pts, aid="a", fh=5.0):
        """pts: [(hours ago, weekly %)]"""
        db.insert_plan_usage(self.c, "d1", [{"t": db.iso(NOW - timedelta(hours=h)), "account_id": aid, "five_hour": fh,
                                             "seven_day": p} for h, p in pts])

    def run_(self, events, tier="pro", budget=B, plan_change=None, weekly=None):
        acc = [{"account_id": "a", "tier": tier, "weekly": dict({"budget": budget}, **(weekly or {})), "plan_change": plan_change}]
        ev = [engine.Event("d1", "a", NOW - timedelta(hours=h), usd) for h, usd in events]
        return untracked.compute(self.c, acc, ev, NOW).get("a")


class TestSteps(Base):

    def test_fully_explained_rises_leave_nothing(self):
        self.samples([(10, 0), (9, 2), (8, 5)])
        u = self.run_([(9.5, 20.0), (8.5, 30.0)])                 # $20 = 2 points, $30 = 3 points
        self.assertEqual(u["periods"], [])
        self.assertAlmostEqual(sum(h[1] for h in u["hours"]), 5.0, places=6)
        self.assertAlmostEqual(sum(h[2] for h in u["hours"]), 5.0, places=6)

    def test_a_rise_while_no_laptop_works_is_someone_else(self):
        self.samples([(10, 0), (9, 1), (8, 6), (7, 11), (6, 12)])
        u = self.run_([(9.5, 10.0), (6.5, 10.0)])                  # laptops only in the first and last hour
        self.assertEqual(len(u["periods"]), 1)
        p = u["periods"][0]
        self.assertTrue(p["idle"])
        self.assertEqual((p["points"], p["laptops"], p["not_tracked"]), (10.0, 0.0, 10.0))
        self.assertEqual((p["from"], p["to"]), (db.iso(NOW - timedelta(hours=9)), db.iso(NOW - timedelta(hours=7))))

    def test_a_rise_bigger_than_the_working_laptops_explain_is_busy(self):
        self.samples([(10, 0), (9, 4)])
        u = self.run_([(9.5, 20.0)])                                # 2 of 4 points
        self.assertEqual(len(u["periods"]), 1)
        self.assertFalse(u["periods"][0]["idle"])
        self.assertEqual(u["periods"][0]["not_tracked"], 2.0)

    def test_small_leftovers_are_not_listed(self):
        self.samples([(10, 0), (9, 1)])
        self.assertEqual(self.run_([(9.5, 4.0)])["periods"], [])  # 0.6 points left: under a point

    def test_a_reset_and_a_long_gap_say_nothing(self):
        # a drop is a new week; 20 h between samples is too long to say when
        self.samples([(40, 50), (39, 2), (19, 30), (18, 31)])
        u = self.run_([(18.5, 10.0)])
        self.assertEqual(u["periods"], [])
        self.assertAlmostEqual(sum(h[1] for h in u["hours"]), 1.0, places=6)
        # (2026-11-25) the 20 h gap isn't dropped any more: it is a gap - how much, not when
        self.assertEqual([(g["points"], g["laptops"], g["not_tracked"]) for g in u["gaps"]], [(28.0, 0.0, 28.0)])

    def test_a_blank_sample_is_not_a_reset(self):
        # the desktop app's blank 0 / 0 sample before it had the numbers
        db.insert_plan_usage(self.c, "d1", [{"t": db.iso(NOW - timedelta(hours=h)), "account_id": "a", "five_hour": f,
                                             "seven_day": p} for h, f, p in ((10, 5.0, 20.0), (9, 0.0, 0.0), (8, 5.0, 20.0), (7, 5.0, 21.0))])
        u = self.run_([(7.5, 10.0)])
        self.assertAlmostEqual(sum(h[1] for h in u["hours"]), 1.0, places=6)      # not +20 from the blank
        self.assertEqual(u["periods"], [])

    def test_newest_first_and_hours_add_up(self):
        self.samples([(30, 0), (29, 3), (28, 3), (5, 3), (4, 8)])
        u = self.run_([])
        self.assertEqual([p["points"] for p in u["periods"]], [5.0, 3.0])
        self.assertAlmostEqual(sum(h[1] for h in u["hours"]), 8.0, places=6)

    def test_a_long_step_is_spread_over_its_hours(self):
        self.samples([(10, 0), (6, 8)])
        u = self.run_([])
        self.assertEqual([round(h[1], 6) for h in u["hours"]], [2.0, 2.0, 2.0, 2.0])

    def test_the_budget_follows_the_plan_of_the_time(self):
        # Ultra until 5 h ago, Max now: a step before the change counts against Ultra's budget
        self.samples([(10, 0), (9, 1)])
        u = self.run_([(9.5, 60.0)], tier="max5", budget=engine.mult("weekly", "max5") * B,
                      plan_change={"from": "max20", "at": db.iso(NOW - timedelta(hours=5))})
        lap = sum(h[2] for h in u["hours"])
        self.assertAlmostEqual(lap, 100.0 * 60.0 / (engine.mult("weekly", "max20") * B), places=2)   # Ultra's budget then, not Max's

    def test_no_samples_or_no_plan_no_data(self):
        self.assertIsNone(self.run_([(1, 10.0)]))
        self.samples([(2, 0), (1, 1)])
        self.assertIsNone(self.run_([(1.5, 10.0)], tier=None))


class TestGapsAndWeekStarts(Base):
    """2026-11-25, the admin: "is the not tracked correct?" - the Not tracked page
    explained 1.7 points of indigo's week while its card said 40%: 50 points rose in
    a gap of more than 12 h, and every week's first rise had nothing to start from."""

    def test_a_long_gap_counts_how_much_not_when(self):
        self.samples([(30, 0), (10, 20), (9, 21)])
        u = self.run_([(20, 50.0), (9.5, 10.0)])                    # 5 points in the gap, 1 after
        self.assertEqual([(g["points"], g["laptops"], g["not_tracked"]) for g in u["gaps"]], [(20.0, 5.0, 15.0)])
        self.assertEqual((u["gaps"][0]["from"], u["gaps"][0]["to"]), (db.iso(NOW - timedelta(hours=30)), db.iso(NOW - timedelta(hours=10))))
        self.assertAlmostEqual(sum(h[1] for h in u["hours"]), 1.0, places=6)    # never spread over hours
        self.assertEqual(u["periods"], [])

    def test_every_week_starts_at_zero(self):
        # the week reset 20 h ago; Claude's first sample came 10 h later, already at 6%
        self.samples([(10, 6)])
        u = self.run_([(15, 20.0)], weekly={"window_start": db.iso(NOW - timedelta(hours=20)), "window_known": True})
        self.assertAlmostEqual(sum(h[1] for h in u["hours"]), 6.0, places=6)
        self.assertAlmostEqual(sum(h[2] for h in u["hours"]), 2.0, places=6)
        self.assertEqual([p["not_tracked"] for p in u["periods"]], [4.0])

    def test_a_step_across_a_reset_is_only_the_new_weeks_rise(self):
        # 20% in the old week, the reset 10 h ago, 25% in the new week: no drop between the
        # samples, but that is 25 new points from 0, not +5
        self.samples([(14, 20), (6, 25)])
        u = self.run_([], weekly={"window_start": db.iso(NOW - timedelta(hours=10)), "window_known": True})
        self.assertAlmostEqual(sum(h[1] for h in u["hours"]), 25.0, places=6)

    def test_a_reset_known_only_as_a_range(self):
        # the reset fell 30 - 24 h ago: an old week's 40% inside the range is no rise; the new
        # week's 8% is a gap counted from the earliest hour, the laptops too (never overstated)
        self.samples([(26, 40), (10, 8)])
        u = self.run_([(28, 20.0), (15, 10.0)], weekly={"window_start": db.iso(NOW - timedelta(hours=24)), "window_known": True,
                                                       "resets_range": [db.iso(NOW - timedelta(hours=30)), db.iso(NOW - timedelta(hours=24))]})
        self.assertEqual([(g["points"], g["laptops"], g["not_tracked"]) for g in u["gaps"]], [(8.0, 3.0, 5.0)])
        self.assertEqual(u["gaps"][0]["from"], db.iso(NOW - timedelta(hours=30)))
        self.assertEqual(sum(h[1] for h in u["hours"]), 0)


class TestFiveHourEstimate(unittest.TestCase):

    def w(self, exact):
        return {"start": NOW - timedelta(hours=2), "end": NOW + timedelta(hours=3), "about": False, "estimate": False,
                "account_now": 60.0, "reported": 40.0 if exact else None, "account_exact": exact,
                "dev_pct": {"d1": 30.0}, "dev_beyond": {}}

    def test_not_tracked_is_measured_only_at_claudes_reading(self):
        self.assertFalse(store._five_json(self.w(True), set(), NOW)["not_tracked_est"])
        x = store._five_json(self.w(False), set(), NOW)
        self.assertTrue(x["not_tracked_est"])
        self.assertEqual(x["not_tracked"], 30.0)


class TestInTheState(Base):

    def test_every_account_with_samples_has_it(self):
        db.upsert_account(self.c, {"id": "a", "email": "a@example.com", "plan": "default_claude_ai"})
        db.upsert_device(self.c, "d1", label="Lap", account_id="a")
        db.insert_events(self.c, "d1", [{"msg_id": "m%d" % i, "ts": db.iso(NOW - timedelta(hours=8 - i)), "usd": 5.0,
                                         "weighted": 5.0, "account_id": "a", "acct_src": "log", "model": "claude-opus-5"}
                                        for i in range(6)])
        self.samples([(9, 1), (8, 2), (7, 6), (6, 9), (5, 10)])
        with self.c:                                  # the owner's Pro budget (Setup), so the plan's limit is known
            self.c.execute("INSERT INTO settings(key, value) VALUES('budget_weekly', '1000')")
        s = store.build(self.c, NOW)
        a = next(x for x in s["accounts"] if x["account_id"] == "a")
        self.assertIsNotNone(a["untracked"])
        self.assertTrue(a["untracked"]["hours"])
        self.assertTrue(all(set(p) == {"from", "to", "points", "laptops", "not_tracked", "idle"} for p in a["untracked"]["periods"]))


if __name__ == "__main__":
    unittest.main()
