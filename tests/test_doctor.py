"""The doctor (server/doctor.py): data checks on the app's state and the
server checks run by the timer, on a scratch database.

Run:  python -m unittest tests.test_doctor -v
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))

UTC = timezone.utc
NOW = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)


def acct(aid, **kw):
    a = {"account_id": aid, "name": aid + "@x.com", "named": True, "tier": "max20",
         "weekly": {"devices": [], "account_now_at_least": None, "reported": None, "reported_at": None,
                    "over_limit": False},
         "five_now": None}
    a.update(kw)
    return a


def state(**kw):
    s = {"accounts": [], "devices": [], "doubtful": [], "unlinked": [], "fits": {}}
    s.update(kw)
    return s


class TestDataChecks(unittest.TestCase):

    def setUp(self):
        import doctor
        self.d = doctor

    def levels(self, s):
        return [(x["level"], x["area"]) for x in self.d.data_checks(s, NOW)]

    def test_all_clean_means_no_items(self):
        a = acct("a", weekly={"devices": [{"device_id": "pc", "percent": 10.0, "units": 5.0}], "account_now_at_least": 30.0,
                              "reported": 30.0, "reported_at": "2026-10-17T11:00:00Z", "over_limit": False})
        self.assertEqual(self.d.data_checks(state(accounts=[a]), NOW), [])

    def test_laptop_above_account_is_a_problem(self):
        a = acct("a", weekly={"devices": [{"device_id": "pc", "percent": 86.5, "units": 5.0}], "account_now_at_least": 44.0,
                              "reported": 43.0, "reported_at": "2026-10-17T11:00:00Z", "over_limit": False},
                 five_now={"account_now": 10.0, "devices": {"pc": 20.0}})
        self.assertEqual([lv for lv in self.levels(state(accounts=[a])) if lv[0] == "bad"], [("bad", "numbers")] * 2)

    def test_doubtful_reading_has_a_delete_action(self):
        s = state(doubtful=[{"account_id": "a", "account": "a@x.com", "kind": "weekly", "at": "2026-10-17T10:00:00Z",
                             "percent": 4.0, "reason": "far too low", "id": 17}])
        items = self.d.data_checks(s, NOW)
        self.assertEqual(items[0]["action"], {"act": "delete-reading", "id": 17})
        self.assertIn("2 h ago", items[0]["text"])
        self.assertNotIn("2026", items[0]["text"])

    def test_old_reading_on_a_used_account(self):
        a = acct("a", weekly={"devices": [{"device_id": "pc", "percent": 5.0, "units": 5.0}], "account_now_at_least": 25.0,
                              "reported": 20.0, "reported_at": "2026-10-16T20:00:00Z", "over_limit": False})
        self.assertIn(("info", "readings"), self.levels(state(accounts=[a])))
        texts = " ".join(x["text"] for x in self.d.data_checks(state(accounts=[a]), NOW))
        self.assertNotIn("Type", texts)                 # nobody is asked to type a %

    def test_plan_unknown_and_unnamed(self):
        a = acct("a", tier=None, named=False, weekly={"devices": [{"device_id": "pc", "percent": None, "units": 5.0}],
                                                      "account_now_at_least": None, "reported": None, "reported_at": None,
                                                      "over_limit": False})
        lv = self.levels(state(accounts=[a]))
        self.assertIn(("warn", "accounts"), lv)
        self.assertIn(("info", "accounts"), lv)

    def test_task_result_only_matters_when_the_laptop_stopped(self):
        def texts(status, code):
            d = {"device_id": "s", "label": "soren", "status": status, "last_seen": "2026-10-17T11:59:00Z",
                 "agent": {"version": "3.3.9", "health": {"started_by": "task", "task": {"state": "Running", "last_result": code}}}}
            return " | ".join(x["text"] for x in self.d.data_checks(state(devices=[d]), NOW) if x["area"] == "laptops")
        # soren, 2026-10-27: one start skipped at start-up (a run was still going), reporting every minute
        self.assertEqual(texts("reporting", 0x800710E0), "")
        self.assertEqual(texts("reporting", 0x80070002), "")          # any code: while it reports, nothing's wrong
        self.assertIn("last scheduled run failed (code 0x80070002)", texts("late", 0x80070002))
        self.assertEqual(texts("late", 0x800710E0), "")               # a skipped start never explains silence

    def test_plan_question_for_the_admin(self):
        # unknown: asked straight out, with the plans as one-click buttons
        w = {"devices": [{"device_id": "pc", "percent": None, "units": 5.0}], "account_now_at_least": None,
             "reported": None, "reported_at": None, "over_limit": False}
        a = acct("farley", tier=None, weekly=w)
        ask = [x for x in self.d.data_checks(state(accounts=[a]), NOW) if (x.get("action") or {}).get("act") == "ask-plan"]
        self.assertEqual(len(ask), 1)
        self.assertTrue(ask[0]["text"].startswith("Which plan is farley@x.com?") and ask[0]["level"] == "warn", ask)
        self.assertEqual(ask[0]["action"]["account_id"], "farley")
        # detected: asked to confirm (it can be wrong), the detected plan preselected
        b = acct("shop", tier="pro", tier_source="detected", weekly=dict(w, devices=[{"device_id": "pc", "percent": 10.0, "units": 5.0}]))
        ask = [x for x in self.d.data_checks(state(accounts=[b]), NOW) if (x.get("action") or {}).get("act") == "ask-plan"]
        self.assertTrue(ask and ask[0]["level"] == "info" and "looks like Pro" in ask[0]["text"]
                        and ask[0]["action"]["detected"] == "pro", ask)
        # set by the admin: nothing to ask
        c = acct("set", tier="pro", tier_source="override", weekly=dict(w, devices=[{"device_id": "pc", "percent": 10.0, "units": 5.0}]))
        self.assertFalse([x for x in self.d.data_checks(state(accounts=[c]), NOW) if (x.get("action") or {}).get("act") == "ask-plan"])

    def test_laptops_silent_old_agent_failed_update_unlinked(self):
        devs = [{"device_id": "s", "label": "s", "status": "silent", "last_seen": "2026-10-14T12:00:00Z", "agent": {}},
                {"device_id": "o", "label": "o", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z",
                 "agent": {"needs_reinstall": True}},
                {"device_id": "u", "label": "u", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z",
                 "agent": {"version": "3.1.0", "update_available": True}},
                {"device_id": "n", "label": "n", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z",
                 "agent": {"version": "3.2.0", "update_available": True}},
                {"device_id": "e", "label": "e", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z",
                 "agent": {"version": "3.2.0", "error": "rolled back"}}]
        items = self.d.data_checks(state(devices=devs, unlinked=["x"]), NOW)
        text = " | ".join(x["text"] for x in items)
        self.assertIn("s hasn't reported for 3 days", text)
        self.assertIn("too old to restart itself: run the agent's installer", text)   # no version: old
        self.assertIn("older than 3.0", text)
        self.assertIn("agent 3.1.0", text)
        self.assertNotIn("agent 3.2.0, which", text)          # 3.2+ updates itself
        self.assertIn("rolled back", text)
        self.assertIn("no account", text)

    def test_laptop_quiet_for_an_hour_is_flagged(self):
        # agents check in every 5 minutes even when idle: an hour of silence means off, asleep or not running
        devs = [{"device_id": "a", "label": "Alan", "status": "silent", "last_seen": "2026-10-16T19:00:00Z", "agent": {}},
                {"device_id": "b", "label": "Bob", "status": "reporting", "last_seen": "2026-10-17T11:56:00Z", "agent": {}}]
        text = " | ".join(x["text"] for x in self.d.data_checks(state(devices=devs), NOW) if x["area"] == "laptops")
        self.assertIn("Alan hasn't reported for 17 h", text)
        self.assertNotIn("Bob", text)

    def test_desktop_app_open_without_code_means_chat(self):
        d = {"device_id": "s", "label": "soren", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z", "agent": {},
             "account_now": "a", "last_sample": "2026-10-17T11:30:00Z", "last_message": "2026-10-15T10:00:00Z"}
        items = self.d.data_checks(state(accounts=[acct("a")], devices=[d]), NOW)
        self.assertTrue(any("Claude chat" in x["text"] and "soren" in x["text"] and "2 days" in x["text"] for x in items), items)
        d2 = dict(d, last_message="2026-10-17T11:00:00Z")
        self.assertFalse(any("Claude chat" in x["text"] for x in self.d.data_checks(state(accounts=[acct("a")], devices=[d2]), NOW)))
        # a laptop that never sent one (iris kendall, 2026-10-30): "has sent ... yet", not "for ever"
        d3 = dict(d, last_message=None)
        t = [x["text"] for x in self.d.data_checks(state(accounts=[acct("a")], devices=[d3]), NOW) if "Claude chat" in x["text"]]
        self.assertTrue(t and "has sent no Claude Code messages yet" in t[0] and "ever" not in t[0].split("yet")[0][-12:], t)

    def test_no_reading_this_week_yet_is_said_plainly(self):
        # claude-cyan, 2026-10-30, just after its reset: not "its exact % was last read never this week"
        d = {"device_id": "u", "label": "Upton", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z", "agent": {},
             "account_now": "a", "last_message": "2026-10-17T11:50:00Z", "apps": [{"app": "Claude desktop app"}]}
        a = acct("a", weekly={"devices": [], "account_now_at_least": None, "reported": None, "reported_at": None,
                              "over_limit": False, "window_known": True})
        t = [x["text"] for x in self.d.data_checks(state(accounts=[a], devices=[d]), NOW) if x["area"] == "readings"]
        self.assertTrue(t and "no exact reading this week yet; it is estimated from every message of Upton" in t[0], t)
        self.assertNotIn("never", t[0])

    def test_account_in_use_whose_percent_is_not_read_names_laptops_and_programs(self):
        a = acct("a", weekly={"devices": [{"device_id": "s", "percent": 5.0, "units": 5.0}], "account_now_at_least": 76.0,
                              "reported": 74.0, "reported_at": "2026-10-17T07:00:00Z", "over_limit": False})
        devs = [{"device_id": "s", "label": "soren", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z", "agent": {},
                 "account_now": "a", "last_message": "2026-10-17T11:50:00Z", "apps": [{"app": "VS Code", "messages": 9}]},
                {"device_id": "m", "label": "morgan's", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z", "agent": {},
                 "account_now": "a", "last_message": "2026-10-17T11:40:00Z", "apps": [{"app": "terminal", "messages": 3}]}]
        items = [x for x in self.d.data_checks(state(accounts=[a], devices=devs), NOW) if x["area"] == "readings"]
        self.assertEqual(len(items), 1, items)
        t = items[0]["text"]
        self.assertTrue("soren and morgan's" in t and "VS Code" in t and "terminal" in t and "5 h ago" in t, t)
        # read 30 minutes ago: nothing to say
        a["weekly"]["reported_at"] = "2026-10-17T11:30:00Z"
        self.assertFalse([x for x in self.d.data_checks(state(accounts=[a], devices=devs), NOW) if x["area"] == "readings"])

    def test_desktop_app_usage_record_problems(self):
        base = {"device_id": "s", "label": "soren", "status": "reporting", "last_seen": "2026-10-17T11:59:00Z", "agent": {},
                "account_now": "a", "last_message": "2026-10-17T11:50:00Z",
                "apps": [{"app": "Claude desktop app", "entrypoint": "claude-desktop", "messages": 40, "last": "2026-10-17T11:50:00Z"}]}
        def texts(dg):
            return " | ".join(x["text"] for x in self.d.data_checks(state(devices=[dict(base, desktop=dg)]), NOW) if x["area"] == "laptops")
        def levels(dg):
            return [x["level"] for x in self.d.data_checks(state(devices=[dict(base, desktop=dg)]), NOW) if x["area"] == "laptops"]
        old = {"app": True, "file": True, "changed": "2026-10-17T05:25:00Z", "latest": "2026-10-17T05:25:00Z"}
        t = texts(old)
        self.assertTrue("exact check of the account's % hasn't run since 6 h ago" in t and "Nothing is lost" in t, t)
        self.assertEqual(levels(old), ["info"])                   # the % goes on updating: information, not a fault
        # the desktop app paused its own check (tray icon not opened for a day): said as information,
        # the % keeps updating from every message - no tray click is required
        paused = dict(old, tray_open="2026-10-16T05:10:00Z")
        t = texts(paused)
        self.assertTrue("paused its own exact check" in t and "last opened 30 h ago" in t
                        and "keeps updating from every message, every minute" in t, t)
        self.assertEqual(levels(paused), ["info"])
        # tray opened recently but no record: not the tray, so point at the connection
        self.assertIn("check that laptop's internet", texts({"app": True, "file": True, "changed": "2026-10-17T05:25:00Z",
                                                             "tray_open": "2026-10-17T03:00:00Z"}))
        self.assertEqual(levels({"app": True, "file": True, "changed": "2026-10-17T05:25:00Z",
                                 "tray_open": "2026-10-17T03:00:00Z"}), ["warn"])     # a real fault
        # one hour without an entry is normal (the app skips some): no alarm
        self.assertEqual(texts({"app": True, "file": True, "changed": "2026-10-17T10:50:00Z", "latest": "2026-10-17T10:50:00Z",
                                "latest_org_known": True, "sent_upto": "2026-10-17T10:50:00Z", "tray_open": "2026-10-17T02:00:00Z"}), "")
        self.assertIn("keeps no usage record", texts({"app": True, "file": False}))
        # desktop app messages arrive, but the agent finds none of the app's data (the app moved it)
        self.assertIn("can't find the app's data folder", texts({"app": False, "file": False}))
        self.assertEqual(levels({"app": False, "file": False}), ["warn"])
        self.assertIn("can't match to an account", texts({"app": True, "file": True, "changed": "2026-10-17T11:45:00Z",
                                                         "latest": "2026-10-17T11:45:00Z", "latest_org_known": False}))
        self.assertIn("haven't reached the server", texts({"app": True, "file": True, "changed": "2026-10-17T11:45:00Z",
                                                          "latest": "2026-10-17T11:45:00Z", "latest_org_known": True,
                                                          "sent_upto": "2026-10-17T09:00:00Z", "last_result": "plan use: not sent (timeout)"}))
        self.assertEqual(texts({"app": True, "file": True, "changed": "2026-10-17T11:45:00Z", "latest": "2026-10-17T11:45:00Z",
                                "latest_org_known": True, "sent_upto": "2026-10-17T11:45:00Z"}), "")

    def test_deleted_account_back(self):
        back = {"restored_at": "2026-10-17T11:00:00Z", "deleted_at": "2026-10-16T12:00:00Z"}
        s = state(accounts=[acct("a", restored=dict(back, restored_by="pc")),
                            acct("b", restored=dict(back, restored_by="admin")),
                            acct("c", restored=dict(back, restored_at="2026-10-09T11:00:00Z", restored_by="pc"))],
                  devices=[{"device_id": "pc", "label": "Upton"}])
        out = {x["href"]: x for x in self.d.data_checks(s, NOW) if "deleted permanently" in x["text"]}
        self.assertEqual(sorted(out), ["/accounts/a", "/accounts/b"])           # shown for 7 days
        self.assertIn("came back by itself: Upton used it again", out["/accounts/a"]["text"])
        self.assertIn("was restored by the admin", out["/accounts/b"]["text"])
        for x in out.values():
            self.assertEqual(x["level"], "info")
            self.assertIn("send their history for it again", x["text"])

    def test_desktop_entries_whose_account_cant_be_told(self):
        app = [{"entrypoint": "claude-desktop", "last": "2026-10-17T11:30:00Z"}]
        dg = {"app": True, "file": True, "changed": "2026-10-17T11:50:00Z", "latest": "2026-10-17T11:50:00Z",
              "latest_org_known": True, "sent_upto": "2026-10-01T10:00:00Z", "last_result": "plan use: 3 sample(s)"}
        lap = lambda **kw: {"device_id": "pc", "label": "Aston", "apps": app, "desktop": dict(dg, **kw)}
        hit = lambda s: [x for x in self.d.data_checks(s, NOW) if "desktop app's usage entries" in x["text"]]
        # the agent says why: nothing is broken, an info note names the reason
        x = hit(state(devices=[lap(skipped={"shared_org": 77})]))
        self.assertTrue(x and x[0]["level"] == "info" and "77 of the" in x[0]["text"]
                        and "more than one account" in x[0]["text"], x)
        # no reason given (older agents, or a real sending problem): a warning, as before
        x = hit(state(devices=[lap()]))
        self.assertTrue(x and x[0]["level"] == "warn" and "haven't reached the server" in x[0]["text"], x)

    def test_laptop_back_after_the_setup_ran_again(self):
        devs = [{"device_id": "a", "label": "Alan Ravi Cherie", "agent": {"restored": {"at": "2026-10-17T11:00:00Z",
                 "from": "deleted", "after": "2026-10-10T07:00:00Z"}}},
                {"device_id": "b", "label": "Old", "agent": {"restored": {"at": "2026-10-09T11:00:00Z", "from": "removed"}}}]
        out = [x for x in self.d.data_checks(state(devices=devs), NOW) if "came back by itself" in x["text"]]
        self.assertEqual(len(out), 1)                                            # shown for 7 days
        self.assertEqual(out[0]["level"], "info")
        self.assertIn("Alan Ravi Cherie came back by itself: the setup was run on it again", out[0]["text"])
        self.assertIn("deleted permanently", out[0]["text"])

    def test_budget_set_below_what_readings_prove(self):
        s = state(fits={"weekly": {"source": "set", "budget": 80.0, "floor": 159.6}, "5h": {"source": "estimate"}})
        lv = self.levels(s)
        self.assertIn(("warn", "budget"), lv)
        self.assertIn(("info", "budget"), lv)


class TestSystemChecks(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cum-doc-")
        self.path = os.path.join(self.tmp, "d.db")
        os.environ["CUM_DB"] = self.path
        os.environ["CUM_BACKUP_DIR"] = os.path.join(self.tmp, "bk")
        os.environ["CUM_RELEASE_DIR"] = os.path.join(self.tmp, "rel")
        os.environ.pop("CUM_PUBLIC_HOST", None)
        import make_demo_db
        make_demo_db.build(self.path, os.path.join(self.tmp, "rel"))
        import db
        db.DB_PATH = self.path
        self.db = db
        import doctor
        self.d = doctor

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in ("CUM_BACKUP_DIR",):
            os.environ.pop(k, None)

    def test_backup_made_tested_and_only_30_kept(self):
        bk = os.environ["CUM_BACKUP_DIR"]
        os.makedirs(bk)
        old = datetime.now(UTC) - timedelta(days=2)
        for i in range(32):
            p = os.path.join(bk, "auto-2026%04d-0000.db" % i)
            open(p, "w").close()
            os.utime(p, (old.timestamp() - i, old.timestamp() - i))
        rep = self.d.system_checks(fix=True)
        self.assertTrue(any("Backup made and tested" in f for f in rep["fixed"]), rep)
        left = sorted(os.listdir(bk))
        self.assertEqual(len(left), 30)
        self.assertTrue(any(n.startswith("auto-" + datetime.now(UTC).strftime("%Y%m%d")) for n in left))
        # a second run the same day makes no new backup
        rep2 = self.d.system_checks(fix=True)
        self.assertFalse(any("Backup made" in f for f in rep2["fixed"]))
        self.assertTrue(any(x["level"] == "ok" and x["text"].startswith("Backups:") for x in rep2["items"]))

    def test_expired_sessions_removed(self):
        c = self.db.connect()
        with c:
            c.execute("INSERT INTO sessions(token_hash, username, created_at, expires_at, last_seen) VALUES('x','admin',?,?,?)",
                      ("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "2026-01-01T00:00:00Z"))
        c.close()
        rep = self.d.system_checks(fix=True)
        self.assertTrue(any("expired sign-in" in f for f in rep["fixed"]), rep["fixed"])

    def test_release_fingerprint_checked(self):
        rel = os.environ["CUM_RELEASE_DIR"]
        os.makedirs(rel, exist_ok=True)
        with open(os.path.join(rel, "claude-usage-agent.zip"), "wb") as fh:
            fh.write(b"zip bytes")
        good = hashlib.sha256(b"zip bytes").hexdigest()
        with open(os.path.join(rel, "manifest.json"), "w") as fh:
            json.dump({"version": "9.9.9", "sha256": good}, fh)
        rep = self.d.system_checks()
        self.assertTrue(any(x["level"] == "ok" and "9.9.9" in x["text"] for x in rep["items"]))
        with open(os.path.join(rel, "claude-usage-agent.zip"), "wb") as fh:
            fh.write(b"tampered")
        rep = self.d.system_checks()
        self.assertTrue(any(x["level"] == "bad" and "fingerprint" in x["text"] for x in rep["items"]))

    def test_report_saved_and_shown_in_the_app(self):
        self.d.system_checks(fix=True)
        import store
        c = self.db.connect()
        try:
            store.invalidate()
            s = store.build(c, datetime.now(UTC))
        finally:
            c.close()
        sysrep = s["health"]["system"]
        self.assertTrue(sysrep and "Database intact." in sysrep["ok"])

    def test_late_doctor_is_reported(self):
        self.d.system_checks(fix=True)
        import store
        c = self.db.connect()
        try:
            store.invalidate()
            s = store.build(c, datetime.now(UTC) + timedelta(hours=1))
        finally:
            c.close()
        self.assertTrue(any("server checks last ran" in x["text"] for x in s["health"]["items"]))


if __name__ == "__main__":
    unittest.main()



class TestRescueAndHiddenNotes(unittest.TestCase):
    """Rafe, 2026-11-04: "its scheduled task wasn't running the agent, so Claude
    restarted it" came back every day - the PC had only been asleep. And the
    owner's own PC: its agent notes can be kept off Health."""

    NOW = datetime(2026, 11, 4, 7, 0, tzinfo=timezone.utc)

    def lap(self, rescue, task_state="Running", hidden=False):
        ago = lambda m: (self.NOW - timedelta(minutes=m)).isoformat()
        return {"device_id": "rafe", "label": "Rafe", "status": "reporting", "last_seen": ago(1), "notes_hidden": hidden,
                "agent": {"version": "3.3.16", "health": {"started_by": "task", "rescue": rescue,
                                                          "task": {"state": task_state, "last_result": 0}}}}

    def notes(self, dev):
        import doctor
        return [x for x in doctor.data_checks({"accounts": [], "devices": [dev], "readings": [], "fits": {}}, self.NOW)
                if "restarted" in x["text"] or "repaired" in x["text"]]

    def test_a_run_started_after_sleep_is_no_fault(self):
        self.assertEqual(self.notes(self.lap({"at": (self.NOW - timedelta(hours=2)).isoformat(), "did": "run started", "task_fix": None})), [])

    def test_a_task_claude_had_to_repair_is_reported(self):
        n = self.notes(self.lap({"at": (self.NOW - timedelta(hours=2)).isoformat(), "did": "run started; task enabled",
                                 "task_fix": "task enabled"}))
        self.assertEqual(len(n), 1)
        self.assertEqual(n[0]["level"], "warn")

    def test_hidden_notes_stay_off_health(self):
        dev = self.lap({"at": (self.NOW - timedelta(hours=2)).isoformat(), "did": "run started; task enabled",
                        "task_fix": "task enabled"}, hidden=True)
        self.assertEqual(self.notes(dev), [])


class TestNoteKeys(unittest.TestCase):
    """The bell's marks follow a note by its key (2026-11-15)."""

    def test_the_same_problem_keeps_its_key_while_its_numbers_change(self):
        import doctor
        k = lambda t, h="/laptops/d1": doctor.note_key("laptops", t, h)
        self.assertEqual(k("Farley hasn't reported for 9 h. It checks in every 5 minutes."),
                         k("Farley hasn't reported for 2 days. It checks in every 5 minutes."))
        self.assertNotEqual(k("Farley hasn't reported for 9 h."), k("Farley hasn't reported for 9 h.", "/laptops/d2"))
        self.assertNotEqual(k("Farley hasn't reported for 9 h."), k("Farley's agent is old (3.3.1)."))
        self.assertEqual(len(k("x")), 16)
