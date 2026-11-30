"""A limit is 100%, never more; resets on Claude's own schedule (the admin,
2026-10-30: "claude-cyan has no correct weekly reset. It will be resetting
at 7pm ... if any system is 100% reached ... it should be 100%").

Run:  python -m unittest tests.test_limits100 -v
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
import planusage  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc


def u(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)


class TestWeeklyResetFromSeveralDrops(unittest.TestCase):
    """claude-cyan: drops seen 10-09 13:35-14:07 and 10-23 10:09-14:26; the
    newest one's middle (12:17) was taken. Together they say 14:00 UTC."""

    S = [(u("2026-10-09 13:35"), 21.0), (u("2026-10-09 14:07"), 0.0), (u("2026-10-16 06:36"), 74.0),
         (u("2026-10-19 06:28"), 7.0), (u("2026-10-23 10:09"), 100.0), (u("2026-10-23 14:26"), 0.0)]

    def test_drops_together_give_seven_pm_pkt(self):
        self.assertEqual(planusage.weekly_anchor(self.S, []), u("2026-10-23 14:00"))
        self.assertEqual(planusage.weekly_reset_for(u("2026-10-30 12:30"), planusage.weekly_anchor(self.S, [])),
                         u("2026-10-30 14:00"))

    def test_one_drop_alone_gives_the_whole_hour_inside_it(self):
        self.assertEqual(planusage.weekly_anchor(self.S[-2:], []), u("2026-10-23 12:00"))
        self.assertEqual(planusage.on_the_hour(u("2026-10-23 13:10"), u("2026-10-23 13:40")), u("2026-10-23 13:25"))

    def test_an_older_drop_on_another_schedule_is_ignored(self):
        older = [(u("2026-10-02 08:00"), 60.0), (u("2026-10-02 08:30"), 1.0)]        # before an early reset moved it
        self.assertEqual(planusage.weekly_anchor(older + self.S, []), u("2026-10-23 14:00"))


class TestBlankSamplesAndResetRanges(unittest.TestCase):
    """claude-denim, 2026-11-03: a blank 0 / 0 sample two days after its reset
    had left it with no week; and its reset, seen only between samples hours
    apart, showed as "in 17 h" when it was 7 to 23 h."""

    S = [(u("2026-10-20 01:06"), 0.0, 58.0), (u("2026-10-21 00:12"), 0.0, 0.0), (u("2026-10-21 01:59"), 100.0, 14.0),
         (u("2026-10-26 03:01"), 0.0, 89.0), (u("2026-10-28 00:12"), 0.0, 0.0), (u("2026-10-28 03:00"), 13.0, 2.0),
         (u("2026-10-29 08:28"), 25.0, 10.0), (u("2026-10-30 22:22"), 0.0, 0.0), (u("2026-10-31 01:36"), 3.0, 27.0)]

    def test_a_blank_sample_that_comes_back_up_is_not_a_reset(self):
        kept = planusage.blips(self.S)
        self.assertNotIn(u("2026-10-30 22:22"), [t for t, _, _ in kept])
        self.assertIn(u("2026-10-28 00:12"), [t for t, _, _ in kept])          # a real reset stays

    def test_messages_narrow_a_loose_reset(self):
        wk = [(t, sd) for t, _, sd in planusage.blips(self.S)]
        lo, hi = planusage.loose_reset(wk)
        self.assertEqual((lo, hi), (u("2026-10-27 01:06"), u("2026-10-28 00:12")))
        units = [(u("2026-10-20 13:00"), 30.0), (u("2026-10-20 13:22"), 5.0)]   # worked on the old week until 13:22
        lo, hi = planusage.loose_reset(wk, units, 15.0)
        self.assertEqual((lo, hi), (u("2026-10-27 13:00"), u("2026-10-28 00:12")))

    def test_a_known_reset_is_checked_against_the_range_in_any_week(self):
        # claude-denim, 2026-11-04: Claude's readings allow Wednesday 00:18 - 10:12 PKT (next week's
        # range); the admin says Wednesday 08:00 PKT this week - it fits; Tuesday noon doesn't
        lo, hi = u("2026-11-10 19:18"), u("2026-11-11 05:12")
        self.assertTrue(planusage.fits_week(u("2026-11-04 03:00"), lo, hi))
        self.assertTrue(planusage.fits_week(u("2026-11-18 03:00"), lo, hi))
        self.assertFalse(planusage.fits_week(u("2026-11-04 07:00"), lo, hi))
        self.assertFalse(planusage.fits_week(u("2026-11-03 07:00"), lo, hi))
        self.assertTrue(planusage.fits_week(u("2026-11-04 05:30"), lo, hi, timedelta(minutes=30)))

    def test_the_reset_range_reaches_the_page(self):
        spans = {}
        rows = [("d", t, fh, sd) for t, fh, sd in self.S]
        planusage.readings(rows, {}, {}, {}, spans=spans)
        self.assertIn("d", spans)


