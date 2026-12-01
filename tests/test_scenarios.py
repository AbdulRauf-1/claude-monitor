"""Scenarios (v4) that the older tests didn't cover:

A11  a typed % that doesn't fit (typo) is listed and left out of the maths
A12  a laptop never shows more than its own account
B1   no 5-hour % seen anywhere: estimated from the weekly budget, never $
B2   a 5-hour reset time from /usage wins over a window guessed from messages
B3/4 guessed windows, history, each message counted once
B5   the account's 5-hour figure = reading + monitored use since

Run:  python -m unittest tests.test_scenarios -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))
import sim  # noqa: E402
import engine  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc


def laptop_over_account(report, slack=0.05):
    """[(account, kind, device, laptop %, account %)] where a laptop shows more
    than its whole account."""
    bad = []
    for aid, kinds in report["accounts"].items():
        for kind, w in kinds.items():
            acct = w.get("account_now_at_least")
            if acct is None:
                continue
            for d in w["devices"]:
                if d["percent"] is not None and d["percent"] > acct + slack:
                    bad.append((aid, kind, d["device_id"], d["percent"], acct))
    return bad


class TestNearTheLimit(unittest.TestCase):
    """cobalt, 2026-10-20: exact 90% at 05:19, then two laptops kept working.
    The pooled (low) budget turned that into "101%, limit reached" although
    the account wasn't blocked. Its own readings prove a larger budget, and
    an estimate alone never says "reached"."""

    def run_case(self, after_units, quiet_after=False):
        resets = datetime(2026, 10, 20, 13, 0, tzinfo=timezone.utc)
        start = resets - timedelta(days=7)
        t0, t1 = datetime(2026, 10, 19, 6, 54, tzinfo=timezone.utc), datetime(2026, 10, 20, 5, 19, tzinfo=timezone.utc)
        now = t1 + timedelta(hours=2, minutes=20)
        ev = []
        def spread(a, b, units, n=40):
            for i in range(n):
                ev.append(engine.Event("lap", "cobalt", a + (b - a) * (i + 0.5) / n, units / n))
        spread(start + timedelta(hours=1), t0, 2000.0)
        spread(t0, t1, 1027.5)
        spread(t1, (t1 + timedelta(minutes=40)) if quiet_after else now, after_units)
        rs = [engine.Reading("cobalt", "weekly", t0, 74.0, resets), engine.Reading("cobalt", "weekly", t1, 90.0, resets)]
        accounts = {"cobalt": engine.Account("cobalt", override_tier="max20")}
        return engine.compute(now, accounts, ev, rs, budget_override={"weekly": 5715.0 / 20})["accounts"]["cobalt"]["weekly"]

    def test_own_readings_raise_the_budget(self):
        w = self.run_case(300.0)
        self.assertTrue(w["budget_own"])
        self.assertAlmostEqual(w["budget"], 100 * 1027.5 / 17.0, delta=1.0)    # 16 points, +-0.5 each end
        self.assertFalse(w["over_limit"])
        # after the reading the account grows at its own measured pace (90 points for 3027.5 units this
        # window, 1.8x its plan's) - at most 1.5x the plan's
        self.assertTrue(w["own_rate"])
        self.assertGreater(90.0 / 3027.5, engine.OWN_RATE_CAP * 100.0 / w["budget"])
        self.assertAlmostEqual(w["account_now_at_least"], 90.0 + 300.0 * engine.OWN_RATE_CAP * 100.0 / w["budget"],
                               delta=0.3)

    def test_estimate_past_100_while_still_working_is_near_not_reached(self):
        w = self.run_case(632.0)
        self.assertFalse(w["over_limit"])
        self.assertTrue(w["near_limit"])
        self.assertEqual(w["account_now_at_least"], engine.NEAR_CAP)

    def test_blocked_account_goes_quiet_and_counts_as_reached(self):
        w = self.run_case(650.0, quiet_after=True)        # reaches 100% at the end of 40 min, then nothing for 1 h 40
        self.assertTrue(w["over_limit"])
        self.assertFalse(w["near_limit"])


class TestOwnPace(unittest.TestCase):
    """indigo, 2026-10-20: 0% at Monday's reset, exact 25% at 09:00 with only
    $986 from its monitored laptop (the rest: chat / another device). After
    the reading the site added $127 at the plan budget ($57 a point) and fell
    behind Claude's own figure. Its own pace ($39.4 a point) keeps up."""

    def case(self, before, after, budget_b=5715.0 / 20):
        start = datetime(2026, 10, 19, 7, 0, tzinfo=timezone.utc)
        resets = start + timedelta(days=7)
        t1 = datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc)
        now = t1 + timedelta(hours=1, minutes=35)
        ev = [engine.Event("rafe", "indigo", start + (t1 - start) * (i + 0.5) / 50, before / 50) for i in range(50)]
        ev += [engine.Event("rafe", "indigo", t1 + (now - t1) * (i + 0.5) / 10, after / 10) for i in range(10)]
        rs = [engine.Reading("indigo", "weekly", t1, 25.0, resets)]
        accounts = {"indigo": engine.Account("indigo", override_tier="max20")}
        return engine.compute(now, accounts, ev, rs, budget_override={"weekly": budget_b * 20 / engine.mult("weekly", "max20")})["accounts"]["indigo"]["weekly"]

    def test_outside_use_keeps_pace_after_the_reading(self):
        w = self.case(986.0, 127.0)
        self.assertTrue(w["own_rate"])
        # its own pace ($39.4 a point, 1.45x the plan's) - at most OWN_RATE_CAP x the plan's (1.25 since 2026-12-01)
        pace = min(25.0 / 986.0, engine.OWN_RATE_CAP * 100.0 / w["budget"])
        self.assertAlmostEqual(w["account_now_at_least"], 25.0 + 127.0 * pace, delta=0.05)    # ~27.8% (28.2% uncapped)
        self.assertGreater(w["account_now_at_least"], 25.0 + 127.0 * 100.0 / w["budget"] + 0.3)   # still ahead of the plan pace
        for d in w["devices"]:
            self.assertAlmostEqual(d["percent"], 100.0 * d["units"] / w["budget"], delta=1e-6)   # laptops: plan budget only

    def test_all_use_tracked_the_budget_is_used(self):
        w = self.case(1500.0, 127.0)          # its own pace is slower than the budget: the budget wins
        self.assertFalse(w["own_rate"])
        self.assertAlmostEqual(w["account_now_at_least"], max(25.0 + 100.0 * 127.0 / w["budget"], w["tracked_percent"]), delta=0.05)

    def test_too_little_to_measure_uses_the_budget(self):
        self.assertIsNone(engine.own_rate([(datetime(2026, 10, 20, tzinfo=timezone.utc), 0.0),
                                           (datetime(2026, 10, 20, 2, tzinfo=timezone.utc), 3.0)], None, "x"))


