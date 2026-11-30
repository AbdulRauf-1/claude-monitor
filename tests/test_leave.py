"""People on leave (2026-11-15, the admin: "some users may not be using the
Claude account, as they are on leave or holiday, but their account should be
updated - two weeks ago it went back to 0% for users in most accounts").

Every case runs the whole build (store.build on a real database), as the app does:

L1  one laptop on leave while others work: it shows 0 this week (it used
    nothing), the account keeps everyone's use, its last week stays in History
L2  everyone on leave mid-week: the account and every laptop keep their week's
    figures - nothing fades or drops to 0 while nobody works
L3  the week resets during the leave: a new week (0%) at the real reset only,
    "last week ended at X%", and last week's figures in History
L4  back from leave: the first messages and readings count in the new week
L5  a laptop switched off during the leave sends what it missed when it comes
    back: counted once, in the right week
L6  an account no laptop opens the desktop app on (no reading at all): its
    laptops' use still counts; the page says the reset isn't known, never "0%"
L7  a laptop removed while its person is away: its use still counts toward the
    account ("removed laptops")

Run:  python -m unittest tests.test_leave -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))
import db  # noqa: E402
import history  # noqa: E402
import store  # noqa: E402
import weights  # noqa: E402

UTC = timezone.utc
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


class Base(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "leave.db")
        db.init()
        self.c = db.connect()
        weights.reset()
        store.invalidate()
        history.invalidate()
        self.n = 0
        db.upsert_account(self.c, {"id": "a", "email": "team@example.com", "plan": "default_claude_ai"})
        for dev in ("work", "leave"):
            db.upsert_device(self.c, dev, label=dev.title(), account_id="a")
        with self.c:                                   # the Pro week = $1,000: $10 = 1 point
            self.c.execute("INSERT INTO settings(key, value) VALUES('budget_weekly', '1000')")

    def tearDown(self):
        self.c.close()
        db.DB_PATH = self.old
        weights.reset()
        store.invalidate()
        history.invalidate()
        shutil.rmtree(self.dir, ignore_errors=True)

    def msgs(self, dev, start, n, every_h=1.0, usd=10.0):
        out = []
        for i in range(n):
            self.n += 1
            out.append({"msg_id": "m%d" % self.n, "ts": db.iso(start + timedelta(hours=i * every_h)), "usd": usd,
                        "weighted": usd, "account_id": "a", "acct_src": "log", "model": "claude-opus-5"})
        db.insert_events(self.c, dev, out)
        return out

    def samples(self, pts):
        """pts: [(time, weekly %)] - the desktop app's own readings"""
        db.insert_plan_usage(self.c, "work", [{"t": db.iso(t), "account_id": "a", "five_hour": 5.0, "seven_day": p} for t, p in pts])

    def reset_seen(self, r, before=60.0):
        """a weekly reset the desktop app saw: before% -> 0.5% between samples 40 minutes apart"""
        self.samples([(r - timedelta(minutes=30), before), (r + timedelta(minutes=10), 0.5)])

    def week(self, now=NOW):
        store.invalidate()
        s = store.build(self.c, now)
        return next(a for a in s["accounts"] if a["account_id"] == "a")["weekly"]

    def lap(self, w, dev):
        return next((d.get("percent") or 0.0 for d in w["devices"] if d["device_id"] == dev), 0.0)

    def parse(self, x):
        return db.parse(x) if isinstance(x, str) else x


