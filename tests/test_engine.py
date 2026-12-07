"""Engine v3 scenarios: every one compares the engine with the simulated truth.

Run:  python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim  # noqa: E402
import engine  # noqa: E402


def dev_pct(report, acct, device, kind="weekly"):
    w = report["accounts"][acct][kind]
    d = next((x for x in w["devices"] if x["device_id"] == device), None)
    return d["percent"] if d else None


class Close:
    """Relative tolerance with an absolute floor for small numbers."""

    def assertNear(self, got, want, rel=0.10, abs_=0.3, msg=""):
        self.assertIsNotNone(got, msg or "no value")
        self.assertLessEqual(abs(got - want), max(rel * abs(want), abs_),
                             "%s got %.2f want %.2f" % (msg, got, want))


class TestEngine(unittest.TestCase, Close):

    # 1 -------------------------------------------------------------------
    def test_solo_account_terminal_readings_exact(self):
        """One laptop alone on a Max 20x account, terminal readings."""
        f = sim.Fleet(seed=1, days=4)
        f.account("solo", "max20").user("lap", [("solo", None)], terminal=True, rate=5)
        r = f.run().compute()
        self.assertNear(r["fits"]["weekly"].budget, f.b["weekly"], rel=0.05)      # the Pro week
        self.assertNear(dev_pct(r, "solo", "lap"), f.true_percent("solo", "weekly", f.end, "lap"), rel=0.05)
        self.assertEqual(r["accounts"]["solo"]["weekly"]["status"], "calculated")
        self.assertLess(r["accounts"]["solo"]["weekly"]["not_tracked_percent"], 0.5)

    # 2 -------------------------------------------------------------------
    def test_shared_account_with_untracked_people(self):
        """Your laptop + 5 people without the agent on a Max 20x account, typed
        readings only there. The budget comes from elsewhere in the fleet (a
        solo Pro laptop in a terminal), and your laptop's % is still right."""
        f = sim.Fleet(seed=2, days=4)
        f.account("shared", "max20")
        f.user("mine", [("shared", None)], hours=(10, 18), rate=4)
        for i, hrs in enumerate([(9, 17), (11, 20), (14, 23), (8, 12), (18, 24)]):
            f.user("other%d" % i, [("shared", None)], tracked=False, hours=hrs, rate=4)
        f.type_readings("shared", hours=(9, 13, 18))
        f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2, hours=(19, 23))
        r = f.run().compute()
        self.assertNear(dev_pct(r, "shared", "mine"), f.true_percent("shared", "weekly", f.end, "mine"), rel=0.10)
        w = r["accounts"]["shared"]["weekly"]
        last = w["reported_at"]
        true_untracked = f.true_percent("shared", "weekly", last) - f.true_percent("shared", "weekly", last, "mine")
        self.assertNear(w["not_tracked_percent"], true_untracked, rel=0.10, abs_=1.5)

    # 3 -------------------------------------------------------------------
    def test_plan_detected_without_being_told(self):
        """A Max 5x account nobody reports a plan for, fully tracked, one of
        its two users in a terminal (precise readings): detected as Max 5x."""
        f = sim.Fleet(seed=3, days=4)
        f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=4)
        f.account("five", "max5", reported=False)
        f.user("a", [("five", None)], hours=(9, 17), rate=4, terminal=True)
        f.user("b", [("five", None)], hours=(12, 21), rate=3, opus_share=0.3)
        r = f.run().compute()
        t = r["tiers"]["five"]
        self.assertEqual((t.tier, t.source), ("max5", "detected"))
        self.assertEqual(t.confidence, "high")
        self.assertEqual(r["accounts"]["five"]["weekly"]["status"], "calculated_plan_detected")
        for dev in ("a", "b"):
            self.assertNear(dev_pct(r, "five", dev), f.true_percent("five", "weekly", f.end, dev), rel=0.12, msg=dev)

    def test_typed_only_plan_left_unknown_not_guessed(self):
        """Same account but only typed readings: a clean Max 5x and a shared
        Max 20x look alike, so the engine says 'at least Max 5x' and waits."""
        f = sim.Fleet(seed=3, days=4)
        f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=4)
        f.account("five", "max5", reported=False)
        f.user("a", [("five", None)], hours=(9, 17), rate=4)
        f.user("b", [("five", None)], hours=(12, 21), rate=3, opus_share=0.3)
        f.type_readings("five", hours=(9, 13, 18, 22))
        r = f.run().compute()
        t = r["tiers"]["five"]
        self.assertIn(t.tier, (None, "max5"))
        if t.tier is None:
            self.assertEqual(t.at_least, "max5")
            self.assertEqual(r["accounts"]["five"]["weekly"]["status"], "not_measured")

    # 4 -------------------------------------------------------------------
    def test_laptop_switching_accounts(self):
        """A laptop on indigo until day 2, then cobalt; both shared."""
        f = sim.Fleet(seed=4, days=4)
        switch = f.start + timedelta(days=2, hours=1)
        f.account("indigo", "max20").account("cobalt", "max20")
        f.user("me", [("indigo", None), ("cobalt", switch)], hours=(9, 19), rate=5)
        f.user("x", [("indigo", None)], tracked=False, hours=(10, 20), rate=3)
        f.user("y", [("cobalt", None)], tracked=False, hours=(13, 23), rate=3)
        f.type_readings("indigo", hours=(9, 14, 19)).type_readings("cobalt", hours=(9, 14, 19))
        f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2, hours=(20, 24))
        r = f.run().compute()
        for acct in ("indigo", "cobalt"):
            self.assertNear(dev_pct(r, acct, "me"), f.true_percent(acct, "weekly", f.end, "me"), rel=0.10, msg=acct)
        runs = [a for a, _, _ in r["devices"]["me"]["switches"]]
        self.assertEqual(runs, ["indigo", "cobalt"])
        self.assertIn("indigo", r["devices"]["me"]["accounts"])
        self.assertIn("cobalt", r["devices"]["me"]["accounts"])

    # 5 -------------------------------------------------------------------
    def test_typo_in_a_reading_is_ignored(self):
        f = sim.Fleet(seed=5, days=4)
        f.account("solo", "max20").user("lap", [("solo", None)], rate=5)
        f.type_readings("solo", hours=(9, 13, 18))
        f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2)
        f.run()
        mid = f.start + timedelta(days=1, hours=15)
        resets = f.window("solo", "weekly", mid)[1]
        typo = engine.Reading("solo", "weekly", mid, 95.0, resets, True)   # meant 9.5
        good = f.compute()
        bad = f.compute(typo=typo)
        self.assertNear(dev_pct(bad, "solo", "lap"), dev_pct(good, "solo", "lap"), rel=0.02)
        self.assertLess(bad["accounts"]["solo"]["weekly"]["reported"], 90)

    # 6 -------------------------------------------------------------------
    def test_no_plan_known_anywhere_means_not_measured(self):
        f = sim.Fleet(seed=6, days=3)
        f.account("a", "max20", reported=False).user("lap", [("a", None)], rate=4)
        f.type_readings("a")
        r = f.run().compute()
        w = r["accounts"]["a"]["weekly"]
        self.assertEqual(w["status"], "not_measured")
        self.assertIsNone(dev_pct(r, "a", "lap"))
        self.assertGreater(w["tracked_units"], 0)

    # 7 -------------------------------------------------------------------
    def test_only_dirty_data_is_flagged_and_never_understates(self):
        """Every account shared with untracked people, typed readings only:
        the laptop's % may be too high, never too low, and it isn't 'high'."""
        f = sim.Fleet(seed=7, days=4)
        f.account("s1", "max20").account("s2", "max20")
        f.user("me", [("s1", None)], hours=(9, 18), rate=4)
        f.user("you", [("s2", None)], hours=(9, 18), rate=4)
        for i in range(4):
            f.user("u%d" % i, [("s1" if i % 2 else "s2", None)], tracked=False, hours=(8 + i, 20 + i), rate=4)
        f.type_readings("s1", hours=(10, 16)).type_readings("s2", hours=(10, 16))
        r = f.run().compute()
        truth = f.true_percent("s1", "weekly", f.end, "me")
        got = dev_pct(r, "s1", "me")
        self.assertGreaterEqual(got, truth * 0.95)
        self.assertNotEqual(r["accounts"]["s1"]["weekly"]["confidence"], "high")

    # 8 -------------------------------------------------------------------
    def test_weekly_reset_uses_the_new_window(self):
        f = sim.Fleet(seed=8, days=4)
        f.account("a", "max20", week_offset_h=24 * 5)       # resets on day 2 of the run
        f.user("lap", [("a", None)], rate=5)
        f.type_readings("a", hours=(9, 13, 18))
        f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2)
        r = f.run().compute()
        w = r["accounts"]["a"]["weekly"]
        self.assertEqual(w["resets_at"], f.window("a", "weekly", f.end)[1])
        self.assertNear(dev_pct(r, "a", "lap"), f.true_percent("a", "weekly", f.end, "lap"), rel=0.10)

    # 9 -------------------------------------------------------------------
    def test_opus_and_sonnet_users_counted_fairly(self):
        """Same message count, different models: Opus must count much more."""
        f = sim.Fleet(seed=9, days=4)
        f.account("t", "max20")
        f.user("opus", [("t", None)], rate=4, opus_share=1.0)
        f.user("sonnet", [("t", None)], rate=4, opus_share=0.0)
        f.type_readings("t", hours=(8, 12, 16, 20))
        f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2)
        r = f.run().compute()
        po, ps = dev_pct(r, "t", "opus"), dev_pct(r, "t", "sonnet")
        self.assertNear(po, f.true_percent("t", "weekly", f.end, "opus"), rel=0.10)
        self.assertNear(ps, f.true_percent("t", "weekly", f.end, "sonnet"), rel=0.10)
        self.assertGreater(po, 3 * ps)

    # 10 ------------------------------------------------------------------
    def test_five_hour_window_per_laptop(self):
        f = sim.Fleet(seed=10, days=2)
        f.account("a", "max20").user("lap", [("a", None)], terminal=True, rate=5, hours=(9, 23))
        r = f.run().compute()
        w = r["accounts"]["a"]["5h"]
        self.assertTrue(w["window_known"])
        self.assertNear(dev_pct(r, "a", "lap", "5h"), f.true_percent("a", "5h", f.end, "lap"), rel=0.08)

    # 11 ------------------------------------------------------------------
    def test_no_reading_yet_uses_rolling_window(self):
        """A laptop on an account nobody ever typed a reading for still gets a
        % (plan reported, B known from the fleet)."""
        f = sim.Fleet(seed=11, days=3)
        f.account("quiet", "max20").user("lap", [("quiet", None)], rate=4)
        f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2)
        r = f.run().compute()
        w = r["accounts"]["quiet"]["weekly"]
        self.assertFalse(w["window_known"])
        self.assertIsNone(w["reported"])
        self.assertIsNotNone(dev_pct(r, "quiet", "lap"))


    # 12 ------------------------------------------------------------------
    def test_shared_account_plan_not_guessed_too_small(self):
        """A Max 20x account shared with people without the agent, plan not
        reported: the engine must not call it Pro or Max 5x. Unknown (or Max
        20x) is fine; a smaller plan would inflate every laptop's %."""
        for seed in range(12, 18):
            f = sim.Fleet(seed=seed, days=4)
            f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=4)
            f.account("cobalt", "max20", reported=False)
            f.user("me", [("cobalt", None)], hours=(9, 18), rate=4)
            for i in range(5):
                f.user("p%d" % i, [("cobalt", None)], tracked=False, hours=(8 + i, 20 + i), rate=4)
            f.type_readings("cobalt", hours=(9, 13, 18))
            r = f.run().compute()
            t = r["tiers"]["cobalt"]
            # never DETECTED as a smaller plan; (v4.69) when it can't be told it counts as the smallest plan still
            # possible, marked "assumed" for a person to pick (the admin: "mark something first")
            self.assertTrue(t.tier == "max20" or (t.source == "assumed" and t.confidence == "low"),
                            "seed %d: %s %s" % (seed, t.tier, t.source))
            if t.source == "assumed":
                self.assertEqual(t.tier, t.at_least or "pro")


