"""Two laptops with the same name (2026-11-25, Alina Amory: an old and a new
computer both set up with her name). Pages tell them apart by the computer's
name; a rename on the laptop or in the app adds or drops that by itself; Health
notes an old one still switched on while the other is in use.

Run:  python -m unittest tests.test_twins -v
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import doctor  # noqa: E402
import store  # noqa: E402

NOW = datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc)
OLD, NEW = "desktop-e1testb-42a950ed", "desktop-01testa-0d0d0d04"


class TestNames(unittest.TestCase):

    def test_the_computer_from_the_laptop_id(self):
        self.assertEqual(store.computer(NEW), "DESKTOP-01TESTA")
        self.assertEqual(store.computer("my-mac-book-0123abcd"), "MY-MAC-BOOK")
        self.assertEqual(store.computer("odd"), "ODD")

    def test_unique_names_stay_as_they_are(self):
        n = store.shown_names({OLD: {"label": "Alina Amory"}, NEW: {"label": "Tobin Alan"}})
        self.assertEqual(n, {OLD: "Alina Amory", NEW: "Tobin Alan"})

    def test_two_alike_get_their_computer(self):
        n = store.shown_names({OLD: {"label": "Alina Amory"}, NEW: {"label": "alina  amory "}})
        self.assertEqual(n[OLD], "Alina Amory · DESKTOP-E1TESTB")
        self.assertEqual(n[NEW], "alina  amory  · DESKTOP-01TESTA")

    def test_the_same_computer_name_too_gets_the_id_end(self):
        a, b = "desktop-x-0000aaaa", "desktop-x-0000bbbb"
        n = store.shown_names({a: {"label": "Sara"}, b: {"label": "Sara"}})
        self.assertEqual((n[a], n[b]), ("Sara · DESKTOP-X #aaaa", "Sara · DESKTOP-X #bbbb"))

    def test_a_rename_in_the_app_or_on_the_laptop_decides(self):
        # renamed in the app: the names differ, no computer
        n = store.shown_names({OLD: {"label": "Alina Amory", "display_name": "Alina (old PC)"}, NEW: {"label": "Alina Amory"}})
        self.assertEqual(n, {OLD: "Alina (old PC)", NEW: "Alina Amory"})
        # a rename that makes two alike: the computer comes back
        n = store.shown_names({OLD: {"label": "Alina Amory", "display_name": "Tobin Alan"}, NEW: {"label": "Tobin Alan"}})
        self.assertEqual(n[OLD], "Tobin Alan · DESKTOP-E1TESTB")

    def test_a_removed_laptop_doesnt_count(self):
        n = store.shown_names({OLD: {"label": "Alina Amory", "hidden_at": "2026-11-25T08:00:00Z"}, NEW: {"label": "Alina Amory"}})
        self.assertEqual(n[NEW], "Alina Amory")


class TestOldTwinNote(unittest.TestCase):

    def state(self, old_last_days, old_status="reporting", new_last_days=0.5):
        def d(did, days, status):
            return {"device_id": did, "label": "Alina Amory · " + store.computer(did), "name": "Alina Amory", "twin": True,
                    "status": status, "last_message": (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ") if days is not None else None,
                    "accounts": {}, "agent": {}}
        return {"accounts": [], "devices": [d(OLD, old_last_days, old_status), d(NEW, new_last_days, "reporting")]}

    def notes(self, st):
        return [x for x in doctor.data_checks(st, NOW) if x.get("group") == "old-twin"]

    def test_an_old_computer_still_on(self):
        n = self.notes(self.state(12))
        self.assertEqual(len(n), 1)
        self.assertEqual((n[0]["level"], n[0]["href"]), ("info", "/laptops/" + OLD))
        self.assertIn("Alina Amory · DESKTOP-E1TESTB has sent no Claude Code message for 12 days", n[0]["text"])
        self.assertIn("while Alina Amory · DESKTOP-01TESTA is in use", n[0]["text"])

    def test_no_note_when_both_work_or_the_old_one_is_off(self):
        self.assertEqual(self.notes(self.state(3)), [])
        self.assertEqual(self.notes(self.state(12, old_status="silent")), [])
        self.assertEqual(self.notes(self.state(12, new_last_days=9)), [])


if __name__ == "__main__":
    unittest.main()
