"""Agent updates install only when signed with the monitor's release key
(agent/signing.py, 3.3.15).

Run:  python -m unittest tests.test_signing -v
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "agent"))
import signing  # noqa: E402

TEST_KEY = json.load(open(os.path.join(HERE, "data", "test-release-key.json")))
N, E, D = int(TEST_KEY["n"], 16), TEST_KEY["e"], int(TEST_KEY["d"], 16)


class TestSignatures(unittest.TestCase):

    def setUp(self):
        self.saved = os.environ.get("CUM_RELEASE_PUBKEY")
        os.environ["CUM_RELEASE_PUBKEY"] = "%x:%d" % (N, E)

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("CUM_RELEASE_PUBKEY", None)
        else:
            os.environ["CUM_RELEASE_PUBKEY"] = self.saved

    def test_a_signed_package_verifies(self):
        data = b"package bytes"
        self.assertTrue(signing.verify(data, signing.sign(data, N, D)))

    def test_anything_else_is_refused(self):
        data = b"package bytes"
        sig = signing.sign(data, N, D)
        self.assertFalse(signing.verify(data + b"!", sig))                 # changed package
        self.assertFalse(signing.verify(data, None))                       # unsigned
        self.assertFalse(signing.verify(data, "not base64 !!"))
        self.assertFalse(signing.verify(data, sig[:-8] + "AAAAAAA="))      # changed signature
        os.environ.pop("CUM_RELEASE_PUBKEY")                               # the real key didn't sign it
        self.assertFalse(signing.verify(data, sig))

    def test_without_a_configured_key_every_update_is_refused(self):
        data = b"package bytes"
        sig = signing.sign(data, N, D)
        os.environ.pop("CUM_RELEASE_PUBKEY")
        if signing.N is None:
            self.assertFalse(signing.configured())
            self.assertFalse(signing.verify(data, sig))
        else:                                                              # your own key, once configured
            self.assertGreaterEqual(signing.N.bit_length(), 2048)
            self.assertEqual(signing.E, 65537)

    @unittest.skipUnless(signing.N is not None and shutil.which("openssl") and os.path.exists(os.path.join(
                         os.path.expanduser("~"), ".claude-usage-monitor", "release-key.pem")),
                         "no release key configured on this computer")
    def test_the_release_key_on_this_pc_matches_the_agents_copy(self):
        os.environ.pop("CUM_RELEASE_PUBKEY")
        d = tempfile.mkdtemp()
        try:
            msg = os.path.join(d, "m")
            open(msg, "wb").write(b"release check")
            raw = subprocess.run(["openssl", "dgst", "-sha256", "-sign", os.path.join(os.path.expanduser("~"),
                                  ".claude-usage-monitor", "release-key.pem"), msg], capture_output=True, check=True).stdout
            import base64
            self.assertTrue(signing.verify(b"release check", base64.b64encode(raw).decode()))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestShortcutLink(unittest.TestCase):
    """The "My Claude usage" shortcut only ever points at this monitor's own page."""

    def test_only_a_private_page_path_is_accepted(self):
        import re
        import mylink
        src = open(mylink.__file__, encoding="utf-8").read()
        pat = re.search(r're\.fullmatch\(r"([^"]+)"', src).group(1)
        self.assertTrue(re.fullmatch(pat, "/me/AbCdEf0123456789_-xyz"))
        for bad in ("@evil.example/x", "/me/../../x", "//evil.example/me/abc", "/me/short", "/downloads/x"):
            self.assertIsNone(re.fullmatch(pat, bad), bad)


if __name__ == "__main__":
    unittest.main()
