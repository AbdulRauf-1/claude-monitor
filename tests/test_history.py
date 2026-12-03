"""The History page's numbers (2026-11-05): each account's last 4 weeks cut at
its own weekly reset, every laptop's part of each week, Claude's own reading
of the week, "not tracked", the plan the account had then, and 30 days by day.

Run:  python -m unittest tests.test_history -v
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
import history  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)          # a Thursday; the week resets Wednesdays 08:00 UTC
A, B = "acct-a", "acct-b"


def u(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)


class TestHistory(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.old = db.DB_PATH
        db.DB_PATH = os.path.join(cls.dir, "h.db")
        db.init()
        c = db.connect()
        with c:
            c.execute("INSERT INTO settings(key, value) VALUES('budget_weekly', '100')")       # a Pro week = $100
            for aid, email in ((A, "a@x.test"), (B, "b@x.test")):
                c.execute("INSERT INTO accounts(account_id, email, plan, first_seen, last_seen) VALUES(?,?,?,?,?)",
                          (aid, email, "default_claude_ai", "2026-09-01T00:00:00Z", db.iso(NOW)))
            # three weeks ago it was a Max account; it moved to Pro on 10-25
            c.execute("INSERT INTO plan_changes(account_id, at, old_plan, new_plan) VALUES(?,?,?,?)",
                      (A, "2026-10-25T00:00:00Z", "default_claude_max_5x", "default_claude_ai"))
            for did, label, first in (("L1", "Rafe", "2026-10-20T00:00:00Z"), ("L2", "Soren", "2026-10-01T00:00:00Z")):
                c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                          (did, label, first, db.iso(NOW), A))
        ev = [  # device, ts, usd, acct_src
            ("L1", "2026-10-15 09:00", 8.0, None),        # before L1 had the monitor: an estimate
            ("L1", "2026-10-22 09:00", 5.0, "log"),
            ("L2", "2026-10-23 10:00", 20.0, "log"),
            ("L2", "2026-10-26 10:00", 35.0, "log"),      # after that week's reading
            ("L1", "2026-10-29 09:00", 10.0, "log"),
            ("L1", "2026-10-30 09:00", 10.0, "session"),
            ("L2", "2026-11-02 09:00", 10.0, "log"),
            ("L1", "2026-11-05 10:00", 4.0, "log"),       # this week
        ]
        with c:
            c.executemany(
                "INSERT INTO usage_events(msg_id, device_id, account_id, session_id, project, cwd, ts, model, input_tokens, "
                "cache_write, cache_read, output_tokens, raw_total, weighted, usd, acct_src) "
                "VALUES(?,?,?,'s','p','c',?,'claude-opus-4-1',10,100,1000,20,0,0,?,?)",
                [("m%d" % i, d, A, u(t).strftime("%Y-%m-%dT%H:%M:%S.000Z"), usd, src) for i, (d, t, usd, src) in enumerate(ev)])
        for at, pctv, resets in (("2026-10-24 12:00", 40.0, "2026-10-28 08:00"), ("2026-11-03 20:00", 45.0, "2026-11-04 08:00"),
                                 ("2026-11-05 11:00", 6.0, "2026-11-11 08:00")):
            db.insert_snapshot(c, "dashboard-entry", db.iso(u(at)), None,
                               [{"label": "Weekly - all models", "percentUsed": pctv, "resetsAt": db.iso(u(resets))}], A)
        store.invalidate()
        cls.state = store.state(c, NOW)
        cls.h = history.history(c, 0, now=NOW)
        cls.a = next(x for x in cls.h["accounts"] if x["account_id"] == A)
        c.close()

    @classmethod
    def tearDownClass(cls):
        db.DB_PATH = cls.old
        store.invalidate()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def dev(self, w, did):
        return next((d for d in w["devices"] if d["device_id"] == did), None)

    def test_four_weeks_cut_at_the_accounts_own_reset(self):
        ws = self.a["weeks"]
        self.assertEqual([w["start"] for w in ws], ["2026-10-14T08:00:00Z", "2026-10-21T08:00:00Z", "2026-10-28T08:00:00Z",
                                                    "2026-11-04T08:00:00Z"])
        self.assertEqual([w["current"] for w in ws], [False, False, False, True])
        self.assertFalse(any(w["approx"] for w in ws))

    def test_a_week_with_claudes_reading_shows_it_and_what_wasnt_tracked(self):
        w = self.a["weeks"][2]
        self.assertEqual((w["reading"], w["account"], w["source"]), (45.0, 45.0, "claude"))
        self.assertAlmostEqual(self.dev(w, "L1")["percent"], 20.0)
        self.assertAlmostEqual(self.dev(w, "L2")["percent"], 10.0)
        self.assertAlmostEqual(w["not_tracked"], 15.0)
        self.assertEqual(w["messages"], 3)

    def test_never_below_what_the_laptops_used(self):
        w = self.a["weeks"][1]           # read at 40% mid-week; the laptops used 60% by its end
        self.assertEqual((w["reading"], w["source"]), (40.0, "laptops"))
        self.assertAlmostEqual(w["account"], 60.0)
        # (2026-11-25) not tracked compares the reading with what the laptops had used BY THEN:
        # $25 of the $100 week = 25% when Claude said 40% - 15 points came from elsewhere
        # (before, the whole week's 60% was compared with it and hid them)
        self.assertAlmostEqual(w["not_tracked"], 15.0)
        for wk in self.a["weeks"]:
            for d in wk["devices"]:
                if d["percent"] is not None and wk["account"] is not None:
                    self.assertLessEqual(d["percent"], wk["account"] + 1e-6, (wk["start"], d))

    def test_a_past_week_is_sized_by_the_plan_it_had_then(self):
        w = self.a["weeks"][0]           # Max then: 5 x the Pro week (3.5 until 2026-11-26)
        self.assertEqual(w["plan"], "max5")
        self.assertAlmostEqual(self.dev(w, "L1")["percent"], 100.0 * 8 / (100 * engine.mult("weekly", "max5")), places=3)
        self.assertEqual(self.a["weeks"][1]["plan"], "pro")

    def test_use_from_before_the_monitor_is_marked_estimated(self):
        self.assertTrue(self.dev(self.a["weeks"][0], "L1")["estimated"])
        self.assertFalse(self.dev(self.a["weeks"][2], "L1")["estimated"])

    def test_this_week_is_the_same_as_on_the_other_pages(self):
        w, live = self.a["weeks"][3], next(x for x in self.state["accounts"] if x["account_id"] == A)["weekly"]
        self.assertEqual(w["account"], round(min(live["account_now_at_least"], 100.0), 3))
        self.assertEqual({d["device_id"]: d["percent"] for d in w["devices"]},
                         {d["device_id"]: round(min(d["percent"], 100.0), 3) for d in live["devices"]})
        self.assertEqual(w["messages"], 1)

    def test_thirty_days_day_by_day_add_up(self):
        days = self.a["days"]
        self.assertEqual(len(days), 30)
        self.assertEqual((days[0]["day"], days[-1]["day"]), ("2026-10-07", "2026-11-05"))
        l1 = sum((d["devices"].get("L1") or [0, 0])[0] for d in days)
        self.assertAlmostEqual(l1, 37.0, places=2)                    # $37 of a $100 week
        self.assertAlmostEqual(self.a["month"]["L1"]["percent"], 37.0, places=2)
        self.assertEqual((self.a["month"]["L1"]["messages"], self.a["month"]["L2"]["messages"]), (5, 3))
        self.assertEqual(self.h["devices"]["L1"], "Rafe")

    def test_days_follow_the_viewers_time_zone(self):
        c = db.connect()
        try:
            h = history.history(c, 300, now=NOW)                    # UTC+5: 11-05 10:00 UTC is 15:00 there
        finally:
            c.close()
        a = next(x for x in h["accounts"] if x["account_id"] == A)
        self.assertEqual(a["days"][-1]["day"], "2026-11-05")
        self.assertEqual(a["days"][-1]["devices"]["L1"][1], 1)

    def test_scoped_to_an_organization_and_to_ones_own_laptops(self):
        s = history.scope(self.h, [B])
        self.assertEqual([x["account_id"] for x in s["accounts"]], [B])
        self.assertEqual(s["devices"], {})
        own = history.scope(self.h, [A, B], ["L1"])
        self.assertTrue(own["limited"])
        a = own["accounts"][0]
        self.assertEqual({d["device_id"] for w in a["weeks"] for d in w["devices"]}, {"L1"})
        self.assertEqual(set(a["month"]), {"L1"})
        self.assertTrue(all(set(d["devices"]) <= {"L1"} for d in a["days"]))
        self.assertEqual(a["weeks"][2]["account"], 45.0)                 # the account's figure stays whole
        self.assertEqual(list(own["devices"]), ["L1"])
        self.assertEqual([x["account_id"] for x in own["accounts"]], [A])  # B: none of its laptops


class TestPlanChanges(unittest.TestCase):

    def test_a_plan_change_is_recorded(self):
        d = tempfile.mkdtemp()
        old = db.DB_PATH
        db.DB_PATH = os.path.join(d, "p.db")
        try:
            db.init()
            c = db.connect()
            db.upsert_account(c, {"id": "x", "email": "x@y.test", "plan": "default_claude_max_5x"})
            db.upsert_account(c, {"id": "x", "plan": "default_claude_max_5x"})
            db.upsert_account(c, {"id": "x", "plan": "default_claude_ai"})
            rows = c.execute("SELECT old_plan, new_plan FROM plan_changes").fetchall()
            self.assertEqual([tuple(r) for r in rows], [("default_claude_max_5x", "default_claude_ai")])
            self.assertEqual(history.plan_at({"x": [(u("2026-11-01 00:00"), "default_claude_max_5x", "default_claude_ai")]},
                                             "x", u("2026-10-20 00:00"), "pro"), "max5")
            self.assertEqual(history.plan_at({}, "x", u("2026-10-20 00:00"), "pro"), "pro")
            c.close()
        finally:
            db.DB_PATH = old
            shutil.rmtree(d, ignore_errors=True)


class TestBuilder(unittest.TestCase):
    """The background builder (2026-11-05): it rebuilds only while someone
    looks at the app, a few seconds before the numbers run out or right after
    a report made them stale; a request never gets numbers older than that."""

    def test_warms_only_when_viewed_and_due(self):
        d = tempfile.mkdtemp()
        old = db.DB_PATH
        db.DB_PATH = os.path.join(d, "w.db")
        saved = dict(store._cache)
        try:
            db.init()
            c = db.connect()
            store._cache.update({"at": 0.0, "value": None, "gen": 0, "asked": 0.0})
            self.assertFalse(store.needs_warming())                  # nobody looked: no work
            v = store.state(c)                                       # someone opens a page
            self.assertFalse(store.needs_warming())                  # fresh
            self.assertIs(store.state(c), v)                         # cached
            store.invalidate()                                       # a laptop's report came in
            self.assertTrue(store.needs_warming())
            store.warm(c)
            self.assertFalse(store.needs_warming())
            self.assertIsNot(store.state(c), v)                      # the rebuilt numbers, no wait
            store._cache["at"] -= store.CACHE_SECONDS - store.WARM_AHEAD + 1
            self.assertTrue(store.needs_warming())                   # about to run out
            store._cache["asked"] -= store.WARM_WHILE_VIEWED + 1
            self.assertFalse(store.needs_warming())                  # nobody looking any more
            c.close()
        finally:
            store._cache.clear()
            store._cache.update(saved)
            store.invalidate()
            db.DB_PATH = old
            shutil.rmtree(d, ignore_errors=True)



class TestThisWeekRange(unittest.TestCase):
    """History's this week shows the same range as the other pages when Claude hasn't read it (2026-12-02)."""

    def test_range_passed_on(self):
        now = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)
        w = {"devices": [{"device_id": "d1", "percent": 49.3, "percent_low": 39.44}], "account_now_at_least": None,
             "reported": None, "tracked_percent": 49.3, "range_low": 39.44, "window_known": True,
             "resets_at": now + timedelta(days=5), "not_tracked_percent": None, "over_limit": False}
        cw = history._current_week({"tier": "max5"}, w, now - timedelta(days=2), now, {"d1": 10})
        self.assertEqual(cw["range_low"], 39.44)
        self.assertEqual(cw["devices"][0]["percent_low"], 39.44)
        w2 = dict(w, reported=41.0, range_low=None, devices=[{"device_id": "d1", "percent": 41.0}])
        cw2 = history._current_week({"tier": "max5"}, w2, now - timedelta(days=2), now, {"d1": 10})
        self.assertIsNone(cw2["range_low"])
        self.assertIsNone(cw2["devices"][0]["percent_low"])


if __name__ == "__main__":
    unittest.main()