class TestOnLeave(Base):

    def test_L1_one_laptop_on_leave_while_others_work(self):
        r = NOW - timedelta(days=3)
        self.reset_seen(r)
        self.msgs("leave", r - timedelta(days=3), 20)                 # last week: $200 = 20 points
        self.msgs("work", r - timedelta(days=3), 10)
        self.msgs("work", r + timedelta(hours=2), 15)                 # this week only "work": 15 points
        self.samples([(NOW - timedelta(hours=2), 16.0)])
        w = self.week()
        self.assertEqual(self.parse(w["window_start"]), r)
        self.assertAlmostEqual(self.lap(w, "work"), 15.0, delta=0.6)
        self.assertEqual(self.lap(w, "leave"), 0.0)                   # it used nothing this week
        self.assertGreaterEqual(w["account_now_at_least"], 15.0)
        h = history.compute(self.c, store.build(self.c, NOW), NOW, 0)
        last = [wk for wk in h["accounts"][0]["weeks"] if not wk["current"]][-1]
        self.assertAlmostEqual(next(d["percent"] for d in last["devices"] if d["device_id"] == "leave"), 20.0, delta=0.6)
        self.assertEqual(last["reading"], 60.0)

    def test_L2_everyone_on_leave_mid_week_keeps_the_figures(self):
        r = NOW - timedelta(days=5)
        self.reset_seen(r)
        self.msgs("work", r + timedelta(hours=2), 20, every_h=1.5)    # 20 points
        self.msgs("leave", r + timedelta(hours=3), 10, every_h=1.5)   # 10 points
        self.samples([(r + timedelta(hours=20), 18.0), (r + timedelta(hours=46), 31.0)])
        # nobody has worked or read anything for ~3 days (everyone on leave)
        before = self.week()
        later = self.week(NOW + timedelta(days=1, hours=12))          # still before the reset
        for w in (before, later):
            self.assertEqual(w["reported"], 31.0)
            self.assertGreaterEqual(w["account_now_at_least"], 31.0 - 1e-6)
            self.assertAlmostEqual(self.lap(w, "work"), self.lap(before, "work"), places=6)
            self.assertGreater(self.lap(w, "leave"), 5.0)
            self.assertEqual(self.parse(w["window_start"]), r)
        self.assertAlmostEqual(later["account_now_at_least"], before["account_now_at_least"], places=6)   # nothing fades

    def test_L3_the_week_resets_during_the_leave(self):
        r0 = NOW - timedelta(days=9)                                  # a reset seen 9 days ago; the next one 2 days ago
        self.reset_seen(r0)
        self.msgs("work", r0 + timedelta(hours=2), 25, every_h=2)     # 25 points last week
        self.msgs("leave", r0 + timedelta(hours=3), 15, every_h=2)
        self.samples([(r0 + timedelta(days=3), 41.0), (r0 + timedelta(days=4), 44.0)])
        # everyone on leave since 5 days ago: no message, no reading; the week ended 2 days ago
        w = self.week()
        self.assertEqual(self.parse(w["window_start"]), r0 + timedelta(days=7))   # the real reset, by the weekly cadence
        self.assertTrue(w["window_known"])
        self.assertEqual(self.lap(w, "work"), 0.0)
        self.assertEqual(self.lap(w, "leave"), 0.0)
        self.assertIsNone(w["reported"])                              # no reading this week: not an old one
        self.assertEqual((w["last_week"] or {}).get("percent"), 44.0)   # "last week ended at 44%"
        h = history.compute(self.c, store.build(self.c, NOW), NOW, 0)
        last = [wk for wk in h["accounts"][0]["weeks"] if not wk["current"]][-1]
        self.assertEqual(last["reading"], 44.0)
        self.assertAlmostEqual(sum(d["percent"] for d in last["devices"]), 40.0, delta=1.0)

    def test_L4_back_from_leave_counts_in_the_new_week(self):
        r0 = NOW - timedelta(days=9)
        self.reset_seen(r0)
        self.msgs("work", r0 + timedelta(hours=2), 25, every_h=2)
        self.samples([(r0 + timedelta(days=4), 44.0)])
        self.msgs("leave", NOW - timedelta(hours=3), 3)               # back: 3 points today
        self.samples([(NOW - timedelta(hours=1), 3.0)])
        w = self.week()
        self.assertEqual(self.parse(w["window_start"]), r0 + timedelta(days=7))
        self.assertAlmostEqual(self.lap(w, "leave"), 3.0, delta=0.3)
        self.assertEqual(self.lap(w, "work"), 0.0)
        self.assertEqual(w["reported"], 3.0)

    def test_L5_a_laptop_switched_off_sends_what_it_missed_once(self):
        r = NOW - timedelta(days=4)
        self.reset_seen(r)
        missed = self.msgs("leave", r + timedelta(hours=5), 12)       # sent days later, when it came back
        db.insert_events(self.c, "leave", missed)                     # and again (a retried upload)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM usage_events WHERE device_id='leave'").fetchone()[0], 12)
        self.assertAlmostEqual(self.lap(self.week(), "leave"), 12.0, delta=0.5)

    def test_L6_no_reading_at_all_is_never_shown_as_zero(self):
        self.msgs("work", NOW - timedelta(days=2), 10)
        w = self.week()
        self.assertFalse(w["window_known"])                           # "reset not known yet"
        self.assertIsNone(w["reported"])
        self.assertAlmostEqual(self.lap(w, "work"), 10.0, delta=0.5)
        self.assertIsNone(w["last_week"])                             # never "New week" without a reset seen

    def test_L7_a_removed_laptop_still_counts(self):
        r = NOW - timedelta(days=2)
        self.reset_seen(r)
        self.msgs("leave", r + timedelta(hours=2), 10)
        self.msgs("work", r + timedelta(hours=3), 5)
        with self.c:
            self.c.execute("UPDATE devices SET hidden_at=? WHERE device_id='leave'", (db.iso(NOW - timedelta(hours=1)),))
        w = self.week()
        self.assertAlmostEqual(self.lap(w, store.REMOVED), 10.0, delta=0.5)
        self.assertGreaterEqual(w["account_now_at_least"], 15.0 - 0.5)


if __name__ == "__main__":
    unittest.main()
