"""The weekly Fable limit (2026-11-13, server/fable.py): a weekly limit for
Fable only, separate from the weekly all-models one; shown while an account
uses Fable; its % from a reading (typed, or Claude Code's Fable limit notice);
hidden for whoever may not see it.

Run:  python -m unittest tests.test_fable -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import db  # noqa: E402
import fable  # noqa: E402
import notices  # noqa: E402
import orgs  # noqa: E402

UTC = timezone.utc
NOW = datetime.now(UTC).replace(microsecond=0)


def row(dev, aid, hours_ago, model, units):
    return (dev, aid, NOW - timedelta(hours=hours_ago), model, 1, 1, 1, 1, units, units)


class Base(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "f.db")
        db.init()
        self.c = db.connect()

    def tearDown(self):
        self.c.close()
        db.DB_PATH = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def reading(self, aid, hours_ago, pct, resets_in_h=72, dev="dashboard-entry"):
        db.insert_snapshot(self.c, dev, db.iso(NOW - timedelta(hours=hours_ago)), None,
                           [{"label": fable.LABEL, "percentUsed": pct,
                             "resetsAt": db.iso(NOW + timedelta(hours=resets_in_h))}], aid)

    def run_(self, rows, aid="a", weekly=None):
        acc = [{"account_id": aid, "weekly": weekly or {}}]
        return fable.compute(self.c, acc, rows, set(), "_removed", NOW).get(aid)


class TestFigures(Base):

    def test_no_fable_this_week_no_section(self):
        self.assertIsNone(self.run_([row("d1", "a", 2, "claude-opus-5-5", 50.0)]))

    def test_fable_messages_without_a_reading(self):
        f = self.run_([row("d1", "a", 3, "claude-fable-5-2", 30.0), row("d2", "a", 2, "claude-fable-5-1", 10.0),
                       row("d1", "a", 1, "claude-opus-5-5", 99.0)])
        self.assertIsNotNone(f)
        self.assertIsNone(f["account"])
        self.assertFalse(f["budget_known"])
        self.assertEqual(f["messages"], 2)
        self.assertEqual([(d["device_id"], d["share"], d["percent"]) for d in f["devices"]], [("d1", 0.75, None), ("d2", 0.25, None)])

    def test_a_typed_reading_gives_the_percent_and_laptops_stay_under_it(self):
        self.reading("a", 1, 40.0)
        f = self.run_([row("d1", "a", 5, "claude-fable-5-2", 30.0), row("d2", "a", 4, "claude-fable-5-2", 10.0)])
        self.assertEqual(f["reported"], 40.0)
        self.assertEqual(f["source"], "typed")
        self.assertTrue(f["budget_known"])
        self.assertLessEqual(sum(d["percent"] for d in f["devices"]), 40.0 + 0.01)
        self.assertAlmostEqual(f["account"], 40.0, places=6)
        self.assertTrue(f["account_exact"])
        self.assertTrue(f["window_known"])

    def test_it_grows_with_fable_messages_after_the_reading(self):
        self.reading("a", 3, 20.0)
        f = self.run_([row("d1", "a", 5, "claude-fable-5-2", 20.0), row("d1", "a", 1, "claude-fable-5-2", 10.0)])
        self.assertGreater(f["account"], 20.0)
        self.assertFalse(f["account_exact"])

    def test_a_limit_notice_is_100_percent(self):
        # a reset three hours ahead, written as Claude Code writes it (whole hour, Karachi time)
        rs = (NOW + timedelta(hours=3)).astimezone(timezone(timedelta(hours=5)))
        text = "You've hit your weekly Fable limit · resets %d%s (Asia/Karachi)" % (rs.hour % 12 or 12, "am" if rs.hour < 12 else "pm")
        r = notices.reading(text, NOW - timedelta(minutes=30))
        self.assertEqual((r["kind"], r["label"]), ("weekly_model", "Weekly · Fable"))
        db.insert_snapshot(self.c, "lap", db.iso(NOW - timedelta(minutes=30)), None,
                           [{"label": r["label"], "percentUsed": 100, "resetsAt": db.iso(r["resets_at"])}], "a")
        f = self.run_([row("lap", "a", 2, "claude-fable-5-2", 50.0), row("lap", "a", 0.1, "claude-fable-5-2", 5.0)])
        self.assertTrue(f["limit"])
        self.assertEqual(f["account"], 100.0)
        self.assertEqual(f["source"], "notice")
        self.assertGreater(f["devices"][0]["beyond"], 0)                  # used after the limit was reached

    def test_the_weekly_all_models_notice_stays_weekly(self):
        self.assertEqual(notices.reading("You've hit your weekly limit · resets 6pm (Asia/Karachi)", NOW)["label"], "Weekly - all models")

    def test_a_reading_from_last_week_rolls_its_reset_forward(self):
        self.reading("a", 24 * 8, 90.0, resets_in_h=-24 * 6)                # reset 6 days ago
        f = self.run_([row("d1", "a", 2, "claude-fable-5-2", 5.0)])
        self.assertGreater(datetime.fromisoformat(f["end"].replace("Z", "+00:00")), NOW)
        self.assertIsNone(f["reported"])                                    # last week's reading isn't this week's

    def test_fable_and_mythos_count_other_models_dont(self):
        # 2026-11-24: Claude counts Mythos toward the Fable limit
        self.assertTrue(fable.is_fable("claude-fable-5-2"))
        self.assertTrue(fable.is_fable("claude-fable-5"))
        self.assertTrue(fable.is_fable("claude-mythos-5-2"))
        self.assertEqual((fable.family("claude-fable-5-2"), fable.family("claude-mythos-5-2")), ("fable", "mythos"))
        self.assertFalse(fable.is_fable("claude-opus-5-5"))
        self.assertIsNone(fable.family("claude-sonnet-5-5"))


class TestMythos(Base):
    """cobalt, 24 Nov: Rafe sent Mythos, Hadley Wade sent Fable, and Claude told Rafe
    "you've hit your Fable limit". Before, the app counted only Fable and showed
    Hadley Wade at 100% of the limit and Rafe not at all."""

    def notice(self, aid, dev, hours_ago, resets_in_h):
        self.reading(aid, hours_ago, 100.0, resets_in_h=resets_in_h, dev=dev)

    def test_mythos_counts_toward_the_fable_limit(self):
        self.notice("a", "rafe", 1, 2)
        f = self.run_([row("hadley", "a", 30, "claude-fable-5-2", 30.0), row("rafe", "a", 20, "claude-mythos-5-2", 270.0),
                       row("rafe", "a", 1.5, "claude-opus-5-5", 50.0)])
        self.assertTrue(f["limit"])
        self.assertEqual(f["account"], 100.0)
        self.assertEqual((f["messages"], f["fable_messages"], f["mythos_messages"]), (2, 1, 1))
        by = {d["device_id"]: d for d in f["devices"]}
        self.assertAlmostEqual(by["rafe"]["percent"], 90.0, places=3)      # 270 of the 300 Claude allowed
        self.assertAlmostEqual(by["hadley"]["percent"], 10.0, places=3)
        self.assertEqual((by["rafe"]["mythos_messages"], by["rafe"]["fable_messages"]), (1, 0))
        self.assertEqual(f["hit_by"], ["rafe"])
        self.assertIsNotNone(f["limit_at"])

    def test_a_week_of_mythos_only_shows_the_section(self):
        f = self.run_([row("rafe", "a", 3, "claude-mythos-5-2", 12.0)])
        self.assertIsNotNone(f)
        self.assertEqual((f["fable_messages"], f["mythos_messages"]), (0, 1))
        self.assertEqual(f["hit_by"], [])
        self.assertIsNone(f["limit_at"])

    def test_the_fable_week_is_remembered_from_an_old_notice(self):
        # a notice three weeks ago (reset Monday 13:00 then): this week's window is still exact
        self.notice("a", "rafe", 24 * 21, -24 * 20)
        f = self.run_([row("rafe", "a", 2, "claude-mythos-5-2", 5.0)])
        end = datetime.fromisoformat(f["end"].replace("Z", "+00:00"))
        self.assertTrue(f["window_known"])
        self.assertGreater(end, NOW)
        self.assertLessEqual(end - NOW, timedelta(days=7))
        old = NOW - timedelta(hours=24 * 20)
        off = round((end - old).total_seconds()) % (7 * 86400)                  # whole weeks after the old reset
        self.assertLess(min(off, 7 * 86400 - off), 60)                           # (times are stored to the minute)
        self.assertIsNone(f["reported"])
        self.assertFalse(f["limit"])


class TestWeeks(Base):
    """About a month of Fable weeks (2026-11-25): every account that used Fable or
    Mythos in the last 5 weeks, each week on its own readings."""

    def weeks(self, rows, aid="a"):
        return fable.weeks(self.c, [{"account_id": aid, "weekly": {}}], rows, set(), "_removed", NOW).get(aid)

    def test_last_weeks_limit_and_this_week_apart(self):
        # Claude's notice 3 days ago (that week's reset 2 days ago); Fable again this week, no reading
        self.reading("a", 24 * 3, 100.0, resets_in_h=-24 * 2, dev="rafe")
        ws = self.weeks([row("rafe", "a", 24 * 3 + 2, "claude-mythos-5-2", 40.0), row("hadley", "a", 24 * 3 + 3, "claude-fable-5-2", 10.0),
                         row("hadley", "a", 2, "claude-fable-5-2", 7.0)])
        self.assertEqual(len(ws), fable.WEEKS)
        self.assertTrue(ws[-1]["current"])
        last = ws[-2]
        self.assertTrue(last["limit"])
        self.assertEqual((last["account"], last["hit_by"]), (100.0, ["rafe"]))
        by = {d["device_id"]: d["percent"] for d in last["devices"]}
        self.assertAlmostEqual(by["rafe"], 80.0, places=3)
        self.assertAlmostEqual(by["hadley"], 20.0, places=3)
        cur = ws[-1]
        self.assertFalse(cur["limit"])
        self.assertIsNone(cur["account"])                       # last week's limit size isn't carried over
        self.assertEqual([d["device_id"] for d in cur["devices"]], ["hadley"])
        self.assertIsNone(cur["devices"][0]["percent"])
        for k in range(len(ws) - 1):
            self.assertEqual(ws[k]["end"], ws[k + 1]["start"])

    def test_used_only_weeks_ago(self):
        ws = self.weeks([row("d1", "a", 24 * 16, "claude-fable-5-1", 5.0)])
        self.assertEqual([w["used"] for w in ws].count(True), 1)
        self.assertIsNone(fable.compute(self.c, [{"account_id": "a", "weekly": {}}],
                                        [row("d1", "a", 24 * 16, "claude-fable-5-1", 5.0)], set(), "_removed", NOW).get("a"))

    def test_older_than_five_weeks_or_other_models_not_listed(self):
        self.assertIsNone(self.weeks([row("d1", "a", 24 * 40, "claude-fable-5-1", 5.0)]))
        self.assertIsNone(self.weeks([row("d1", "a", 24 * 3, "claude-opus-5-5", 5.0)]))

    def test_rows_reads_fable_and_mythos_only(self):
        db.insert_events(self.c, "d1", [
            {"msg_id": "u1", "ts": db.iso(NOW - timedelta(days=20)), "model": "claude-mythos-5-2", "usd": 2.0, "account_id": "a"},
            {"msg_id": "u2", "ts": db.iso(NOW - timedelta(days=2)), "model": "claude-opus-5-5", "usd": 2.0, "account_id": "a"},
            {"msg_id": "u3", "ts": db.iso(NOW - timedelta(days=50)), "model": "claude-fable-5", "usd": 2.0, "account_id": "a"}])
        got = fable.rows(self.c, NOW - timedelta(days=36), W={})
        self.assertEqual([r[3] for r in got], ["claude-mythos-5-2"])


class TestLimitNote(unittest.TestCase):
    """The bell / Health: "X reached its weekly Fable limit", only until the reset."""

    def state(self, end_in_h, limit=True):
        f = {"limit": limit, "end": db.iso(NOW + timedelta(hours=end_in_h)), "limit_at": db.iso(NOW - timedelta(hours=1)),
             "hit_by": ["rafe"], "devices": []}
        return {"accounts": [{"account_id": "a", "name": "cobalt@example.com", "fable": f, "weekly": {}}],
                "devices": [{"device_id": "rafe", "label": "Rafe"}]}

    def notes(self, st):
        import doctor
        return [x for x in doctor.data_checks(st, NOW) if x.get("group") == "fable-limit"]

    def test_reached_until_the_reset(self):
        n = self.notes(self.state(2.5))
        self.assertEqual(len(n), 1)
        self.assertIn("cobalt@example.com reached its weekly Fable limit 1 h ago (Claude told Rafe)", n[0]["text"])
        self.assertIn("until the reset in 2 h", n[0]["text"])
        self.assertEqual((n[0]["level"], n[0]["href"]), ("warn", "/accounts/a"))

    def test_gone_after_the_reset_or_without_a_limit(self):
        self.assertEqual(self.notes(self.state(-0.1)), [])
        self.assertEqual(self.notes(self.state(5, limit=False)), [])


class TestWhoSeesIt(unittest.TestCase):

    def test_the_admin_sees_it_unless_hidden(self):
        self.assertTrue(orgs.sees_fable({"role": "owner"}))
        self.assertTrue(orgs.sees_fable({"role": "owner", "hide_fable": False}))
        self.assertFalse(orgs.sees_fable({"role": "owner", "hide_fable": True}))
        self.assertFalse(orgs.sees_fable(None))


if __name__ == "__main__":
    unittest.main()
