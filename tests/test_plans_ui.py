"""Claude's plan names (Pro / Max / Ultra, 2026-11-02), Ultra's missing 5-hour
limit, and the Health page's groups of notes of one kind.

Run:  python -m unittest tests.test_plans_ui -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import db  # noqa: E402
import doctor  # noqa: E402
import engine  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc


class TestPlanNames(unittest.TestCase):

    def test_names_are_claudes(self):
        self.assertEqual(engine.TIER_LABEL, {"pro": "Pro", "max5": "Max", "max20": "Ultra"})
        self.assertEqual(doctor.PLAN_NAMES, engine.TIER_LABEL)

    def test_claudes_plan_strings(self):
        for text, tier in (("default_claude_ai", "pro"), ("default_claude_pro", "pro"), ("default_claude_max_5x", "max5"),
                           ("default_claude_max", "max5"), ("default_claude_max_20x", "max20"), ("default_claude_ultra", "max20"),
                           ("Ultra", "max20"), ("Max", "max5"), (None, None), ("enterprise", None)):
            self.assertEqual(engine.tier_from_text(text), tier, text)


class TestUltraFiveHour(unittest.TestCase):
    """Ultra has no 5-hour limit for verified accounts: shown only while Claude
    still reports a 5-hour % for the account (the admin, 2026-11-02)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "t.db")
        db.init()

    def tearDown(self):
        db.DB_PATH = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def five(self, plan, reading):
        now = datetime.now(UTC).replace(microsecond=0)
        conn = db.connect()
        db.upsert_account(conn, {"id": "u", "email": "u@example.com", "plan": plan})
        db.upsert_device(conn, "lap", label="Lap", account_id="u")
        db.insert_events(conn, "lap", [{"msg_id": "m%d" % i, "ts": db.iso(now - timedelta(minutes=60 - 5 * i)), "usd": 5.0,
                                        "weighted": 5.0, "account_id": "u", "acct_src": "log"} for i in range(6)])
        if reading is not None:
            db.insert_snapshot(conn, "lap", db.iso(now - timedelta(minutes=20)), plan,
                               [{"label": "5-hour limit", "percentUsed": reading, "resetsAt": db.iso(now + timedelta(hours=3))}],
                               account_id="u")
        s = store.state(conn, now=now)
        conn.close()
        a = next(x for x in s["accounts"] if x["account_id"] == "u")
        return a, s

    def test_ultra_without_a_5_hour_reading_has_no_limit(self):
        a, s = self.five("default_claude_ultra", None)
        self.assertEqual(a["tier"], "max20")
        self.assertTrue(a["five_no_limit"])
        self.assertTrue((a["five_now"] or {}).get("no_limit"))
        lap = next(d for d in s["devices"] if d["device_id"] == "lap")
        self.assertTrue(all(w["no_limit"] for w in lap["five_hour"]))

    def test_ultra_while_claude_reports_a_5_hour_percent_shows_it(self):
        a, _ = self.five("default_claude_max_20x", 12)
        self.assertFalse(a["five_no_limit"])
        self.assertEqual(a["five_now"]["reported"], 12)

    def test_ultra_whose_latest_desktop_entry_has_no_5_hour_percent(self):
        # cobalt / indigo, 2026-11-02: the desktop app sends a weekly % but no 5-hour one
        conn = db.connect()
        db.upsert_account(conn, {"id": "u", "email": "u@example.com", "plan": "default_claude_max_20x"})
        conn.close()
        a, _ = self.five("default_claude_max_20x", 12)
        conn = db.connect()
        with conn:
            conn.execute("INSERT INTO plan_usage(account_id, device_id, t, five_hour, seven_day) VALUES('u', 'lap', ?, NULL, 40)",
                         (db.iso(datetime.now(UTC)),))
        store.invalidate()
        a2 = next(x for x in store.state(conn)["accounts"] if x["account_id"] == "u")
        conn.close()
        self.assertFalse(a["five_no_limit"])
        self.assertTrue(a2["five_no_limit"])

    def test_pro_always_has_a_5_hour_limit(self):
        a, _ = self.five("default_claude_ai", None)
        self.assertFalse(a["five_no_limit"])


class TestHealthGroups(unittest.TestCase):

    def test_item_carries_its_group(self):
        self.assertEqual(doctor._item("info", "laptops", "x", group="deleted-use:A")["group"], "deleted-use:A")
        self.assertNotIn("group", doctor._item("warn", "laptops", "x"))

    def test_repeated_notes_share_a_group(self):
        now = datetime(2026, 11, 2, 12, tzinfo=UTC)
        ago = lambda h: (now - timedelta(hours=h)).isoformat()
        devs = [{"device_id": "d%d" % i, "label": "Lap %d" % i, "status": "reporting", "last_seen": ago(0),
                 "agent": {"version": "3.3.15", "deleted_use": [{"name": "Account b4", "events": 5, "samples": 0,
                                                                 "first": ago(5), "last": ago(1)}]}} for i in range(3)]
        items = doctor.data_checks({"accounts": [], "devices": devs, "readings": [], "fits": {}}, now)
        g = [x for x in items if x.get("group") == "deleted-use:Account b4"]
        self.assertEqual(len(g), 3)
        self.assertTrue(all(x["level"] == "info" and x["area"] == "laptops" for x in g))


if __name__ == "__main__":
    unittest.main()
