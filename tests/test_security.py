"""The security review of 2026-11-20, as tests: what a laptop sends can only
ever be data; the browser runs only this site's scripts; sign-in leads nowhere
else; the ingest token is required.

Run:  python -m unittest tests.test_security -v
"""

import base64
import hashlib
import json
import os
import re
import sys
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))

import test_api as T  # noqa: E402  (its module setup starts the test server)
import ingest  # noqa: E402

app, db, store = T.app, T.db, T.store


def setUpModule():
    # run after test_api in one process (its teardown removed the demo data): build it again
    if not os.path.exists(T.DB):
        os.makedirs(T.TMP, exist_ok=True)
        T.make_demo_db.build(T.DB, T.REL)
        db.init()
    store.invalidate()
    T.auth.reset_lockouts()
    T.setUpModule()


def tearDownModule():
    T.tearDownModule()


class TestValidation(unittest.TestCase):
    """server/ingest.py on its own."""

    def test_text_numbers_times(self):
        self.assertEqual(ingest.text("  a\x00b\n ", 10), "a b")
        self.assertIsNone(ingest.text(5, 10))
        self.assertIsNone(ingest.text("", 10))
        self.assertEqual(len(ingest.text("x" * 500, 120)), 120)
        for bad in (float("nan"), float("inf"), -1, True, "3", None, [1]):
            self.assertIsNone(ingest.number(bad), bad)
        self.assertEqual(ingest.number(2.5), 2.5)
        self.assertEqual(ingest.when("2026-11-20T08:04:59.186Z"), "2026-11-20T08:04:59.186Z")
        self.assertIsNone(ingest.when("soon"))
        self.assertIsNone(ingest.when(1700000000))

    def test_what_the_real_agent_sends_passes_unchanged(self):
        e = {"msg_id": "msg_01ABC", "session_id": "7d8693b5-3edd", "entrypoint": "claude-desktop", "project": "D--Work-acme-app",
             "cwd": "D:\\Work\\acme-app", "ts": "2026-11-20T08:04:59.186Z", "model": "claude-opus-5-5", "input_tokens": 12,
             "cache_write": 4000, "cache_read": 60000, "output_tokens": 800, "thinking_tokens": 0, "service_tier": "standard",
             "raw_total": 64812, "weighted": 123.456, "usd": 0.123456, "account_id": "0a11ce01-0000", "acct_src": "log"}
        out = ingest.event(e)
        self.assertEqual({k: out[k] for k in e if k not in ("cwd", "project")}, {k: v for k, v in e.items() if k not in ("cwd", "project")})
        # (v4.67) only the folder's name is kept, never the path
        self.assertEqual((out["cwd"], out["project"]), ("acme-app", "acme-app"))
        self.assertIsNone(out["notice"])
        syn = ingest.event({"msg_id": "m2", "ts": "2026-11-20T08:05:00Z", "model": "<synthetic>", "notice": "You've hit your weekly limit"})
        self.assertEqual((syn["model"], syn["notice"], syn["usd"], syn["input_tokens"]), ("<synthetic>", "You've hit your weekly limit", 0.0, 0))