class TestWeekly(unittest.TestCase):

    def test_a12_live_case_laptop_never_above_its_account(self):
        """The case found on the live data (2026-10-17): one fully tracked
        Max 20x account (one laptop, typed 43%) and a shared Max 20x account
        whose small typed steps pulled the learned budget down until the first
        laptop showed 86% of an account at 43%."""
        now = datetime(2026, 10, 17, 11, 0, tzinfo=UTC)
        wk_i = datetime(2026, 10, 20, 13, 0, tzinfo=UTC)
        accounts = {"indigo": engine.Account("indigo", reported_tier="max20"),
                    "cobalt": engine.Account("cobalt", reported_tier="max20")}
        events, readings = [], []

        def use(dev, acct, t0, total, n=40, hours=10):
            for i in range(n):
                events.append(engine.Event(dev, acct, t0 + timedelta(hours=hours * i / n), total / n))

        start = wk_i - timedelta(days=7)
        use("pc", "indigo", start + timedelta(hours=2), 1373.0, hours=40)
        readings.append(engine.Reading("indigo", "weekly", start + timedelta(hours=50), 43.0, wk_i))
        # cobalt: tracked laptop small, typed readings 11 -> 15 -> 48 (others use it a lot)
        use("pc", "cobalt", start + timedelta(hours=60), 41.0, hours=4)
        readings.append(engine.Reading("cobalt", "weekly", start + timedelta(hours=59), 11.0, wk_i))
        readings.append(engine.Reading("cobalt", "weekly", start + timedelta(hours=65), 15.0, wk_i))
        use("pc", "cobalt", start + timedelta(hours=66), 535.0, hours=20)
        readings.append(engine.Reading("cobalt", "weekly", start + timedelta(hours=88), 48.0, wk_i))
        r = engine.compute(now, accounts, events, readings)
        self.assertEqual(laptop_over_account(r), [])
        indigo = r["accounts"]["indigo"]["weekly"]
        self.assertLessEqual(indigo["devices"][0]["percent"], 43.0 + 1e-6)
        cobalt = r["accounts"]["cobalt"]["weekly"]
        self.assertGreater(cobalt["not_tracked_percent"], 5.0)           # others on cobalt are visible
        # (2026-11-26) indigo's reading protects indigo's own laptop - no longer every account's budget
        self.assertTrue(indigo["budget_own"])

    def test_a12_random_fleets_never_show_a_laptop_above_its_account(self):
        for seed in range(8):
            f = sim.Fleet(seed=100 + seed, days=4)
            f.account("solo", "max20").user("a", [("solo", None)], hours=(9, 18), rate=5)
            f.type_readings("solo", hours=(10, 16))
            f.account("shared", "max20")
            f.user("b", [("shared", None)], hours=(10, 14), rate=2)
            for i, hrs in enumerate([(8, 20), (12, 23), (6, 11)]):
                f.user("o%d" % i, [("shared", None)], tracked=False, hours=hrs, rate=6)
            f.type_readings("shared", hours=(9, 11, 13, 15, 19))
            r = f.run().compute()
            self.assertEqual(laptop_over_account(r), [], "seed %d" % seed)

    def test_history_from_before_install_does_not_teach_the_budget(self):
        """A new laptop uploads months of history, all credited to the account
        it is signed in to at install - some of it really used another
        account. That history counts toward the laptop, but the budget must
        not learn from it (2026-10-19: it pushed B from 161 to 387)."""
        f = sim.Fleet(seed=5, days=4)
        f.account("a", "max20").user("lap", [("a", None)], hours=(9, 18), rate=5)
        f.type_readings("a", hours=(9, 11, 13, 15, 17))
        f.run()
        accounts, events, readings = f.engine_inputs()
        good = engine.compute(f.end, accounts, events, readings)
        # another laptop's history on ANOTHER account, wrongly credited to "a"
        install = f.start + timedelta(days=3)
        wrong = [engine.Event("newlap", "a", e.ts, e.units * 3) for e in events if e.ts < install]
        bad = engine.compute(f.end, accounts, events + wrong, readings)
        fixed = engine.compute(f.end, accounts, events + wrong, readings, learn_events=events)
        self.assertGreater(bad["fits"]["weekly"].budget, 1.5 * good["fits"]["weekly"].budget)
        self.assertAlmostEqual(fixed["fits"]["weekly"].budget, good["fits"]["weekly"].budget, delta=0.01)
        self.assertTrue(any(d["device_id"] == "newlap" for d in fixed["accounts"]["a"]["weekly"]["devices"]))

    def test_a11_typo_too_low_is_listed_and_left_out(self):
        f = sim.Fleet(seed=27, days=4)
        f.account("a", "max20").user("lap", [("a", None)], hours=(9, 18), rate=6)
        f.type_readings("a", hours=(9, 13, 18))
        f.run()
        good = f.compute()
        last = max((r for r in f.readings if r.account_id == "a"), key=lambda r: r.at)
        typo_at = last.at + timedelta(minutes=30)
        typo = engine.Reading("a", "weekly", typo_at, round(last.percent / 10), last.resets_at, True)
        bad = f.compute(typo=typo)
        listed = [x for x in bad["doubtful"] if x["at"] == typo_at]
        self.assertTrue(listed, "the typo is listed as doesn't fit")
        dp = lambda r: r["accounts"]["a"]["weekly"]["devices"][0]["percent"]
        self.assertAlmostEqual(dp(bad), dp(good), delta=0.02 * dp(good))
        self.assertEqual(laptop_over_account(bad), [])

    def test_a11_typo_too_high_is_listed(self):
        f = sim.Fleet(seed=28, days=4)
        f.account("a", "max20").user("lap", [("a", None)], hours=(9, 18), rate=6)
        f.type_readings("a", hours=(9, 13, 18))
        f.run()
        rs = sorted((r for r in f.readings if r.account_id == "a"), key=lambda r: r.at)
        mid = rs[len(rs) // 2]
        typo = engine.Reading("a", "weekly", mid.at + timedelta(minutes=5), min(mid.percent * 3 + 10, 99.0),
                              mid.resets_at, True)
        r = f.compute(typo=typo)
        self.assertIn(typo.at, [x["at"] for x in r["doubtful"]])
        self.assertEqual(r["accounts"]["a"]["weekly"]["reported"], rs[-1].percent)

    def test_a11_shared_account_readings_are_not_called_typos(self):
        """Readings on accounts used mostly by people without the monitor look
        small next to a solo account: they must not be flagged."""
        f = sim.Fleet(seed=2, days=4)
        f.account("shared", "max20")
        f.user("mine", [("shared", None)], hours=(10, 18), rate=4)
        for i, hrs in enumerate([(9, 17), (11, 20), (14, 23), (8, 12), (18, 24)]):
            f.user("o%d" % i, [("shared", None)], tracked=False, hours=hrs, rate=4)
        f.type_readings("shared", hours=(9, 13, 18))
        f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2, hours=(19, 23))
        r = f.run().compute()
        self.assertEqual(r["doubtful"], [])


