"""agent/health.py: run tracking, the scheduled task's state, the rescue
from Claude's Stop hook (agent 3.3.9, soren 2026-10-26)."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "agent"))
import health  # noqa: E402


class TestHealth(unittest.TestCase):

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = [mock.patch.object(health, "STATE_DIR", self.d),
                  mock.patch.object(health, "RUN", os.path.join(self.d, "run.json")),
                  mock.patch.object(health, "REVIVE", os.path.join(self.d, "revive.json")),
                  mock.patch.object(health, "TASK_CACHE", os.path.join(self.d, "task.json")),
                  mock.patch.dict(os.environ, {"CUM_NO_RESCHEDULE": "1", "CUM_NO_TASKCHECK": "1", "CUM_NO_REVIVE": ""})]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_previous_run_outcome(self):
        self.assertIsNone(health.begin(now=100)["outcome"])          # first run ever
        health.end(now=110)
        self.assertEqual(health.begin(now=200)["outcome"], "ok")
        self.assertEqual(health.begin(now=300)["outcome"], "unfinished")   # never ended: cut off or crashed
        health.end("ValueError: boom", now=310)
        info = health.begin(now=400)
        self.assertEqual((info["outcome"], info["error"]), ("error", "ValueError: boom"))

    def test_last_alive_falls_back_to_the_run_log(self):
        log = os.path.join(self.d, "runs.log")
        open(log, "w").close()
        os.utime(log, (1000.0, 1000.0))
        self.assertEqual(health.last_alive(), 1000.0)                 # no run.json yet (first 3.3.9 run)
        health.begin(now=2000)
        self.assertEqual(health.last_alive(), 2000)

    def test_rescue_only_when_stale_and_once_per_window(self):
        started = []
        now = time.time()
        health.begin(now=now - 60)
        health.end(now=now - 50)
        self.assertIsNone(health.revive(now=now, start=lambda c, e: started.append(c)))     # ran a minute ago
        health.begin(now=now - 3600)
        health.end(now=now - 3590)
        did = health.revive(now=now, start=lambda c, e: started.append((c, e.get("CUM_STARTED_BY"))))
        self.assertEqual(did, "run started")
        self.assertEqual(len(started), 1)
        self.assertTrue(started[0][0][-2:] == [os.path.join(health.HERE, "shipper.py"), "--once"] and started[0][1] == "claude")
        self.assertIsNone(health.revive(now=now + 60, start=lambda c, e: started.append(c)))  # not again so soon
        self.assertEqual(len(started), 1)
        with mock.patch.dict(os.environ, {"CUM_NO_REVIVE": "1"}):
            self.assertIsNone(health.revive(now=now + 7200, start=lambda c, e: started.append(c)))

    def test_task_status_parsing(self):
        self.assertEqual(health.parse_task("missing\n"), {"state": "missing"})
        self.assertEqual(health.parse_task("Ready|267011||False"),
                         {"state": "Ready", "last_result": 267011, "last_run": None, "battery_blocked": False})
        self.assertEqual(health.parse_task("Disabled|-2147024894|2026-10-23T10:16:00Z|True")["state"], "Disabled")
        self.assertEqual(health.parse_task("garbage"), {"state": "unknown"})

    def test_report_never_raises(self):
        r = health.report()
        self.assertIn("previous_run", r)
        self.assertIsNone(r["task"])                                   # not read in tests


if __name__ == "__main__":
    unittest.main()