class Base(unittest.TestCase):

    def setUp(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"

    def tearDown(self):
        os.environ.pop("CUM_DASHBOARD_WRITES", None)
        c = db.connect()
        with c:
            for t in ("devices", "usage_events", "plan_usage", "limit_snapshots"):
                c.execute("DELETE FROM %s WHERE device_id LIKE 'sec-%%'" % t)
            c.execute("DELETE FROM accounts WHERE account_id LIKE 'sec-%'")
        c.close()
        store.invalidate()

    def post(self, path, body, key=T.TOKEN):
        return T.call(path, body, key=key, cookie=None)


class TestReports(Base):

    def test_a_new_laptops_key_is_kept_from_its_first_report(self):
        """(v4.69) it used to be learned only from the second report - claimable in between"""
        body = {"device_id": "sec-first", "label": "First", "events": []}
        call = lambda k: T.call("/ingest/usage", body, key=T.TOKEN, cookie=None, headers={"X-Device-Secret": k * 40})[0]
        self.assertEqual(call("a"), 200)
        self.assertEqual(call("b"), 403)
        self.assertEqual(call("a"), 200)

    def test_no_file_outside_the_app_folder_by_a_drive_name(self):
        """(v4.69) /app/C:x made os.path.join drop the app folder on Windows - files of the working folder, no sign-in"""
        for name in ("C:config.json", "D:config.json", "c%3Aconfig.json", "app.js:x"):
            self.assertEqual(T.call("/app/" + name, cookie=None)[0], 404, name)
        self.assertEqual(T.call("/app/app.js", cookie=None)[0], 200)

    def test_a_sign_in_with_wrong_types_is_just_wrong(self):
        """(v4.69) a list or number as the name dropped the connection (and wasn't counted)"""
        for bad in (["x"], 7, {"a": 1}, None):
            code = T.call("/api/login", {"username": bad, "password": bad}, cookie=None)[0]
            self.assertIn(code, (401, 429), bad)

    def test_each_laptop_has_its_own_key(self):
        """(v4.67) learned on first sight, then required: the shared token alone can't report as that laptop"""
        k1, k2 = {"X-Device-Secret": "k" * 40}, {"X-Device-Secret": "z" * 40}
        body = lambda: {"device_id": "sec-key", "label": "Key Laptop", "events": []}
        call = lambda h: T.call("/ingest/usage", body(), key=T.TOKEN, cookie=None, headers=h)[0]
        self.assertEqual(call({}), 200)                  # new laptop, older agent: accepted
        self.assertEqual(call(k1), 200)                  # its key is learned
        self.assertEqual(call(k1), 200)
        self.assertEqual(call(k2), 403)                  # someone else's key
        self.assertEqual(call({}), 403)                  # the token alone
        self.assertEqual(T.call("/ingest/usage", dict(body(), setup=True), key=T.TOKEN, cookie=None)[0], 403)   # nor "setup"

    def test_markup_in_a_laptops_report_is_only_ever_data(self):
        evil = "<img src=x onerror=alert(1)>"
        code, _, _ = self.post("/ingest/usage", {
            "device_id": "sec-1", "label": "Sec One", "platform": "Windows 11",
            "desktop": {"app": True, "file": True, "per_day": [evil, 3, "7", None, {"a": 1}, 2.6, -5, 9, 9],
                        "where": evil * 20, "evil_key": evil, "code_version": 7, "entries": "many"},
            "agent": {"version": "3.3.16", "os": evil * 9, "health": {"task": {"state": evil, "deep": {"a": {"b": {"c": {"d": 1}}}}}}},
            "account": {"id": "sec-acct", "email": "sec@example.com", "plan": ["not", "text"]},
            "events": []})
        self.assertEqual(code, 200)
        d = T.find_dev(T.state(), "sec-1")
        self.assertEqual(d["desktop"]["per_day"], [0, 3, 0, 0, 0, 2, 0])          # numbers only, at most a week
        for k in ("evil_key", "code_version", "entries"):
            self.assertNotIn(k, d["desktop"])                                      # unknown, or not of its type
        self.assertLessEqual(len(d["desktop"]["where"]), 120)
        self.assertLessEqual(len(d["agent"]["os"]), 80)
        self.assertNotIn('"d"', json.dumps(d["agent"]["health"]))                 # depth is bounded

    def test_events_with_impossible_values_are_refused_not_stored(self):
        ok = {"msg_id": "sec-m1", "ts": T.soon(hours=-1), "model": "claude-opus-5", "input_tokens": 10, "output_tokens": 5,
              "usd": 0.5, "weighted": 3.0}
        bad = [dict(ok, msg_id="sec-b1", usd=float("nan")), dict(ok, msg_id="sec-b2", usd=float("inf")),
               dict(ok, msg_id="sec-b3", usd=-4), dict(ok, msg_id="sec-b4", usd="1.5"), dict(ok, msg_id="sec-b5", input_tokens=-1),
               dict(ok, msg_id="sec-b6", ts="yesterday"), dict(ok, msg_id=None), dict(ok, msg_id="sec-b8", usd=10 ** 9),
               "not an event", dict(ok, msg_id="sec-b9", weighted=True)]
        data = json.dumps({"device_id": "sec-2", "events": [ok] + bad}).encode()      # json.dumps writes NaN / Infinity
        req = urllib.request.Request(T.BASE + "/ingest/usage", data=data, method="POST",
                                     headers={"Content-Type": "application/json", "X-Api-Key": T.TOKEN})
        out = json.loads(urllib.request.urlopen(req, timeout=20).read())
        self.assertEqual((out["received"], out["new"], out["refused"]), (1, 1, len(bad)))
        c = db.connect()
        self.assertEqual([r[0] for r in c.execute("SELECT msg_id FROM usage_events WHERE device_id='sec-2'")], ["sec-m1"])
        c.close()
        self.assertEqual(T.call("/api/v3/state")[0], 200)                            # the numbers still build

    def test_oversized_and_wrongly_typed_fields(self):
        code, _, _ = self.post("/ingest/usage", {"device_id": "sec-3", "label": "L" * 5000, "platform": {"x": 1},
                                                 "events": [{"msg_id": "sec-m3", "ts": T.soon(hours=-1), "project": "p" * 9000,
                                                             "cwd": ["a"], "model": "m" * 900}]})
        self.assertEqual(code, 200)
        c = db.connect()
        lab, plat = c.execute("SELECT label, platform FROM devices WHERE device_id='sec-3'").fetchone()
        proj, cwd, model = c.execute("SELECT project, cwd, model FROM usage_events WHERE msg_id='sec-m3'").fetchone()
        c.close()
        self.assertEqual((len(lab), plat, len(proj), cwd, len(model)), (120, None, 120, None, 120))
        for body in ({"device_id": {"a": 1}}, {"device_id": ""}, {"device_id": 5}, ["a", "list"]):
            for path in ("/ingest/usage", "/ingest/plan-usage", "/ingest/limits"):
                self.assertEqual(self.post(path, body)[0], 400, (path, body))
        code, _, out = self.post("/ingest/plan-usage", {"device_id": "sec-3", "samples": [
            {"t": T.soon(hours=-2), "account_id": "sec-acct", "seven_day": 12}, {"t": "x", "account_id": "sec-acct", "seven_day": 5},
            "junk", {"t": T.soon(hours=-1), "account_id": ["a"], "seven_day": 1}, {"t": T.soon(hours=-1), "account_id": "sec-acct", "seven_day": "9"}]})
        self.assertEqual((code, out["received"]), (200, 1))
        code, _, out = self.post("/ingest/limits", {"device_id": "sec-3", "captured_at": T.soon(hours=-1), "windows": [
            {"label": "Weekly - all models", "percentUsed": 40, "resetsAt": T.soon(days=2)}, {"label": "x" * 500, "percentUsed": "40"},
            {"label": "Weekly - all models", "percentUsed": -3}, "junk"]})
        self.assertEqual((code, out["windows"]), (200, 1))

    def test_the_token_is_required_and_a_missing_one_means_refused(self):
        body = {"device_id": "sec-4", "events": []}
        for key in ("wrong", None, T.TOKEN + "x", T.TOKEN[:-1]):
            self.assertEqual(self.post("/ingest/usage", body, key=key)[0], 401, key)
        old = app.TOKEN
        app.TOKEN = None                                   # a server started without its token: closed, not open
        try:
            self.assertEqual(self.post("/ingest/usage", body, key=None)[0], 401)
            self.assertEqual(T.call("/ingest/agent/manifest", cookie=None)[0], 401)
        finally:
            app.TOKEN = old
        self.assertEqual(self.post("/ingest/usage", body)[0], 200)


class TestBrowser(Base):

    def test_pages_tell_the_browser_to_run_only_this_sites_scripts(self):
        for path in ("/login?x=1", "/", "/classic", "/me/" + "x" * 24):
            T_cookie = None if path.startswith("/login") else "session"
            code, h, body = T.call(path, cookie=T_cookie)
            self.assertEqual(code, 200, path)
            csp = h.get("Content-Security-Policy") or ""
            for part in ("default-src 'self'", "frame-ancestors 'none'", "object-src 'none'", "form-action 'self'", "base-uri 'none'"):
                self.assertIn(part, csp, path)
            src = csp.split("script-src", 1)[1].split(";", 1)[0]
            for no in ("unsafe-inline", "unsafe-eval", "http", "*", "data:"):
                self.assertNotIn(no, src, path)
            inline = re.findall(rb"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", body, re.S)
            for block in inline:                               # each inline script is named by its hash, nothing more
                self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(block).digest()).decode(), src, path)
            self.assertEqual(src.count("sha256-"), len(inline), path)
            self.assertNotRegex(body.decode("utf-8", "replace"), r"<[a-zA-Z][^>]*\son[a-z]+\s*=", path)   # no inline handlers
            self.assertEqual(h.get("X-Frame-Options"), "DENY")
            self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")
        code, h, _ = T.call("/api/v3/state")
        self.assertIn("default-src 'none'", h.get("Content-Security-Policy"))
        self.assertNotIn("Python", h.get("Server") or "")                       # no version to aim at

    def test_after_sign_in_only_a_path_on_this_site(self):
        for nxt, want in (("/accounts", "/accounts"), ("/laptops/abc", "/laptops/abc"), ("//evil.example", "/"),
                          ("/%5Cevil.example", "/"), ("/%09/evil.example", "/"), ("https://evil.example/", "/"),
                          ("/%0d%0aSet-Cookie:x=1", "/"), ("javascript:alert(1)", "/")):
            code, h, _ = T.call("/login?next=" + nxt)                            # signed in already: redirected
            self.assertEqual((code, h.get("Location")), (302, want), nxt)
        self.assertEqual(app.safe_next("/\\evil.example"), "/")
        self.assertEqual(app.safe_next(None), "/")

    def test_a_large_or_odd_body_is_refused_before_sign_in(self):
        big = b'{"username": "' + b"a" * (300 * 1024) + b'", "password": "x"}'
        req = urllib.request.Request(T.BASE + "/api/login", data=big, method="POST", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=20)
        self.assertEqual(cm.exception.code, 400)
        self.assertEqual(T.call("/api/login", ["a", "list"], cookie=None)[0], 400)   # not an object

    def test_health_links_stay_one_path_segment_on_this_site(self):
        import doctor
        self.assertEqual(doctor._safe_href("/laptops/a/b?c#d e"), "/laptops/a%2Fb%3Fc%23d%20e")
        self.assertEqual(doctor._safe_href("/accounts/0b5e-89"), "/accounts/0b5e-89")
        self.assertEqual(doctor._safe_href("/setup"), "/setup")
        self.assertIsNone(doctor._safe_href("javascript:alert(1)"))
        self.assertIsNone(doctor._safe_href("//evil.example/x?y"))
        for x in (T.state().get("health") or {}).get("items") or []:
            if x.get("href"):
                self.assertRegex(x["href"], r"^/[A-Za-z0-9/_%.~-]*$")


if __name__ == "__main__":
    unittest.main()
