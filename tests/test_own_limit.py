"""An account's own measured weekly limit (engine.own_measured, 2026-10-30).

claude-zinc (Pro) measured ~$1,610 a week from its own readings while the
pooled Pro budget was ~$2,014, so its only laptop showed 74% of an 87%
account and the rest looked "not tracked".

Run:  python -m unittest tests.test_own_limit -v
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import engine  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 10, 28, 0, 0, tzinfo=UTC)
H = timedelta(hours=1)


def ev(dev, t, usd, acct="z"):
    return engine.Event(dev, acct, t, usd)


def step(t0, t1, dp, units, acct="z"):
    return engine.Gap(acct, "weekly", t0, t1, dp, units, precise=False, slack=1.0, step=True)


class TestOwnMeasured(unittest.TestCase):

    def setUp(self):
        # one laptop, installed before the steps; three steps agreeing at ~$1,600 / 100%
        self.events = [ev("lap", T0 + i * H, 20.0) for i in range(1, 40)]
        self.usage = engine.Usage(self.events)
        self.steps = [step(T0, T0 + 10 * H, 13, 213.4), step(T0 + 10 * H, T0 + 20 * H, 14, 207.4),
                      step(T0 + 20 * H, T0 + 30 * H, 8, 128.8)]
        self.installed = {"lap": T0 - H}

    def test_agreeing_steps_after_install_measure_the_limit(self):
        m = engine.own_measured(self.steps, "z", "weekly", T0 - 24 * H, self.installed, self.usage)
        self.assertAlmostEqual(m, 100.0 * (213.4 + 207.4 + 128.8) / (13 + 14 + 8), delta=1)   # ~$1,570

    def test_steps_before_a_laptop_was_installed_dont_count(self):
        self.assertIsNone(engine.own_measured(self.steps, "z", "weekly", T0 - 24 * H, {"lap": T0 + 5 * H}, self.usage))

    def test_steps_that_disagree_dont_count(self):
        # someone untracked worked in one of them: a rise too big for the laptop's use
        steps = self.steps[:2] + [step(T0 + 20 * H, T0 + 30 * H, 20, 128.8)]
        self.assertIsNone(engine.own_measured(steps, "z", "weekly", T0 - 24 * H, self.installed, self.usage))

    def test_off_without_install_times_and_needs_three_steps(self):
        self.assertIsNone(engine.own_measured(self.steps, "z", "weekly", T0, None, self.usage))
        self.assertIsNone(engine.own_measured(self.steps[:2], "z", "weekly", T0, self.installed, self.usage))
        small = [step(T0, T0 + H, 3, 50.0)] * 4                       # steps under OWN_STEP points
        self.assertIsNone(engine.own_measured(small, "z", "weekly", T0 - H, self.installed, self.usage))


class TestAccountUsesItsMeasuredLimit(unittest.TestCase):
    """The whole engine: a Pro account used by one monitored laptop, whose
    readings say its limit is ~20% smaller than the pooled Pro budget."""

    def run_it(self, installed, override=False):
        start = datetime(2026, 10, 24, 22, 40, tzinfo=UTC)
        resets = start + timedelta(days=7)
        now = datetime(2026, 10, 29, 20, 0, tzinfo=UTC)
        own = 1610.0
        events, readings, used, pct = [], [], 0.0, 0.0
        t = start + H
        while t < now - H:
            events.append(engine.Event("lap", "z", t, 10.0))
            used += 10.0
            if (t - start).total_seconds() % (12 * 3600) < 1:             # a desktop-app reading every 12 h
                pct = round(100.0 * used / own)
                readings.append(engine.Reading("z", "weekly", t + timedelta(minutes=1), pct, resets, whole=True))
            t += H
        accts = {"z": engine.Account("z", reported_tier="pro")}
        if not override:            # the pooled budget as learned ~ $2,014 (set by hand: the admin's own)
            engine_fit = engine._apply_override
            engine._apply_override = lambda fits, o: {k: (engine.Fit(kind=k, budget=2014.0, gaps_used=1, top=None,
                                                      confidence="high", source="learned", learned=2014.0, floor=None)
                                                      if k == "weekly" else f) for k, f in fits.items()}
        try:
            return engine.compute(now, accts, events, readings, budget_override={"weekly": 2014.0},
                                  installed=installed)["accounts"]["z"]["weekly"]
        finally:
            if not override:
                engine._apply_override = engine_fit

    def test_its_laptop_shows_the_account_not_three_quarters_of_it(self):
        w = self.run_it({"lap": datetime(2026, 10, 20, tzinfo=UTC)})
        self.assertTrue(w["budget_own"])
        self.assertLess(w["budget"], 1800)
        self.assertLess(w["not_tracked_percent"], 3.0)                # was ~20 points with the pooled budget
        self.assertLessEqual(w["devices"][0]["percent"], w["account_now_at_least"] + 0.05)   # never above its account

    def test_a_budget_the_admin_set_by_hand_wins(self):
        start = datetime(2026, 10, 24, 22, 40, tzinfo=UTC)
        w = self.run_it({"lap": datetime(2026, 10, 20, tzinfo=UTC)}, override=True)
        self.assertFalse(w["budget_own"])
        self.assertAlmostEqual(w["budget"], 2014.0, delta=1)

    def test_without_install_times_the_pooled_budget_stays(self):
        w = self.run_it(None)
        self.assertAlmostEqual(w["budget"], 2014.0, delta=1)


class TestNewWeekWithoutAReadingYet(unittest.TestCase):
    """claude-cyan, 2026-10-30: its week reset at 12:17; with no reading for
    the new week yet, its laptops must count from the reset - not show the
    whole last 7 days (Upton showed 63.7% of a week a minute old)."""

    def test_laptops_count_from_the_reset(self):
        resets = datetime(2026, 10, 30, 12, 17, tzinfo=UTC)
        start = resets - timedelta(days=7)
        events = [engine.Event("lap", "c", start + timedelta(hours=h), 50.0) for h in range(1, 160)]   # last week
        events += [engine.Event("lap", "c", resets + timedelta(minutes=10), 20.0)]                    # new week
        readings = [engine.Reading("c", "weekly", start + timedelta(hours=100), 60.0, resets, whole=True)]
        now = resets + timedelta(minutes=30)
        w = engine.compute(now, {"c": engine.Account("c", reported_tier="max5")}, events, readings,
                           budget_override={"weekly": 2000.0})["accounts"]["c"]["weekly"]
        self.assertTrue(w["window_known"])
        self.assertEqual(w["window_start"], resets)
        self.assertEqual(w["resets_at"], resets + timedelta(days=7))
        self.assertIsNone(w["reported"])
        self.assertAlmostEqual(w["devices"][0]["units"], 20.0)                  # only the new week's use

    def test_long_quiet_accounts_fall_back_to_the_last_7_days(self):
        resets = datetime(2026, 10, 1, tzinfo=UTC)
        readings = [engine.Reading("c", "weekly", resets - timedelta(days=2), 30.0, resets, whole=True)]
        now = resets + timedelta(days=30)
        events = [engine.Event("lap", "c", now - timedelta(hours=2), 10.0)]
        w = engine.compute(now, {"c": engine.Account("c", reported_tier="pro")}, events, readings,
                           budget_override={"weekly": 2000.0})["accounts"]["c"]["weekly"]
        self.assertFalse(w["window_known"])


if __name__ == "__main__":
    unittest.main()