class TestHelpers(unittest.TestCase):

    def test_tier_text(self):
        self.assertEqual(engine.tier_from_text("default_claude_max_20x"), "max20")
        self.assertEqual(engine.tier_from_text("default_claude_max_5x"), "max5")
        self.assertEqual(engine.tier_from_text("claude_pro"), "pro")
        # Claude reports Pro as default_claude_ai (2026-10-30: Pro accounts looked "plan unknown")
        self.assertEqual(engine.tier_from_text("default_claude_ai"), "pro")
        self.assertIsNone(engine.tier_from_text(None))

    def test_the_plan_claude_reports_wins_over_one_set_by_hand(self):
        accts = {"a": engine.Account("a", reported_tier="max5", override_tier="pro"),
                 "b": engine.Account("b", override_tier="pro"),
                 "c": engine.Account("c")}
        t = engine.resolve_tiers(accts, [], {"weekly": None})
        self.assertEqual((t["a"].tier, t["a"].source), ("max5", "reported"))
        self.assertEqual((t["b"].tier, t["b"].source), ("pro", "override"))
        self.assertEqual((t["c"].tier, t["c"].source, t["c"].confidence), ("pro", "assumed", "low"))   # (v4.69)

    def test_non_decreasing_keeps_longest_run(self):
        from datetime import datetime, timezone
        t = lambda h: datetime(2026, 10, 12, h, tzinfo=timezone.utc)
        rs = [engine.Reading("a", "weekly", t(h), p, t(23)) for h, p in [(1, 5), (2, 7), (3, 70), (4, 8), (5, 9)]]
        self.assertEqual([r.percent for r in engine._non_decreasing(rs)], [5, 7, 8, 9])



