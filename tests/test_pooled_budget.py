"""The pooled weekly budget (2026-11-26, the admin: "not tracked goes way above even
when all the members are monitored"). Live, every fully monitored Pro account's own
steps measured ~$1,800 a week while the budget was $2,828: B was the 3rd-highest
single-step floor of hundreds and one "never below" floor for every account, and
Max was taken as 3.5x Pro (measured again: 5x). Now B = each account's steps added
up, the highest (the 2nd highest with 4+ accounts); each account keeps its own
"laptops never above its reading".

Run:  python -m unittest tests.test_pooled_budget -v
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import engine  # noqa: E402

UTC = timezone.utc
START = datetime(2026, 11, 16, 7, 0, tzinfo=UTC)
NOW = START + timedelta(days=5)
H = timedelta(hours=1)


def account(aid, tier, budget, rate=10.0, outside=0.0, every=3, odd_at=None):
    """A week of use at `rate` $/h by its monitored laptop (+ `outside` $/h nobody
    monitors), and Claude's % every `every` hours. odd_at: one stale sample there."""
    events, readings, used, total = [], [], 0.0, 0.0
    resets = START + timedelta(days=7)
    t = START + H / 2
    k = 0
    while t < NOW:
        if 8 <= t.hour < 20:
            events.append(engine.Event("lap-" + aid, aid, t, rate))
            used += rate
            total += rate + outside
        k += 1
        if k % every == 0:
            pct = 100.0 * total / budget
            if odd_at is not None and abs((t - odd_at).total_seconds()) < 1800:
                pct = max(pct - 6.0, 0.0)           # a stale sample: reads 6 points low
            readings.append(engine.Reading(aid, "weekly", t + timedelta(minutes=5), round(pct, 1), resets, whole=False))
        t += H
    return events, readings, engine.Account(aid, reported_tier=tier)


def run(*accts):
    events, readings, accounts = [], [], {}
    for ev, rd, a in accts:
        events += ev
        readings += rd
        accounts[a.account_id] = a
    return engine.compute(NOW, accounts, events, readings)


class TestPooledBudget(unittest.TestCase):

    def test_max_is_five_times_pro(self):
        self.assertEqual(engine.mult("weekly", "max5"), 5.0)
        self.assertEqual(engine.mult("weekly", "max20"), 6.5)

    def test_fully_monitored_accounts_set_it_shared_ones_read_low(self):
        r = run(account("p1", "pro", 1800), account("p2", "pro", 1800, rate=8),
                account("shared", "pro", 1800, outside=6.0))
        b = r["fits"]["weekly"].budget
        self.assertAlmostEqual(b, 1800, delta=60)
        for aid in ("p1", "p2"):
            w = r["accounts"][aid]["weekly"]
            self.assertLess(w["not_tracked_percent"], 1.5)           # was a third of their use
        self.assertGreater(r["accounts"]["shared"]["weekly"]["not_tracked_percent"], 10.0)   # real outside use stays

    def test_a_max_account_agrees_with_pro_at_five_times(self):
        r = run(account("p1", "pro", 1800), account("m1", "max5", 9000, rate=30))
        self.assertAlmostEqual(r["fits"]["weekly"].budget, 1800, delta=60)
        self.assertLess(r["accounts"]["m1"]["weekly"]["not_tracked_percent"], 1.5)

    def test_one_odd_account_cant_set_everyones_budget(self):
        # an account whose laptop's messages are filed under it by mistake reads "too efficient"
        r = run(account("p1", "pro", 1800), account("p2", "pro", 1800, rate=8), account("p3", "pro", 1800, rate=12),
                account("odd", "pro", 2600))
        self.assertAlmostEqual(r["fits"]["weekly"].budget, 1800, delta=60)
        # ...and the odd account keeps its own laptop within its own reading
        w = r["accounts"]["odd"]["weekly"]
        self.assertTrue(w["budget_own"])
        self.assertLessEqual(w["tracked_percent"], w["reported"] + 1e-6)

    def test_a_stale_sample_doesnt_raise_it(self):
        r = run(account("p1", "pro", 1800, odd_at=START + timedelta(days=2, hours=13)), account("p2", "pro", 1800, rate=8))
        self.assertAlmostEqual(r["fits"]["weekly"].budget, 1800, delta=90)

    def test_one_account_alone_falls_back(self):
        r = run(account("p1", "pro", 1800))
        self.assertEqual(len(engine.account_budgets([], "weekly", {})), 0)
        self.assertIsNotNone(r["fits"]["weekly"].budget)


class TestNoReadingRange(unittest.TestCase):
    """A week Claude hasn't read yet (indigo, 2026-12-02: 49% shown all night, Claude's first
    reading 41%): the laptops' figures are a range, the low end against a limit 25% bigger."""

    def test_a_week_without_a_reading_is_a_range(self):
        ev, rd, a = account("p1", "pro", 1800)
        t0 = START + timedelta(days=7)
        ev = ev + [engine.Event("lap-p1", "p1", t0 + H * k + H / 2, 10.0) for k in range(20)]
        r = engine.compute(t0 + H * 20, {"p1": a, "p2": account("p2", "pro", 1800, rate=8)[2]},
                           ev + account("p2", "pro", 1800, rate=8)[0], rd + account("p2", "pro", 1800, rate=8)[1])
        w = r["accounts"]["p1"]["weekly"]
        self.assertIsNone(w["reported"])
        self.assertAlmostEqual(w["range_low"], w["tracked_percent"] / engine.RANGE_SPAN)
        d = w["devices"][0]
        self.assertAlmostEqual(d["percent_low"], d["percent"] / engine.RANGE_SPAN)

    def test_with_a_reading_one_figure(self):
        r = run(account("p1", "pro", 1800), account("p2", "pro", 1800, rate=8))
        w = r["accounts"]["p1"]["weekly"]
        self.assertIsNotNone(w["reported"])
        self.assertIsNone(w["range_low"])
        self.assertNotIn("percent_low", w["devices"][0])


if __name__ == "__main__":
    unittest.main()
