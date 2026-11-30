"""Use cases that go beyond the basic engine scenarios:
limits reached, usage beyond the limit, early resets, approximate typed
reset times, simultaneous accounts on one laptop, who used how much.

Run:  python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim  # noqa: E402
import engine  # noqa: E402
from test_engine import Close, dev_pct  # noqa: E402


def dev(report, acct, device, kind="weekly"):
    return next((x for x in report["accounts"][acct][kind]["devices"] if x["device_id"] == device), None)


def clean_ref(f):
    """A solo Pro laptop in a terminal: gives the fleet a clean budget."""
    return f.account("ref", "pro").user("reflap", [("ref", None)], terminal=True, rate=2, hours=(20, 24))


class TestUseCases(unittest.TestCase, Close):

    # UC4 -----------------------------------------------------------------
    def test_one_laptop_two_accounts_at_once(self):
        """Desktop app on cobalt, terminal Claude Code on indigo, same laptop,
        same hours: each account gets only its own share."""
        f = sim.Fleet(seed=21, days=4)
        f.account("indigo", "max20").account("cobalt", "max20")
        f.user("lap", [("cobalt", None)], hours=(9, 18), rate=4)                  # desktop app
        f.user("lap", [("indigo", None)], hours=(9, 18), rate=2, terminal=True)   # terminal
        f.user("other", [("cobalt", None)], tracked=False, hours=(10, 20), rate=3)
        f.type_readings("cobalt", hours=(9, 13, 18))
        clean_ref(f)
        r = f.run().compute()
        for acct in ("indigo", "cobalt"):
            self.assertNear(dev_pct(r, acct, "lap"), f.true_percent(acct, "weekly", f.end, "lap"), rel=0.10, msg=acct)
        self.assertEqual(set(r["devices"]["lap"]["accounts"]), {"indigo", "cobalt"})

    # UC5 / UC19 ------------------------------------------------------------
    def test_who_used_how_much_of_the_account(self):
        """Three tracked laptops + people without the agent on one account:
        each laptop's % and its share of everything used on the account."""
        f = sim.Fleet(seed=22, days=4)
        f.account("team", "max20")
        f.user("alan", [("team", None)], hours=(9, 17), rate=5)
        f.user("sara", [("team", None)], hours=(12, 20), rate=3, opus_share=0.5)
        f.user("oscar", [("team", None)], hours=(18, 23), rate=2)
        f.user("ghost", [("team", None)], tracked=False, hours=(10, 22), rate=3)
        f.type_readings("team", hours=(9, 13, 18, 22))
        clean_ref(f)
        r = f.run().compute()
        w = r["accounts"]["team"]["weekly"]
        total_true = f.true_percent("team", "weekly", f.end)
        for d in ("alan", "sara", "oscar"):
            true_pct = f.true_percent("team", "weekly", f.end, d)
            self.assertNear(dev_pct(r, "team", d), true_pct, rel=0.10, msg=d)
            self.assertNear(dev(r, "team", d)["share_of_account"], true_pct / total_true, rel=0.15, abs_=0.03,
                            msg=d + " share")
        # the account's % now is at least the last reading plus tracked use since
        self.assertGreaterEqual(w["account_now_at_least"] + 0.5, w["reported"])
        self.assertLessEqual(w["account_now_at_least"], total_true + 1.0)

    # UC7 -------------------------------------------------------------------
    def test_limit_reached_and_blocked(self):
        """A Pro account hits 100% and Claude blocks it (no extra usage).
        Readings stay at 100; laptops' % must not be understated and the
        pinned readings must not inflate the budget."""
        f = sim.Fleet(seed=23, days=4, b_week=40.0)
        f.account("small", "pro")
        f.user("lap", [("small", None)], hours=(9, 18), rate=5)
        f.type_readings("small", hours=(9, 12, 15, 18))
        f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=3)
        r = f.run().compute()
        w = r["accounts"]["small"]["weekly"]
        self.assertEqual(w["reported"], 100.0)
        self.assertTrue(w["over_limit"])
        self.assertLessEqual(r["fits"]["weekly"].budget, 40.0 * 1.05)
        self.assertNear(dev_pct(r, "small", "lap"), f.true_percent("small", "weekly", f.end, "lap"), rel=0.10)
        self.assertLess(dev(r, "small", "lap")["beyond_percent"], 3.0)    # blocked: ~nothing after 100%

    # UC8 -------------------------------------------------------------------
    def test_usage_beyond_the_limit_with_extra_usage(self):
        """Extra usage on: people keep working past 100% while /usage shows
        100. Each laptop's use beyond the limit is reported (as a minimum)."""
        f = sim.Fleet(seed=24, days=4, b_week=80.0)        # a small Pro week, so it is passed
        f.account("small", "pro", extra_usage=True)
        f.user("lap1", [("small", None)], hours=(9, 18), rate=5)
        f.user("lap2", [("small", None)], hours=(13, 22), rate=4)
        f.type_readings("small", hours=(9, 12, 15, 18, 21))
        f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=3)
        f.run()
        r = f.compute()
        w = r["accounts"]["small"]["weekly"]
        self.assertTrue(w["over_limit"])
        self.assertLessEqual(r["fits"]["weekly"].budget, 80.0 * 1.05)
        hit = f.limit_hit_at("small")
        self.assertIsNotNone(hit)
        self.assertLess(abs((w["limit_hit_at"] - hit).total_seconds()), 3600)    # within an hour
        for d in ("lap1", "lap2"):
            true_total = f.true_percent("small", "weekly", f.end, d)
            true_beyond = f.true_percent("small", "weekly", f.end, d, since=hit)
            self.assertNear(dev_pct(r, "small", d), true_total, rel=0.10, msg=d)
            self.assertNear(dev(r, "small", d)["beyond_percent"], true_beyond, rel=0.25, abs_=1.0, msg=d + " beyond")
            # share of everything the account used, past 100% included
            total_true = f.true_percent("small", "weekly", f.end)
            self.assertNear(dev(r, "small", d)["share_of_account"], true_total / total_true, rel=0.15, abs_=0.03,
                            msg=d + " share")
        # /usage shows 100 and so does the monitor (the admin, 2026-10-30); the use past it is in beyond_percent
        self.assertEqual(w["account_now_at_least"], 100.0)
        self.assertLessEqual(max(d["percent"] for d in w["devices"]), 100.0)

    # UC9 -------------------------------------------------------------------
    def test_early_reset_by_anthropic(self):
        """Anthropic resets the account's limits mid-week: the % drops and
        counting restarts. Laptops' % counts from the reset."""
        f = sim.Fleet(seed=25, days=4)
        reset = f.start + timedelta(days=2, hours=2)
        f.account("a", "pro", early_reset=reset)
        f.user("lap", [("a", None)], hours=(9, 22), rate=5)
        f.user("ghost", [("a", None)], tracked=False, hours=(10, 20), rate=3)
        f.type_readings("a", hours=(9, 13, 18))
        clean_ref(f)
        r = f.run().compute()
        w = r["accounts"]["a"]["weekly"]
        self.assertTrue(w["early_reset"])
        self.assertLess(abs((w["window_start"] - reset).total_seconds()), 12 * 3600)
        self.assertNear(dev_pct(r, "a", "lap"), f.true_percent("a", "weekly", f.end, "lap"), rel=0.25, abs_=0.6)

    # UC10 ------------------------------------------------------------------
    def test_typed_reset_times_off_by_minutes(self):
        """People type 'Mon 7:00 AM' for 06:59:59, sometimes off by up to an
        hour: all their readings still land in one window."""
        f = sim.Fleet(seed=26, days=4)
        f.account("a", "max20")
        f.user("lap", [("a", None)], hours=(9, 18), rate=5)
        f.type_readings("a", hours=(9, 13, 18), reset_error_min=60)
        clean_ref(f)
        r = f.run().compute()
        acct_windows = [k for k in engine.windows(f.engine_inputs()[2]) if k[0] == "a" and k[1] == "weekly"]
        self.assertEqual(len(acct_windows), 1)
        self.assertNear(dev_pct(r, "a", "lap"), f.true_percent("a", "weekly", f.end, "lap"), rel=0.10)

    # UC11 ------------------------------------------------------------------
    def test_typo_too_low_is_ignored(self):
        """A single reading typed too low (4 for 40) must not be taken as an
        early reset."""
        f = sim.Fleet(seed=27, days=4)
        f.account("a", "max20").user("lap", [("a", None)], hours=(9, 18), rate=6)
        f.type_readings("a", hours=(9, 13, 18))
        clean_ref(f)
        f.run()
        mid = f.start + timedelta(days=2, hours=15)
        resets = f.window("a", "weekly", mid)[1]
        good = f.compute()
        bad = f.compute(typo=engine.Reading("a", "weekly", mid, 0.0, resets, True))
        self.assertFalse(bad["accounts"]["a"]["weekly"]["early_reset"])
        self.assertNear(dev_pct(bad, "a", "lap"), dev_pct(good, "a", "lap"), rel=0.02)

    # UC17 ------------------------------------------------------------------
    def test_old_measurements_ignored_after_limits_change(self):
        """If Anthropic changes the limits, measurements older than 4 weeks
        no longer set the budget."""
        now = datetime(2026, 10, 16, tzinfo=timezone.utc)
        old = engine.Gap("a", "weekly", now - timedelta(days=40), now - timedelta(days=39), 10.0, 1000.0, True, 0.0)
        new = engine.Gap("a", "weekly", now - timedelta(days=2), now - timedelta(days=1), 10.0, 500.0, True, 0.0)
        fit = engine.fit_budget("weekly", [old, new], {"a": "pro"}, since=now - engine.MEASUREMENT_AGE)
        self.assertAlmostEqual(fit.budget, 100.0 * 500.0 / 10.0, delta=1.0)

    # UC14 (5-hour over limit) ---------------------------------------------
    def test_five_hour_limit_hit(self):
        """Heavy terminal session hits the 5-hour limit with extra usage on:
        reported as over the 5-hour limit, with use beyond it per laptop."""
        f = sim.Fleet(seed=28, days=1, b_5h=2.0)
        f.account("a", "pro", extra_usage=True).user("lap", [("a", None)], terminal=True, rate=6, hours=(9, 23))
        r = f.run().compute()
        w = r["accounts"]["a"]["5h"]
        self.assertTrue(w["window_known"])
        if f.shown_percent("a", "5h", f.end) >= 100:
            self.assertTrue(w["over_limit"])


if __name__ == "__main__":
    unittest.main()