class TestRedeemedReset(unittest.TestCase):
    """(v4.68, 2026-12-07) Claude lets a person redeem a weekly reset: the week goes back to 0% and keeps its reset
    time. cobalt: 97% on Thursday, a reset used, 33% on Sunday - one reading of Claude's own is enough."""

    def rs(self, auto):
        from datetime import datetime, timezone
        t0 = datetime(2026, 12, 1, 13, tzinfo=timezone.utc)
        end = t0 + timedelta(days=7)
        mk = lambda h, p: engine.Reading("cobalt", "weekly", t0 + timedelta(hours=h), p, end, whole=not auto, auto=auto)
        return [mk(20, 40.0), mk(60, 62.0), mk(70, 89.0), mk(79, 97.0), mk(136, 33.0)], end

    def test_claudes_own_newest_reading_is_a_reset(self):
        rs, end = self.rs(auto=True)
        w = engine.windows(rs)
        segs = sorted((k[3], v) for k, v in w.items())
        self.assertEqual(len(segs), 2)
        self.assertEqual([r.percent for r in segs[-1][1]], [33.0])
        self.assertTrue(all(k[2] == end for k in w))                  # the week still ends at its usual time

    def test_a_lone_typed_reading_is_not_trusted_alone(self):
        rs, end = self.rs(auto=False)
        w = engine.windows(rs)
        self.assertEqual(len(w), 1)                                    # a typo (33 for 93?) needs a second reading
        self.assertNotIn(33.0, [r.percent for v in w.values() for r in v])

    def test_a_second_typed_reading_confirms_it(self):
        rs, end = self.rs(auto=False)
        rs.append(engine.Reading("cobalt", "weekly", rs[-1].at + timedelta(hours=2), 35.0, end, whole=True))
        self.assertEqual(len(engine.windows(rs)), 2)


