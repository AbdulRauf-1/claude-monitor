"""Claude Code's "limit reached" notices (2026-11-04): read on the laptop, sent
by agent 3.3.16, turned into exact 100% readings with their reset times.

Run:  python -m unittest tests.test_notices -v
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
import db  # noqa: E402
import notices  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc
WEEKLY = "You've hit your weekly limit · resets Jul 27, 12pm (Asia/Karachi)"


class TestParse(unittest.TestCase):

    def test_weekly_notice_gives_the_exact_reset(self):
        r = notices.reading(WEEKLY, datetime(2026, 7, 24, 11, 18, tzinfo=UTC))
        self.assertEqual((r["kind"], r["resets_at"]), ("weekly", datetime(2026, 7, 27, 7, 0, tzinfo=UTC)))   # 12 pm PKT

    def test_session_notice_is_the_5_hour_limit(self):
        r = notices.reading("You've hit your session limit · resets 3pm (Asia/Karachi)", datetime(2026, 11, 3, 7, 0, tzinfo=UTC))
        self.assertEqual((r["kind"], r["resets_at"]), ("5h", datetime(2026, 11, 3, 10, 0, tzinfo=UTC)))

    def test_a_time_already_past_today_is_tomorrow(self):
        r = notices.reading("You've hit your session limit · resets 1am (Asia/Karachi)", datetime(2026, 11, 3, 19, 30, tzinfo=UTC))
        self.assertEqual(r["resets_at"], datetime(2026, 11, 3, 20, 0, tzinfo=UTC))

    def test_older_claude_code_format(self):
        at = datetime(2026, 7, 25, 14, 0, tzinfo=UTC)
        r = notices.reading("Claude AI usage limit reached|%d" % int((at + timedelta(hours=3)).timestamp()), at)
        self.assertEqual((r["kind"], r["resets_at"]), ("5h", at + timedelta(hours=3)))

    def test_model_limits_and_other_errors(self):
        at = datetime(2026, 7, 24, 11, 0, tzinfo=UTC)
        self.assertEqual(notices.reading("You've hit your Opus limit · resets Jul 27, 12pm (Asia/Karachi)", at)["kind"], "weekly_model")
        for t in ("API Error: 529 Overloaded", "Not logged in · Please run /login", "No response requested.", ""):
            self.assertIsNone(notices.reading(t, at))

    def test_a_reset_too_far_off_is_not_guessed(self):
        self.assertIsNone(notices.reading(WEEKLY, datetime(2026, 7, 10, 11, 0, tzinfo=UTC)))     # 17 days ahead

    def test_without_a_time_zone_database(self):
        old = notices.ZoneInfo
        notices.ZoneInfo = None
        try:
            r = notices.reading(WEEKLY, datetime(2026, 7, 24, 11, 18, tzinfo=UTC))
        finally:
            notices.ZoneInfo = old
        self.assertEqual(r["resets_at"], datetime(2026, 7, 27, 7, 0, tzinfo=UTC))


class TestIngest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "t.db")
        db.init()

    def tearDown(self):
        db.DB_PATH = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_notice_is_a_reading_at_100_percent_and_the_week_shows_limit_reached(self):
        now = datetime.now(UTC).replace(microsecond=0)
        hit = now - timedelta(hours=1)
        resets = (hit + timedelta(days=2)).astimezone(timezone(timedelta(hours=5)))
        text = "You've hit your weekly limit · resets %s %d, %d%s (Asia/Karachi)" % (
            resets.strftime("%b"), resets.day, resets.hour % 12 or 12, "am" if resets.hour < 12 else "pm")
        conn = db.connect()
        db.upsert_account(conn, {"id": "a", "email": "a@example.com", "plan": "default_claude_ai"})
        db.upsert_device(conn, "lap", label="Lap", account_id="a")
        evs = [{"msg_id": "m%d" % i, "ts": db.iso(now - timedelta(days=3, hours=i)), "usd": 30.0, "account_id": "a", "acct_src": "log"}
               for i in range(40)]
        evs.append({"msg_id": "n1", "ts": db.iso(hit), "model": "<synthetic>", "usd": 0.0, "account_id": "a", "notice": text})
        db.insert_events(conn, "lap", evs)
        snap = conn.execute("SELECT kind, percent_used, resets_at FROM limit_snapshots").fetchall()
        self.assertEqual([tuple(r) for r in snap], [("weekly", 100.0, db.iso(resets.replace(minute=0, second=0)))])
        store.invalidate()
        w = next(x for x in store.state(conn)["accounts"] if x["account_id"] == "a")["weekly"]
        self.assertTrue(w["over_limit"])
        self.assertEqual(w["account_now_at_least"], 100.0)
        self.assertFalse(w.get("near_limit"))
        # an agent sending its history's notices again: the message is already here, the reading isn't doubled
        db.insert_events(conn, "lap", [evs[-1]])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM limit_snapshots").fetchone()[0], 1)
        conn.close()


class TestAgentReadsNotices(unittest.TestCase):

    def test_extract_and_past_notices(self):
        sys.path.insert(0, os.path.join(ROOT, "agent"))
        import shipper
        line = json.dumps({"type": "assistant", "timestamp": "2026-07-24T11:18:19.127Z", "sessionId": "s", "requestId": "r1",
                           "error": "rate_limit", "isApiErrorMessage": True,
                           "message": {"id": "x1", "model": "<synthetic>", "role": "assistant", "usage": {"input_tokens": 0, "output_tokens": 0},
                                       "content": [{"type": "text", "text": WEEKLY}]}})
        other = json.dumps({"type": "assistant", "timestamp": "2026-07-24T11:20:00Z", "sessionId": "s", "requestId": "r2",
                            "message": {"id": "x2", "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 5},
                                        "content": [{"type": "text", "text": "You've hit your weekly limit, says the user"}]}})
        self.assertEqual(shipper.extract(line, "p")["notice"], WEEKLY)
        self.assertNotIn("notice", shipper.extract(other, "p"))                 # a real reply's text is never sent
        d = tempfile.mkdtemp()
        try:
            f = os.path.join(d, "t.jsonl")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(other + "\n" + line + "\n")
            found = shipper.past_notices([f], [], {})
            self.assertEqual([e["notice"] for e in found], [WEEKLY])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
