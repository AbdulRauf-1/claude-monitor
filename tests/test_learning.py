"""What the plan budget learns from (2026-11-06): only messages sent after a
laptop's agent was installed - also those the desktop app filed by session.

Abbot Ravi's laptop, installed on 2026-11-06, uploaded 3,568 messages from late
October, filed by the desktop app's session folders under claude-cyan; they
counted as certain, so they taught the budget, and the Pro week rose from
$2,167 to $2,683 within hours - every laptop's % fell and "not tracked" grew.

Run:  python -m unittest tests.test_learning -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import db  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
START = NOW - timedelta(days=4)                  # the week began 4 days ago, resets in 3
A = "acct-pro"


def ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class TestBudgetLearnsOnlyAfterInstall(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "l.db")
        db.init()
        self.c = db.connect()
        with self.c:
            self.c.execute("INSERT INTO accounts(account_id, email, plan, first_seen, last_seen) VALUES(?,?,?,?,?)",
                           (A, "pro@x.test", "default_claude_ai", "2026-09-01T00:00:00Z", db.iso(NOW)))
            # a laptop with the monitor for weeks: all the account's use
            self.c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                           ("old", "Rafe", "2026-10-01T00:00:00Z", db.iso(NOW), A))
        rows = []
        # $2 an hour for 60 hours: Claude's readings rise 1 point per $20 -> a Pro week is $2,000
        for h in range(60):
            rows.append(("old-%d" % h, "old", START + timedelta(hours=h + 0.5), 2.0, "log"))
        self.ins(rows)
        for hrs, pct in ((6, 0.6), (12, 1.2), (24, 2.4), (36, 3.6), (48, 4.8), (60, 6.0)):
            db.insert_snapshot(self.c, "old", db.iso(START + timedelta(hours=hrs, minutes=5)), None,
                               [{"label": "Weekly - all models", "percentUsed": pct, "resetsAt": db.iso(START + timedelta(days=7))}], A)

    def tearDown(self):
        self.c.close()
        db.DB_PATH = self.old
        store.invalidate()
        shutil.rmtree(self.dir, ignore_errors=True)

    def ins(self, rows):
        with self.c:
            self.c.executemany(
                "INSERT INTO usage_events(msg_id, device_id, account_id, session_id, project, cwd, ts, model, input_tokens, "
                "cache_write, cache_read, output_tokens, raw_total, weighted, usd, acct_src) "
                "VALUES(?,?,?,'s','p','c',?,'claude-opus-5-5',1,1,1,1,0,0,?,?)",
                [(m, d, A, ts(t), usd, src) for m, d, t, usd, src in rows])

    def week(self):
        s = store.build(self.c, NOW)
        a = next(x for x in s["accounts"] if x["account_id"] == A)
        return a["weekly"], s

    def test_a_new_laptops_uploaded_history_does_not_resize_the_budget(self):
        before, _ = self.week()
        self.assertIsNotNone(before.get("budget"))
        # a laptop installed just now uploads its history: $300 in the week's first hours,
        # filed by the desktop app's session folder under this account
        with self.c:
            self.c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                           ("new", "Abbot Ravi", db.iso(NOW - timedelta(minutes=10)), db.iso(NOW), A))
        self.ins([("new-%d" % i, "new", START + timedelta(hours=1, minutes=10 * i), 10.0, "session") for i in range(30)])
        after, s = self.week()
        self.assertAlmostEqual(after["budget"], before["budget"], delta=0.01 * before["budget"],
                               msg="the budget must not learn from history sent before the laptop was installed")
        # ...but that history still counts toward the laptop and the account
        devs = {d["device_id"]: d for d in after["devices"]}
        self.assertIn("new", devs)
        self.assertGreater(after["tracked_units"], 300.0 + 100.0)

    def test_messages_after_install_do_teach_it(self):
        before, _ = self.week()
        with self.c:
            self.c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                           ("new", "Abbot Ravi", db.iso(START), db.iso(NOW), A))
        # the same laptop, installed at the week's start: its use is certain and counts
        self.ins([("new-%d" % i, "new", START + timedelta(hours=1, minutes=10 * i), 10.0, "session") for i in range(30)])
        after, _ = self.week()
        self.assertGreater(after["budget"], before["budget"] * 1.05)

    def test_guessed_history_never_teaches_it(self):
        before, _ = self.week()
        self.ins([("g-%d" % i, "old", START + timedelta(hours=2, minutes=i), 10.0, "guess") for i in range(30)])
        after, _ = self.week()
        self.assertAlmostEqual(after["budget"], before["budget"], delta=0.01 * before["budget"])


class TestLastWeek(unittest.TestCase):
    """After a weekly reset (2026-11-09: claude-lime reset on Saturday and its
    pages just showed 0%): the new week, and Claude's last reading of the one
    before, so the pages can say "new week - last week ended at 73%"."""

    def test_the_week_before_is_carried(self):
        d = tempfile.mkdtemp()
        old = db.DB_PATH
        db.DB_PATH = os.path.join(d, "w.db")
        try:
            db.init()
            c = db.connect()
            reset = NOW - timedelta(hours=20)
            with c:
                c.execute("INSERT INTO accounts(account_id, email, plan, first_seen, last_seen) VALUES(?,?,?,?,?)",
                          (A, "llm@x.test", "default_claude_ai", "2026-09-01T00:00:00Z", db.iso(NOW)))
                c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                          ("tobin", "Tobin Alan", "2026-10-01T00:00:00Z", db.iso(NOW), A))
            # Claude's readings of the week that ended at the reset: 70% then 73%
            for at, p in ((reset - timedelta(days=2), 70.0), (reset - timedelta(days=1), 73.0)):
                db.insert_snapshot(c, "tobin", db.iso(at), None, [{"label": "Weekly - all models", "percentUsed": p,
                                                                   "resetsAt": db.iso(reset)}], A)
            # and one reading of the new week, so the new window is known
            db.insert_snapshot(c, "tobin", db.iso(reset + timedelta(hours=1)), None,
                               [{"label": "Weekly - all models", "percentUsed": 0.0, "resetsAt": db.iso(reset + timedelta(days=7))}], A)
            s = store.build(c, NOW)
            w = next(x for x in s["accounts"] if x["account_id"] == A)["weekly"]
            self.assertTrue(w["window_known"])
            self.assertEqual(w["window_start"], store._iso(reset))
            self.assertEqual((w["last_week"]["percent"], w["last_week"]["ended_at"]), (73.0, store._iso(reset)))
            c.close()
        finally:
            db.DB_PATH = old
            store.invalidate()
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