class TestAssumedPlan(unittest.TestCase):
    """(v4.69, 2026-12-07) an account Claude reports no plan for (a new account only seen through the desktop app)
    counts as Pro, marked assumed, until Claude reports it, its readings show it or a person picks it"""

    def test_an_unknown_plan_is_assumed_and_a_report_or_pick_wins(self):
        accts = {"new": engine.Account("new"), "rep": engine.Account("rep", reported_tier="max20"),
                 "set": engine.Account("set", override_tier="max5")}
        t = engine.resolve_tiers(accts, [], {"weekly": None})
        self.assertEqual((t["new"].tier, t["new"].source), ("pro", "assumed"))
        self.assertEqual((t["rep"].source, t["set"].source), ("reported", "override"))

    def test_an_assumed_plan_never_teaches_the_shared_budget(self):
        f = sim.Fleet(seed=31, days=4)
        f.account("ref", "pro").user("reflap", [("ref", None)], terminal=True, rate=3)
        f.account("ref2", "pro").user("reflap2", [("ref2", None)], terminal=True, rate=2)
        f.account("big", "max20", reported=False).user("biglap", [("big", None)], rate=4)
        f.type_readings("big", hours=(9, 13, 18))
        with_big = f.run().compute()
        self.assertNotEqual(with_big["tiers"]["ref"].source, "assumed")
        f2 = sim.Fleet(seed=31, days=4)
        f2.account("ref", "pro").user("reflap", [("ref", None)], terminal=True, rate=3)
        f2.account("ref2", "pro").user("reflap2", [("ref2", None)], terminal=True, rate=2)
        without = f2.run().compute()
        b1, b2 = with_big["fits"]["weekly"].budget, without["fits"]["weekly"].budget
        if with_big["tiers"]["big"].source == "assumed":
            self.assertAlmostEqual(b1, b2, delta=max(b2 * 0.02, 1e-6))



if __name__ == "__main__":
    unittest.main()