def _rows(dev, acct, times, usd=1.0):
    return [(dev, acct, t, "claude-opus-4-1", 0, 0, 0, 0, usd) for t in times]


class TestFiveHour(unittest.TestCase):

    def test_b2_live_case_known_reset_wins(self):
        """Messages from 06:18; /usage at 10:20 says the window resets 14:20.
        The window guessed from 06:18 must stop at 09:20, and 09:20-14:20 is
        the current one."""
        d = datetime(2026, 10, 17, tzinfo=UTC)
        times = [d.replace(hour=6, minute=18), d.replace(hour=8), d.replace(hour=9, minute=40), d.replace(hour=10, minute=50)]
        known = [d.replace(hour=14, minute=20)]
        ws = store._five_hour_windows(_rows("pc", "cobalt", times), known, d - timedelta(days=1), d.replace(hour=11))
        self.assertEqual([(w["start"].hour, w["start"].minute, w["end"].hour, w["end"].minute, w["exact"]) for w in ws],
                         [(6, 18, 9, 20, False), (9, 20, 14, 20, True)])
        self.assertEqual([w["total"] for w in ws], [2.0, 2.0])

    def test_b2_typed_reset_minutes_apart_is_one_window(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        known = [d.replace(hour=14, minute=20), d.replace(hour=14, minute=35)]
        ws = store._five_hour_windows(_rows("pc", "a", [d.replace(hour=10)]), known, d - timedelta(days=1), d.replace(hour=11))
        self.assertEqual(len(ws), 1)

    def test_b3_known_window_open_now_listed_without_monitored_use(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        ws = store._five_hour_windows([], [d.replace(hour=14)], d - timedelta(days=1), d.replace(hour=11))
        self.assertEqual(len(ws), 1)
        self.assertTrue(ws[0]["exact"])

    def test_b4_guessed_windows_follow_each_other(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        times = [d.replace(hour=h) for h in (1, 3, 6, 7, 12)]
        ws = store._five_hour_windows(_rows("pc", "a", times), [], d - timedelta(days=1))
        self.assertEqual([(w["start"].hour, w["end"].hour) for w in ws], [(1, 6), (6, 11), (12, 17)])
        self.assertEqual(sum(w["total"] for w in ws), 5.0)


class TestStoreScenarios(unittest.TestCase):
    """store.build on the demo database (a scratch copy)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cum-scen-")
        cls.path = os.path.join(cls.tmp, "demo.db")
        os.environ["CUM_DB"] = cls.path
        os.environ["CUM_RELEASE_DIR"] = os.path.join(cls.tmp, "rel")
        import make_demo_db
        make_demo_db.build(cls.path, os.path.join(cls.tmp, "rel"))
        import db
        db.DB_PATH = cls.path
        cls.db = db

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def build(self):
        c = self.db.connect()
        try:
            store.invalidate()
            return store.build(c, datetime.now(UTC))
        finally:
            c.close()

    def test_e5_no_laptop_above_its_account_in_the_app_payload(self):
        s = self.build()
        for a in s["accounts"]:
            w = a["weekly"]
            if w["account_now_at_least"] is not None:
                for d in w["devices"]:
                    if d["percent"] is not None:
                        self.assertLessEqual(d["percent"], w["account_now_at_least"] + 0.05, a["name"])
            f = a.get("five_now")
            if f and f["account_now"] is not None:
                for did, p in f["devices"].items():
                    if p is not None:
                        self.assertLessEqual(p, f["account_now"] + 0.05, a["name"] + " 5h")

    def test_b5_account_five_hour_figure_is_reading_plus_use_since(self):
        s = self.build()
        for a in s["accounts"]:
            f = a.get("five_now")
            if f and f["reported"] is not None:
                self.assertGreaterEqual(f["account_now"], f["reported"])

    def test_b1_no_five_hour_reading_anywhere_gives_an_estimate_in_percent(self):
        c = self.db.connect()
        try:
            with c:
                c.execute("CREATE TABLE IF NOT EXISTS _keep AS SELECT * FROM limit_snapshots WHERE kind='5h'")
                c.execute("DELETE FROM limit_snapshots WHERE kind='5h'")
            store.invalidate()
            s = store.build(c, datetime.now(UTC))
            self.assertEqual(s["fits"]["5h"]["source"], "estimate")
            self.assertAlmostEqual(s["fits"]["5h"]["budget"], s["fits"]["weekly"]["budget"] * store.FIVE_PER_WEEK)
            ws = [w for d in s["devices"] for w in d["five_hour"]]
            self.assertTrue(ws)
            for w in ws:
                tier = next(a["tier"] for a in s["accounts"] if a["account_id"] == w["account_id"])
                if w["no_limit"]:               # Ultra with no 5-hour % from Claude: no 5-hour limit (2026-11-02)
                    self.assertEqual(tier, "max20")
                    continue
                if tier:
                    self.assertIsNotNone(w["percent"])
                    self.assertTrue(w["estimate"])
        finally:
            with c:
                c.execute("INSERT INTO limit_snapshots SELECT * FROM _keep")
                c.execute("DROP TABLE _keep")
            c.close()

    def test_uploaded_history_learns_only_when_its_account_is_certain(self):
        """A laptop installed just now uploads its history. Messages the desktop
        app files under one account ("session") or that the account log covers
        ("log") are certain and teach the budget; "guess" ones and unmarked
        ones from older agents (before the install) don't. (2026-10-19: Alan's
        certain morning use was left out, so indigo's laptops showed 15% while
        its fresh reading said 11%.)"""
        c = self.db.connect()
        try:
            with c:
                c.execute("UPDATE devices SET first_seen=? WHERE device_id='alan'", (self.db.now_iso(),))
            fits = {}
            for how in (None, "guess", "session"):
                with c:
                    c.execute("UPDATE usage_events SET acct_src=? WHERE device_id='alan'", (how,))
                store.invalidate()
                s = store.build(c, datetime.now(UTC))
                fits[how] = s["fits"]["weekly"]["budget"]
                if how == "session":
                    self.test_e5_no_laptop_above_its_account_in_the_app_payload()
            self.assertEqual(fits[None], fits["guess"])              # neither teaches the budget
            self.assertNotEqual(fits["session"], fits["guess"])      # certain history does
        finally:
            with c:
                c.execute("UPDATE usage_events SET acct_src=NULL WHERE device_id='alan'")
            c.close()

    def test_a11_doubtful_reading_is_marked_with_its_id(self):
        c = self.db.connect()
        try:
            row = c.execute("SELECT * FROM limit_snapshots WHERE account_id='indigo' AND kind='weekly' "
                            "ORDER BY captured_at DESC LIMIT 1").fetchone()
            at = self.db.parse(row["captured_at"]) + timedelta(minutes=1)
            rid = None
            self.db.insert_snapshot(c, "dashboard-entry", self.db.iso(at), None,
                                    [{"label": "Weekly - all models", "percentUsed": max(round(row["percent_used"] / 10), 1),
                                      "resetsAt": row["resets_at"]}], "indigo")
            rid = c.execute("SELECT id FROM limit_snapshots WHERE captured_at=? AND account_id='indigo'",
                            (self.db.iso(at),)).fetchone()["id"]
            s = self.build()
            self.assertIn(rid, [x["id"] for x in s["doubtful"]])
            r = next(x for a in s["accounts"] if a["account_id"] == "indigo" for x in a["readings"] if x["id"] == rid)
            self.assertTrue(r["doubtful"])
        finally:
            if rid:
                with c:
                    c.execute("DELETE FROM limit_snapshots WHERE id=?", (rid,))
            c.close()


if __name__ == "__main__":
    unittest.main()
