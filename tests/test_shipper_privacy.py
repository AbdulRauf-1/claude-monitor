"""Agent 3.3.18: what leaves the laptop, and bounded reads (no network needed)."""

import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("CUM_NO_RESCHEDULE", "1")
os.environ.setdefault("CUM_NO_REVIVE", "1")
os.environ.setdefault("CUM_NO_TASKCHECK", "1")
AGENT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent")
sys.path.insert(0, AGENT)
import shipper  # noqa: E402


class TestOnlyTheFolderName(unittest.TestCase):

    def test_folder_name(self):
        self.assertEqual(shipper.folder_name("C:\\Users\\alan\\Clients\\Acme"), "Acme")
        self.assertEqual(shipper.folder_name("/home/alan/work/acme/"), "acme")
        self.assertEqual(shipper.folder_name("C--Users-alan-Clients-Acme", encoded=True), "Acme")
        self.assertIsNone(shipper.folder_name(None))

    def test_an_event_carries_no_path(self):
        rec = {"type": "assistant", "sessionId": "s1", "cwd": "C:\\Users\\alan\\Clients\\Acme", "timestamp": "2026-12-04T05:00:00Z",
               "entrypoint": "cli", "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 5}}}
        ev = shipper.extract(json.dumps(rec), "C--Users-alan-Clients-Acme")
        self.assertIsNotNone(ev)
        self.assertEqual((ev["cwd"], ev["project"]), ("Acme", "Acme"))
        self.assertNotIn("alan", json.dumps(ev))


class TestBoundedReads(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.saved = shipper.READ_MAX

    def tearDown(self):
        shipper.READ_MAX = self.saved
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_huge_line_is_stepped_over_not_stalled_on(self):
        shipper.READ_MAX = 100
        p = os.path.join(self.dir, "t.jsonl")
        with open(p, "wb") as fh:
            fh.write(b"x" * 250 + b"\n" + b'{"a": 1}\n')
        off, got = 0, []
        for _ in range(10):
            lines, off = shipper.read_new(p, off)
            got += lines
            if off >= os.path.getsize(p):
                break
        self.assertIn('{"a": 1}', got)
        self.assertEqual(off, os.path.getsize(p))


class TestTheLaptopsOwnKey(unittest.TestCase):

    def test_every_report_carries_it(self):
        sent = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return b'{"ok": true}'

        def fake(req, timeout):
            sent.update({k.lower(): v for k, v in req.header_items()})
            return Resp()
        saved = shipper.tls.urlopen
        shipper.tls.urlopen = fake
        try:
            shipper.post("https://monitor.example/ingest/usage", {"device_id": "d"}, "tok")
        finally:
            shipper.tls.urlopen = saved
        self.assertEqual(sent.get("x-device-secret"), shipper.mylink.secret())
        self.assertGreaterEqual(len(sent.get("x-device-secret") or ""), 32)


if __name__ == "__main__":
    unittest.main()
