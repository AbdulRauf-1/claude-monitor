"""The agent's own copy of Let's Encrypt's roots (agent/tls.py, 3.3.13).

2026-10-29: on one laptop the setup said "certificate has expired" - its
Windows store still held the old ISRG Root X2 cross-signed by X1 (expired
2025-09-15), which Python picked; browsers there were fine.

Run:  python -m unittest tests.test_tls -v
"""

import hashlib
import os
import re
import ssl
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "agent"))
import tls  # noqa: E402

PUBLISHED = {   # https://letsencrypt.org/certificates/
    "ISRG Root X1": "96bcec06264976f37460779acf28c5a7cfe8a3c0aae11a8ffcee05c0bddf08c6",
    "ISRG Root X2": "69729b8e15a86efc177a57afb7171dfc64add28c2fca8cf1507e34453ccb1470",
}


def pems():
    return re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", tls.ROOTS, re.S)


class TestCarriedRoots(unittest.TestCase):

    def test_they_are_exactly_lets_encrypts_roots(self):
        fps = sorted(hashlib.sha256(ssl.PEM_cert_to_DER_cert(p)).hexdigest() for p in pems())
        self.assertEqual(fps, sorted(PUBLISHED.values()))

    def test_they_are_valid_for_years(self):
        for p in pems():
            with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as fh:
                fh.write(p)
            try:
                c = ssl._ssl._test_decode_cert(fh.name)
            finally:
                os.remove(fh.name)
            end = datetime.strptime(c["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
            self.assertGreater((end - datetime.now(timezone.utc)).days, 365 * 5, c["subject"])

    def test_both_contexts_load(self):
        self.assertEqual(len(tls.context(own_only=True).get_ca_certs()), 2)
        self.assertGreaterEqual(len(tls.context().get_ca_certs()), 2)


class TestRetryOnlyOnACertificateError(unittest.TestCase):

    def setUp(self):
        self.calls = []
        self.saved = tls._open

    def tearDown(self):
        tls._open = self.saved

    def fake(self, fail):
        def _open(req, timeout, ctx=None):
            self.calls.append(ctx)
            if fail and ctx is not tls.context(own_only=True):
                raise fail
            return "response"
        tls._open = _open

    def test_a_certificate_the_store_rejects_is_tried_with_our_roots_alone(self):
        err = ssl.SSLCertVerificationError(1, "certificate verify failed: certificate has expired")
        self.fake(urllib.error.URLError(err))
        self.assertEqual(tls.urlopen(urllib.request.Request("https://monitor.example/x"), timeout=5), "response")
        self.assertEqual(self.calls, [tls.context(), tls.context(own_only=True)])

    def test_other_errors_are_not_retried(self):
        for exc in (urllib.error.HTTPError("https://m/x", 403, "removed", {}, None),
                    urllib.error.URLError(OSError(11001, "getaddrinfo failed"))):
            self.calls = []
            self.fake(exc)
            with self.assertRaises(urllib.error.URLError):
                tls.urlopen(urllib.request.Request("https://monitor.example/x"), timeout=5)
            self.assertEqual(len(self.calls), 1)

    def test_plain_http_is_unchanged(self):
        self.fake(None)
        tls.urlopen(urllib.request.Request("http://127.0.0.1:8787/x"), timeout=5)
        self.assertEqual(self.calls, [None])

    def test_plain_http_to_another_computer_is_refused(self):
        """(3.3.18) the token never travels unencrypted: http only to this computer"""
        self.fake(None)
        for url in ("http://monitor.example/ingest/usage", "http://10.0.0.5:8787/x", "ftp://monitor.example/x"):
            with self.assertRaises(urllib.error.URLError):
                tls.urlopen(urllib.request.Request(url), timeout=5)
        self.assertEqual(self.calls, [])
        self.assertTrue(tls.allowed("https://monitor.example/x") and tls.allowed("http://localhost:1/x"))


class TestNoRedirect(unittest.TestCase):
    """(3.3.18) a redirect is never followed: urllib would copy X-Api-Key to wherever it points"""

    def test_a_redirect_comes_back_as_an_error_and_the_token_stays_home(self):
        import http.server
        import threading
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("X-Api-Key")))
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header("Location", "/elsewhere")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request("http://127.0.0.1:%d/start" % srv.server_address[1], headers={"X-Api-Key": "t0ken"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                tls.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 302)
            self.assertEqual([p for p, _ in seen], ["/start"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