class TestReachedIsOneHundred(unittest.TestCase):

    def test_week_reached_and_used_past_it_is_100(self):
        resets = u("2026-10-31 14:00")
        start = resets - timedelta(days=7)
        ev = [engine.Event("lap", "c", start + timedelta(hours=h), 30.0) for h in range(1, 120)]
        rs = [engine.Reading("c", "weekly", start + timedelta(hours=100), 100.0, resets)]
        w = engine.compute(start + timedelta(hours=121), {"c": engine.Account("c", reported_tier="pro")}, ev, rs,
                           budget_override={"weekly": 2000.0})["accounts"]["c"]["weekly"]
        self.assertTrue(w["over_limit"])
        self.assertEqual(w["account_now_at_least"], 100.0)
        self.assertLessEqual(w["devices"][0]["percent"], 100.0)
        self.assertGreater(w["devices"][0]["beyond_percent"], 0.0)                  # the use past it is still known

    def test_own_pace_is_at_most_one_and_a_half_times_the_plan(self):
        resets = u("2026-10-31 14:00")
        start = resets - timedelta(days=7)
        ev = [engine.Event("lap", "c", start + timedelta(hours=h), 10.0) for h in range(1, 60)]
        # other people used it too: 40% for 590 tracked units of a 2000 budget (29.5%)
        rs = [engine.Reading("c", "weekly", start + timedelta(hours=30), 20.0, resets),
              engine.Reading("c", "weekly", start + timedelta(hours=59, minutes=30), 60.0, resets)]
        ev += [engine.Event("lap", "c", start + timedelta(hours=60 + h), 10.0) for h in range(10)]
        w = engine.compute(start + timedelta(hours=71), {"c": engine.Account("c", reported_tier="pro")}, ev, rs,
                           budget_override={"weekly": 2000.0})["accounts"]["c"]["weekly"]
        self.assertTrue(w["own_rate"])
        self.assertAlmostEqual(w["account_now_at_least"], 60.0 + engine.OWN_RATE_CAP * 100.0 * 100.0 / w["budget"],
                               delta=0.6)


class TestNewerFiveHourWindowWins(unittest.TestCase):
    """claude-cyan, 2026-10-30: 34% at 09:39, 2% at 10:25 - the reset in
    between ended the window guessed as 09:22-14:22."""

    def test_the_newer_window_cuts_the_older_one_short(self):
        self.assertEqual(store._known_windows([u("2026-10-30 14:22"), u("2026-10-30 15:10")]),
                         [(u("2026-10-30 09:22"), u("2026-10-30 10:10")), (u("2026-10-30 10:10"), u("2026-10-30 15:10"))])

    def test_copies_of_one_reset_stay_one_window(self):
        self.assertEqual(store._known_windows([u("2026-10-30 14:22"), u("2026-10-30 14:40")]),
                         [(u("2026-10-30 09:22"), u("2026-10-30 14:22"))])


class TestFiveHourReadingAt100(unittest.TestCase):
    """A 5-hour reading at 100% shows 100% - not 100% plus what was used
    after it, and no laptop above it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "t.db")
        db.init()

    def tearDown(self):
        db.DB_PATH = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_reading_at_100_is_exactly_100(self):
        now = datetime.now(UTC).replace(microsecond=0)
        resets = now + timedelta(hours=2)
        conn = db.connect()
        db.upsert_account(conn, {"id": "c", "email": "c@example.com", "plan": "default_claude_ai"})
        db.upsert_device(conn, "lap", label="Lap", account_id="c")
        evs = [{"msg_id": "m%d" % i, "ts": db.iso(now - timedelta(minutes=170 - 10 * i)), "usd": 20.0, "weighted": 20.0,
                "account_id": "c", "acct_src": "log"} for i in range(17)]
        db.insert_events(conn, "lap", evs)
        db.insert_snapshot(conn, "lap", db.iso(now - timedelta(minutes=60)), "pro",
                           [{"label": "5-hour limit", "percentUsed": 100, "resetsAt": db.iso(resets)}], account_id="c")
        s = store.state(conn, now=now)
        a = next(x for x in s["accounts"] if x["account_id"] == "c")
        f = a["five_now"]
        self.assertIsNotNone(f)
        self.assertEqual(f["account_now"], 100.0)
        self.assertTrue(f["account_exact"])
        self.assertTrue(all(p is None or p <= 100.0 for p in f["devices"].values()))
        conn.close()


if __name__ == "__main__":
    unittest.main()
