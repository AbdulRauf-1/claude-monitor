"""Plan changes (2026-11-10): an old plan in a laptop's account history must not
change an account's plan (cobalt flipped Pro / Ultra every minute), and a plan
change only Claude's own readings show is found (indigo Ultra -> Max while every
laptop still reported Ultra): only Ultra has no 5-hour limit.

Run:  python -m unittest tests.test_planchange -v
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
import planchange  # noqa: E402
import store  # noqa: E402
import weights  # noqa: E402

UTC = timezone.utc
NOW = datetime.now(UTC).replace(microsecond=0)


class Base(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "p.db")
        db.init()
        self.c = db.connect()
        weights.reset()
        store.invalidate()

    def tearDown(self):
        self.c.close()
        db.DB_PATH = self.old
        weights.reset()
        store.invalidate()
        shutil.rmtree(self.dir, ignore_errors=True)

    def account(self, aid, plan, samples):
        """samples: [(hours ago, five_hour or None, seven_day)]"""
        db.upsert_account(self.c, {"id": aid, "email": aid + "@example.com", "plan": plan})
        db.upsert_device(self.c, "lap-" + aid, label="Lap " + aid, account_id=aid)
        db.insert_events(self.c, "lap-" + aid, [{"msg_id": "%s-%d" % (aid, i), "ts": db.iso(NOW - timedelta(hours=40 - i)),
                                                 "usd": 20.0, "weighted": 20.0, "account_id": aid, "acct_src": "log",
                                                 "model": "claude-opus-5"} for i in range(40)])
        db.insert_plan_usage(self.c, "lap-" + aid, [{"t": db.iso(NOW - timedelta(hours=h)), "account_id": aid,
                                                     "five_hour": f, "seven_day": w} for h, f, w in samples])

    def acct(self, s, aid):
        return next(a for a in s["accounts"] if a["account_id"] == aid)


class TestHistoryPlans(Base):

    def test_an_old_plan_from_a_laptops_history_doesnt_change_the_plan(self):
        db.upsert_account(self.c, {"id": "c", "plan": "default_claude_max_20x"})
        db.upsert_account(self.c, {"id": "c", "plan": "default_claude_ai"}, current=False)
        self.assertEqual(self.c.execute("SELECT plan FROM accounts WHERE account_id='c'").fetchone()[0], "default_claude_max_20x")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM plan_changes").fetchone()[0], 0)
        # ... but fills in a plan nobody reported yet, and the current account's report still changes it
        db.upsert_account(self.c, {"id": "n", "plan": "default_claude_max_5x"}, current=False)
        self.assertEqual(self.c.execute("SELECT plan FROM accounts WHERE account_id='n'").fetchone()[0], "default_claude_max_5x")
        db.upsert_account(self.c, {"id": "c", "plan": "default_claude_max_5x"})
        self.assertEqual(self.c.execute("SELECT plan FROM accounts WHERE account_id='c'").fetchone()[0], "default_claude_max_5x")


class TestReadingsShowAChange(Base):

    def test_no_longer_ultra(self):
        # Ultra (no 5-hour %) until 20 h ago, then two samples with one
        self.account("im", "default_claude_max_20x",
                     [(h, None, 40.0 + (30 - h)) for h in range(30, 19, -2)] + [(6, 2.0, 2.0), (5, 5.0, 3.0)])
        ch = planchange.detect(self.c)
        self.assertEqual(set(ch), {"im"})
        self.assertFalse(ch["im"]["ultra_now"])
        self.assertEqual(ch["im"]["tier_before"], "max20")
        s = store.build(self.c, NOW)
        a = self.acct(s, "im")
        self.assertEqual((a["tier"], a["tier_source"], a["tier_confidence"]), ("max5", "changed", "low"))
        self.assertEqual((a["plan_change"]["from"], a["plan_change"]["to"]), ("max20", "max5"))
        warn = [h for h in s["health"]["items"] if "changed its plan" in h["text"]]
        self.assertTrue(warn and warn[0]["level"] == "warn" and (warn[0].get("action") or {}).get("act") == "ask-plan", warn)
        # the admin picks Pro: it wins over the old reported Ultra
        with self.c:
            self.c.execute("UPDATE accounts SET tier_override='pro' WHERE account_id='im'")
        store.invalidate()
        a = self.acct(store.build(self.c, NOW), "im")
        self.assertEqual((a["tier"], a["tier_source"]), ("pro", "override"))
        # an old override saying Ultra doesn't count against the readings
        with self.c:
            self.c.execute("UPDATE accounts SET tier_override='max20' WHERE account_id='im'")
        store.invalidate()
        self.assertEqual(self.acct(store.build(self.c, NOW), "im")["tier_source"], "changed")
        # a laptop reports the new plan name: that is the plan, and Health only notes the change
        db.upsert_account(self.c, {"id": "im", "plan": "default_claude_max_5x"})
        store.invalidate()
        s = store.build(self.c, NOW)
        a = self.acct(s, "im")
        self.assertEqual((a["tier"], a["tier_source"]), ("max5", "reported"))
        note = [h for h in s["health"]["items"] if "changed its plan" in h["text"]]
        self.assertTrue(note and note[0]["level"] == "info", note)

    def test_became_ultra(self):
        self.account("up", "default_claude_ai", [(h, 10.0, 20.0) for h in range(30, 19, -2)] + [(6, None, 1.0), (5, None, 2.0)])
        a = self.acct(store.build(self.c, NOW), "up")
        self.assertEqual((a["tier"], a["tier_source"], a["tier_confidence"]), ("max20", "changed", "high"))
        self.assertEqual(a["plan_change"]["from"], "pro")

    def test_max20x_renamed_ultra_is_no_change(self):
        # Claude's Max 20x became Ultra (no 5-hour limit) under the same plan name
        self.account("ch", "default_claude_max_20x", [(h, 10.0, 20.0) for h in range(30, 19, -2)] + [(6, None, 30.0), (5, None, 31.0)])
        self.assertEqual(planchange.detect(self.c), {})
        a = self.acct(store.build(self.c, NOW), "ch")
        self.assertEqual((a["tier"], a["tier_source"], a["plan_change"]), ("max20", "reported", None))

    def test_one_sample_is_not_a_change(self):
        self.account("bl", "default_claude_max_20x", [(h, None, 20.0 + (30 - h)) for h in range(30, 7, -2)] + [(5, 3.0, 40.0)])
        self.assertEqual(planchange.detect(self.c), {})

    def test_pro_and_max_never_look_changed(self):
        self.account("p", "default_claude_ai", [(h, 0.0 if h % 3 else 12.0, 30 - h) for h in range(30, 0, -1)])
        self.assertEqual(planchange.detect(self.c), {})


class TestBudgetAcrossAChange(unittest.TestCase):

    def test_steps_before_the_change_count_with_the_old_plan(self):
        t = datetime(2026, 11, 1, tzinfo=UTC)
        mk = lambda aid, h0, h1, d: engine.Gap(aid, "weekly", t + timedelta(hours=h0), t + timedelta(hours=h1), d, 100.0, True)
        gs = [mk("a", 0, 2, 1.0), mk("a", 2, 4, 1.0), mk("a", 4, 30, 1.0), mk("a", 30, 32, 1.0), mk("b", 0, 2, 1.0)]
        accts = {"a": engine.Account("a", "max20", changed_at=(t + timedelta(hours=10), t + timedelta(hours=28)),
                                     ultra_now=False, tier_before="max20"), "b": engine.Account("b", "pro")}
        out, before = engine.split_at_change(gs, accts)
        self.assertEqual([g.account_id for g in out], ["a" + engine.BEFORE, "a" + engine.BEFORE, "a", "b"])
        self.assertEqual(before, {"a" + engine.BEFORE: "max20"})


if __name__ == "__main__":
    unittest.main()
