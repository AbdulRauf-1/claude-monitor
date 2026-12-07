"""Agent updater safety rules (no network needed).

Run:  python -m unittest discover -s tests -v
"""

import io
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

AGENT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent")
sys.path.insert(0, AGENT)
import updater  # noqa: E402


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            z.writestr(info, data)
    return buf.getvalue()


class TestUpdater(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_version_order(self):
        self.assertTrue(updater.newer("3.0.1", "3.0.0"))
        self.assertTrue(updater.newer("3.10.0", "3.9.9"))       # numeric, not text
        self.assertFalse(updater.newer("3.0.0", "3.0.0"))
        self.assertFalse(updater.newer("2.9.9", "3.0.0"))
        self.assertFalse(updater.newer(None, "3.0.0"))

    def test_unpack_refuses_paths_outside_the_folder(self):
        evil = make_zip({"claude-usage-agent/agent/ok.py": "x=1",
                         "claude-usage-agent/../../evil.py": "boom"})
        with self.assertRaises(ValueError):
            updater._unpack(evil, self.dir)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.dir), "evil.py")))

    def test_unpack_refuses_backslash_and_drive_paths(self):
        """(3.3.18) "agent/\\Windows\\x.py" and "agent/D:x.py" would land outside the folder on Windows"""
        for bad in ("claude-usage-agent/agent/\\Windows\\x.py", "claude-usage-agent/agent/D:x.py",
                    "claude-usage-agent/agent\\..\\..\\x.py"):
            with self.assertRaises(ValueError, msg=bad):
                updater._unpack(make_zip({"claude-usage-agent/agent/ok.py": "x=1", bad: "boom"}), self.dir)

    def test_unpack_never_replaces_settings_or_history(self):
        pkg = make_zip({"claude-usage-agent/agent/version.py": 'VERSION = "9.9.9"',
                        "claude-usage-agent/config.json": '{"token": "from-package"}',
                        "claude-usage-agent/state/shipper_state.db": "x",
                        "claude-usage-agent/update.sh": "#!/bin/sh\n"})
        updater._unpack(pkg, self.dir)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "agent", "version.py")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "config.json")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "state")))
        if os.name == "posix":
            self.assertTrue(os.access(os.path.join(self.dir, "update.sh"), os.X_OK))

    def test_managed_files_exclude_settings(self):
        self.assertNotIn("config.json", updater.MANAGED)
        self.assertFalse(any(m.startswith("state") for m in updater.MANAGED))

    def test_agent_info_shape(self):
        info = updater.agent_info()
        for k in ("version", "os", "python", "update_available"):
            self.assertIn(k, info)


class TestAutoUpdateRetries(unittest.TestCase):
    """(2026-12-03) a version that failed AUTO_TRIES times is tried again a day later, not never."""

    def setUp(self):
        self.st = {"latest": {"version": "99.0.0"}}
        self.runs = 0
        self.saved = (updater._load_state, updater._save_state, updater.subprocess.run, updater.notify)
        updater._load_state = lambda: self.st
        updater._save_state = lambda st: self.st.update(st)
        updater.notify = lambda *a, **k: None

        class R:
            returncode, stdout, stderr = 1, "", "no network"

        def run(*a, **k):
            self.runs += 1
            return R()
        updater.subprocess.run = run

    def tearDown(self):
        updater._load_state, updater._save_state, updater.subprocess.run, updater.notify = self.saved

    def test_three_tries_then_a_pause_then_again(self):
        for _ in range(updater.AUTO_TRIES):
            updater.auto_update()
        self.assertEqual(self.runs, updater.AUTO_TRIES)
        self.assertIn("could not be installed", updater.auto_update())     # the same day: no 4th try
        self.assertEqual(self.runs, updater.AUTO_TRIES)
        self.st["auto"]["at"] = "2000-01-01T00:00:00Z"                    # a day later (laptop on again)
        self.assertIn("try 1 of", updater.auto_update())
        self.assertEqual(self.runs, updater.AUTO_TRIES + 1)
        self.assertEqual(self.st["auto"]["rounds"], 2)


class TestAlwaysChecksIn(unittest.TestCase):

    def test_idle_laptop_checks_in_every_5_minutes(self):
        import subprocess
        env = dict(os.environ)
        env.pop("CUM_CHECK_EVERY", None)
        r = subprocess.run([sys.executable, "-c", "import shipper; print(shipper.EVERY, shipper.RUN_LIMIT)"],
                           cwd=AGENT, env=env, capture_output=True, text=True, timeout=60)
        every, limit = map(float, r.stdout.split())
        self.assertLessEqual(every, 300)
        self.assertLess(limit, 600)                   # cut off before the task's own 10-minute limit

    def test_a_hung_run_is_cut_off(self):
        import subprocess
        import time
        t0 = time.time()
        r = subprocess.run([sys.executable, "-c", "import shipper, time; shipper.start_watchdog(1); time.sleep(30)"],
                           cwd=AGENT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 3)
        self.assertLess(time.time() - t0, 20)


class TestSchedule(unittest.TestCase):

    def test_cron_line_becomes_every_minute(self):
        import schedule
        old = '*/15 * * * * cd "/home/x/claude-usage-agent" && "python3" agent/shipper.py --once >> logs/shipper.log 2>&1 # claude-usage-agent'
        new = schedule.every_minute_line(old)
        self.assertTrue(new.startswith("* * * * * cd "))
        self.assertTrue(new.endswith("# claude-usage-agent"))
        self.assertEqual(schedule.every_minute_line(new), new)                 # already every minute
        other = "0 3 * * * backup.sh"
        self.assertEqual(schedule.every_minute_line(other), other)             # someone else's line untouched

    def test_task_runs_on_battery_and_is_never_stuck(self):
        # Windows' defaults skip every run on battery and let a hung run block the rest for 72 h
        import schedule
        ps = schedule.harden_script("Claude usage shipper")
        for part in ("DisallowStartIfOnBatteries = $false", "StopIfGoingOnBatteries = $false", "StartWhenAvailable = $true",
                     "ExecutionTimeLimit = 'PT10M'", "MultipleInstances = 'IgnoreNew'", "Interval = 'PT1M'"):
            self.assertIn(part, ps)
        self.assertIn("-TaskName 'Soren''s task'", schedule.harden_script("Soren's task"))   # quotes escaped

    def test_old_schedule_state_is_upgraded_once(self):
        import schedule
        from unittest import mock
        d = tempfile.mkdtemp()
        st = os.path.join(d, "schedule.json")
        with open(st, "w") as fh:
            fh.write('{"every_minute": true, "result": "changed"}')               # done by agent 3.2-3.3.5
        calls = []
        with mock.patch.object(schedule, "STATE", st), mock.patch.object(schedule, "_windows", lambda: calls.append(1) or "set"), \
                mock.patch.object(schedule, "_cron", lambda: calls.append(1) or "already"), mock.patch.dict(os.environ, {"CUM_NO_RESCHEDULE": ""}):
            self.assertIn("also on battery", schedule.ensure_every_minute())
            self.assertIsNone(schedule.ensure_every_minute())                     # once only
        self.assertEqual(len(calls), 1)
        shutil.rmtree(d, ignore_errors=True)

    def test_tests_never_reschedule(self):
        import schedule
        os.environ["CUM_NO_RESCHEDULE"] = "1"
        try:
            self.assertIsNone(schedule.ensure_every_minute())
        finally:
            os.environ.pop("CUM_NO_RESCHEDULE")


if __name__ == "__main__":
    unittest.main()
