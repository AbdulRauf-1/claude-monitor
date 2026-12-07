"""The server's HTTP API, end to end, on a throwaway demo database.

Starts server/app.py in-process on a free local port (never a real
server). Covers the app routes, /api/v3/state, the edit endpoints and their
guard, ingest auth and the agent release endpoints.

Run:  python -m unittest tests.test_api -v
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="cum-api-")
DB = os.path.join(TMP, "demo.db")
REL = os.path.join(TMP, "rel")
os.environ["CUM_DB"] = DB
os.environ["CUM_RELEASE_DIR"] = REL
os.environ["CUM_COOKIE_SECURE"] = "0"                      # plain http in tests
os.environ["CUM_USER_PAGES"] = "on"                       # most tests exercise private pages; TestUserPagesOff turns them off
ADMIN_PW = "test-password-123"
os.environ["CUM_ADMIN_BOOTSTRAP"] = "admin:" + ADMIN_PW
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))

import make_demo_db  # noqa: E402
make_demo_db.build(DB, REL)
import app  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import store  # noqa: E402
import engine  # noqa: E402

TOKEN = "test-token-not-secret"


def setUpModule():
    global SERVER, BASE
    app.TOKEN = TOKEN
    app.RELEASE_DIR = REL
    SERVER = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    BASE = "http://127.0.0.1:%d" % SERVER.server_address[1]
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    c = db.connect()
    auth.bootstrap(c)
    c.close()
    global SESSION
    SESSION = sign_in()


def sign_in(user="admin", password=None, remember=False):
    code, h, b = call("/api/login", {"username": user, "password": password or ADMIN_PW, "remember": remember},
                      cookie=None)
    assert code == 200, (code, b)
    return h["Set-Cookie"].split(";")[0]


SESSION = None


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()
    shutil.rmtree(TMP, ignore_errors=True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


def call(path, body=None, key=None, cookie="session", headers=None):
    """(status, headers, parsed body) - never raises on HTTP errors.
    Signed in as the admin unless cookie=None."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method="POST" if data is not None else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("X-Api-Key", key)
    cookie = SESSION if cookie == "session" else cookie
    if cookie:
        req.add_header("Cookie", cookie)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        resp = OPENER.open(req, timeout=20)
        code, headers, raw = resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        code, headers, raw = e.code, e.headers, e.read()
    if (headers.get("Content-Type") or "").startswith("application/json"):
        return code, headers, json.loads(raw.decode() or "null")
    return code, headers, raw


def soon(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")


def state():
    store.invalidate()
    return call("/api/v3/state")[2]


def acct(s, aid):
    return next(a for a in s["accounts"] if a["account_id"] == aid)


def find_dev(s, did):
    return next((d for d in s["devices"] if d["device_id"] == did), None)


def dev(s, did):
    return next(d for d in s["devices"] if d["device_id"] == did)


class TestRoutes(unittest.TestCase):

    def test_every_page_serves_the_app(self):
        for p in ("/", "/my", "/account", "/accounts", "/accounts/indigo", "/laptops", "/laptops/DESKTOP", "/accuracy", "/setup"):
            code, h, body = call(p)
            self.assertEqual(code, 200, p)
            self.assertIn("text/html", h["Content-Type"])
            self.assertIn(b"/app/app.js", body)

    def test_old_urls(self):
        code, h, _ = call("/weekly")
        self.assertEqual((code, h["Location"]), (302, "/"))
        self.assertEqual(call("/classic")[0], 200)

    def test_static_files_only_from_the_app_folder(self):
        self.assertIn("javascript", call("/app/app.js")[1]["Content-Type"])
        self.assertIn("text/css", call("/app/app.css")[1]["Content-Type"])
        self.assertIn("javascript", call("/app/me.js")[1]["Content-Type"])
        for p in ("/app/../db.py", "/app/..%2Fdb.py", "/app/.hidden", "/app/", "/app/nope.js"):
            self.assertEqual(call(p)[0], 404, p)

    def test_unknown_paths(self):
        self.assertEqual(call("/nope")[0], 404)
        self.assertEqual(call("/api/nope")[0], 404)

    def test_health(self):
        code, _, b = call("/api/health")
        self.assertEqual(code, 200)
        self.assertTrue(b["ok"] and b["events"] > 0 and b["auth"])


class TestState(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.s = state()

    def test_shape(self):
        for k in ("generated_at", "fits", "measurements", "release", "tiers", "accounts", "devices", "unlinked", "writes_enabled"):
            self.assertIn(k, self.s)
        self.assertEqual(self.s["release"]["version"], "3.1.0")
        self.assertLessEqual({"indigo", "cobalt", "teampro", "sidefive", "empty"},
                             {a["account_id"] for a in self.s["accounts"]})       # other tests add their own

    def test_accounts(self):
        self.assertEqual(acct(self.s, "indigo")["tier"], "max20")
        self.assertEqual(acct(self.s, "indigo")["weekly"]["status"], "calculated")
        self.assertEqual(acct(self.s, "teampro")["tier"], "pro")
        self.assertEqual((acct(self.s, "empty")["tier"], acct(self.s, "empty")["tier_source"]), ("pro", "assumed"))   # (v4.69)
        self.assertFalse(acct(self.s, "cobalt")["named"])
        w = acct(self.s, "teampro")["weekly"]
        self.assertTrue(w["over_limit"])
        self.assertEqual(w["account_now_at_least"], 100.0)          # a reached limit is exactly 100%, never more
        for d in w["devices"]:
            self.assertLessEqual(d["share_of_account"], 1.0)
            self.assertGreater(d["beyond_percent"], 0)
        # only tracked laptops use it, so the shares add up to ~100% (a hair
        # over is allowed: laptop figures are upper bounds)
        self.assertAlmostEqual(sum(d["share_of_account"] for d in w["devices"]), 1.0, delta=0.05)

    def test_laptops(self):
        d = dev(self.s, "DESKTOP")
        self.assertEqual(d["account_now"], "cobalt")
        self.assertEqual(set(d["accounts"]), {"indigo", "cobalt"})     # both accounts this week
        self.assertTrue(d["switches"])
        self.assertEqual(d["status"], "reporting")
        self.assertTrue(d["agent"]["update_available"])
        self.assertEqual(dev(self.s, "silent")["status"], "silent")
        self.assertTrue(dev(self.s, "oldpc")["agent"]["needs_reinstall"])
        self.assertFalse(dev(self.s, "oldpc")["agent"]["update_available"])
        self.assertEqual(dev(self.s, "refterm")["limit_capture"], "captured")


class TestSignIn(unittest.TestCase):

    def tearDown(self):
        auth.reset_lockouts()

    def test_signed_out_sees_nothing_but_the_public_paths(self):
        code, h, _ = call("/accounts", cookie=None)
        self.assertEqual((code, h["Location"]), (302, "/login?next=%2Faccounts"))
        for p in ("/api/v3/state", "/api/weekly", "/api/overview"):
            self.assertEqual(call(p, cookie=None)[0], 401, p)
        for p in ("/api/v3/readings", "/api/v3/laptops/purge", "/api/v3/admin/password", "/api/manual-limit"):
            self.assertEqual(call(p, {"x": 1}, cookie=None)[0], 401, p)
        self.assertEqual(call("/classic", cookie=None)[0], 302)
        self.assertEqual(call("/api/health", cookie=None)[2], {"ok": True})        # no counts
        self.assertIn("events", call("/api/health")[2])
        code, _, page = call("/login", cookie=None)
        self.assertEqual(code, 200)
        self.assertIn(b"/app/login.js", page)
        for p in ("/app/app.css", "/app/login.js", "/me/" + "x" * 30):
            self.assertEqual(call(p, cookie=None)[0], 200, p)
        self.assertEqual(call("/ingest/usage", {"device_id": "x", "events": []}, key=TOKEN, cookie=None)[0], 200)

    def test_wrong_password_and_lockout(self):
        code, _, b = call("/api/login", {"username": "admin", "password": "nope"}, cookie=None)
        self.assertEqual((code, b["error"]), (401, "Wrong user name or password."))
        code2, _, b2 = call("/api/login", {"username": "ghost", "password": "nope"}, cookie=None)
        self.assertEqual(b2["error"], b["error"])                   # unknown user looks the same
        for _ in range(3):
            call("/api/login", {"username": "admin", "password": "nope"}, cookie=None)
        code, _, b = call("/api/login", {"username": "admin", "password": ADMIN_PW}, cookie=None)
        self.assertEqual(code, 429)                                 # locked, even with the right password
        self.assertIn("Try again in", b["error"])
        auth.reset_lockouts()
        self.assertEqual(call("/api/login", {"username": "admin", "password": ADMIN_PW}, cookie=None)[0], 200)

    def test_cookie_flags_sign_out_and_remember(self):
        code, h, _ = call("/api/login", {"username": "admin", "password": ADMIN_PW}, cookie=None)
        c = h["Set-Cookie"]
        self.assertIn("HttpOnly", c)
        self.assertIn("SameSite=Strict", c)
        self.assertNotIn("Max-Age", c)                              # ends with the browser
        mine = c.split(";")[0]
        self.assertEqual(call("/api/v3/state", cookie=mine)[2]["admin"], "admin")
        code, h, _ = call("/api/logout", {}, cookie=mine)
        self.assertIn("Max-Age=0", h["Set-Cookie"])
        self.assertEqual(call("/api/v3/state", cookie=mine)[0], 401)
        _, h, _ = call("/api/login", {"username": "admin", "password": ADMIN_PW, "remember": True}, cookie=None)
        self.assertIn("Max-Age=%d" % (30 * 86400), h["Set-Cookie"])
        os.environ["CUM_COOKIE_SECURE"] = "1"
        try:
            _, h, _ = call("/api/login", {"username": "admin", "password": ADMIN_PW}, cookie=None)
            self.assertIn("Secure", h["Set-Cookie"])
        finally:
            os.environ["CUM_COOKIE_SECURE"] = "0"

    def test_session_expires(self):
        mine = sign_in()
        tok = mine.split("=", 1)[1]
        c = db.connect()
        with c:
            c.execute("UPDATE sessions SET expires_at='2000-01-01T00:00:00Z' WHERE token_hash=?",
                      (auth._digest(tok),))
        c.close()
        self.assertEqual(call("/api/v3/state", cookie=mine)[0], 401)
        self.assertEqual(call("/api/v3/state", cookie="cum_session=forged-token")[0], 401)

    def test_change_password(self):
        other = sign_in()
        mine = sign_in()
        u = "/api/v3/admin/password"
        self.assertEqual(call(u, {"current": "wrong", "new": "another-password-1"}, cookie=mine)[0], 400)
        self.assertEqual(call(u, {"current": ADMIN_PW, "new": "short"}, cookie=mine)[0], 400)
        self.assertEqual(call(u, {"current": ADMIN_PW, "new": "another-password-1"}, cookie=mine)[0], 200)
        self.assertEqual(call("/api/v3/state", cookie=mine)[0], 200)         # this one stays signed in
        self.assertEqual(call("/api/v3/state", cookie=other)[0], 401)        # the others are ended
        self.assertEqual(call("/api/login", {"username": "admin", "password": ADMIN_PW}, cookie=None)[0], 401)
        call(u, {"current": "another-password-1", "new": ADMIN_PW}, cookie=mine)   # put it back
        global SESSION
        SESSION = sign_in()

    def test_requests_from_other_sites_refused(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"
        self.addCleanup(os.environ.pop, "CUM_DASHBOARD_WRITES", None)
        evil = {"Origin": "https://evil.example"}
        self.assertEqual(call("/api/v3/laptops/remove", {"device_id": "alan"}, headers=evil)[0], 403)
        self.assertEqual(call("/api/login", {"username": "admin", "password": ADMIN_PW}, cookie=None, headers=evil)[0], 403)
        same = {"Origin": BASE}
        self.assertEqual(call("/api/v3/laptops/update", {"device_id": "nobody", "label": "x"}, headers=same)[0], 404)

    def test_signed_in_devices_and_ending_the_others(self):
        a, b = sign_in(), sign_in()
        code, _, out = call("/api/v3/admin/sessions", cookie=a)
        self.assertEqual((code, out["username"]), (200, "admin"))
        mine = [x for x in out["sessions"] if x["current"]]
        self.assertEqual(len(mine), 1)
        self.assertNotIn("token_hash", json.dumps(out))                    # ids only, never the token
        self.assertEqual(call("/api/v3/admin/sessions", cookie=None)[0], 401)
        code, _, r = call("/api/v3/admin/sessions/end-others", {}, cookie=a)
        self.assertEqual(code, 200)
        self.assertGreaterEqual(r["ended"], 1)
        self.assertEqual(call("/api/v3/state", cookie=b)[0], 401)
        self.assertEqual(call("/api/v3/state", cookie=a)[0], 200)
        self.assertEqual(len(call("/api/v3/admin/sessions", cookie=a)[2]["sessions"]), 1)
        global SESSION
        SESSION = a

    def test_login_page_goes_back_where_you_were_and_nowhere_else(self):
        self.assertEqual(call("/login?next=%2Faccounts")[1]["Location"], "/accounts")      # already signed in
        self.assertEqual(call("/login?next=%2F%2Fevil.example")[1]["Location"], "/")
        self.assertEqual(call("/login?next=https%3A%2F%2Fevil.example")[1]["Location"], "/")


class TestBudgetAndFiveHour(unittest.TestCase):

    def setUp(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"

    def tearDown(self):
        call("/api/v3/settings/budget", {"weekly": None, "five_hour": None})
        os.environ.pop("CUM_DASHBOARD_WRITES", None)

    def test_own_budget_overrides_the_learned_one(self):
        s0 = state()
        learned = s0["fits"]["weekly"]["budget"]
        p0 = acct(s0, "teampro")["weekly"]["devices"][0]["percent"]
        self.assertEqual(s0["fits"]["weekly"]["source"], "learned")
        self.assertEqual(call("/api/v3/settings/budget", {"weekly": "abc"})[0], 400)
        self.assertEqual(call("/api/v3/settings/budget", {"weekly": -5})[0], 400)
        self.assertEqual(call("/api/v3/settings/budget", {"weekly": learned * 2, "five_hour": None})[0], 200)
        s1 = state()
        self.assertEqual(s1["fits"]["weekly"]["source"], "set")
        self.assertAlmostEqual(s1["fits"]["weekly"]["budget"], learned * 2, places=6)
        self.assertAlmostEqual(s1["fits"]["weekly"]["learned"], learned, places=6)
        a1 = acct(s1, "teampro")
        w1 = a1["weekly"]
        p1 = w1["devices"][0]["percent"]
        # the admin's number wins outright (2026-11-26: a learned budget may be raised per account by
        # its own readings, so the % is checked against the budget set, not as half the earlier %)
        self.assertFalse(w1["budget_own"])
        self.assertAlmostEqual(w1["budget"], learned * 2 * s1["fits"]["weekly"]["mult"][a1["tier"]], places=6)
        self.assertAlmostEqual(p1, 100.0 * w1["devices"][0]["units"] / w1["budget"], places=6)
        self.assertLess(p1, p0)
        call("/api/v3/settings/budget", {"weekly": None, "five_hour": None})
        self.assertEqual(state()["fits"]["weekly"]["source"], "learned")

    def test_five_hour_windows_per_laptop(self):
        s = state()
        b5 = s["fits"]["5h"]["budget"]
        self.assertTrue(b5)
        for d in s["devices"]:
            ws = d["five_hour"]
            for w in ws:
                start, end = w["start"], w["end"]
                self.assertLess(start, end)
                a = acct(s, w["account_id"])
                if w["percent"] is not None:
                    mult = {"pro": 1, "max5": 5, "max20": 20}[a["tier"]]
                    # the window's own limit is never below what Claude's reading in it
                    # proves (2026-11-13), so a laptop is at most what the plan's gives
                    self.assertLessEqual(w["percent"], min(100 * w["usd"] / (b5 * mult), 100.0) + 1e-6)
                    self.assertGreaterEqual(w["percent"] + (w.get("beyond") or 0), 0.0)
        # laptops together never above Claude's own reading of the window (+ rounding)
        for a in s["accounts"]:
            for w in a.get("five_recent") or []:
                if w["reported"] is not None and not w["no_limit"]:
                    self.assertLessEqual(sum(w["devices"].values()), max(w["reported"], w["account"] or 0) + 0.5, (a["name"], w))
        for d in s["devices"]:
            ws = d["five_hour"]
            # windows of one account never overlap
            by = {}
            for w in ws:
                by.setdefault(w["account_id"], []).append((w["start"], w["end"]))
            for spans in by.values():
                spans.sort()
                for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
                    self.assertLessEqual(e1, s2)
        self.assertTrue(any(w["usd"] > 0 for w in dev(s, "alan")["five_hour"]))

    def test_windows_never_overlap_when_a_known_reset_meets_a_guessed_one(self):
        from datetime import datetime, timedelta, timezone
        t0 = datetime(2026, 10, 15, 13, 36, tzinfo=timezone.utc)
        rows = [("lap", "acct", t0 + timedelta(minutes=m), "m", 0, 0, 0, 0, 1.0) for m in (0, 290, 310, 400)]
        known = [datetime(2026, 10, 15, 23, 22, tzinfo=timezone.utc)]           # /usage: resets 23:22 -> 18:22 start
        ws = store._five_hour_windows(rows, known, t0 - timedelta(days=1))
        for a, b in zip(ws, ws[1:]):
            self.assertLessEqual(a["end"], b["start"])
        self.assertEqual(sum(w["total"] for w in ws), 4.0)                     # each message once
        self.assertEqual(ws[1]["end"], known[0])

    def test_private_page_has_only_its_own_windows(self):
        tok = call("/api/v3/laptops/link", {"device_id": "sara", "action": "create"})[2]["token"]
        me = call("/api/me/" + tok)[2]
        mine = dev(state(), "sara")["five_hour"]
        self.assertEqual([(w["start"], w["usd"]) for w in me["five_hour"]], [(w["start"], w["usd"]) for w in mine])
        call("/api/v3/laptops/link", {"device_id": "sara", "action": "revoke"})


class TestMyLink(unittest.TestCase):
    """Agent 3.1 fetches its own private link (token + the laptop's secret)."""

    SECRET = "s" * 40

    def ask(self, device="refterm", secret=None, key=TOKEN):
        return call("/ingest/my-link", {"device_id": device, "device_secret": secret or self.SECRET}, key=key, cookie=None)

    def test_flow(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"
        try:
            self.assertEqual(self.ask(key=None)[0], 401)                       # token needed
            self.assertEqual(self.ask(secret="short")[0], 400)
            self.assertEqual(self.ask(device="nobody")[0], 404)
            code, _, b = self.ask()                                             # claims the secret
            self.assertEqual((code, b["off"]), (200, False))
            self.assertTrue(b["path"].startswith("/me/"))
            self.assertEqual(call("/api" + b["path"], cookie=None)[0], 200)     # a working link
            self.assertEqual(self.ask()[2]["path"], b["path"])                  # same link next time
            self.assertEqual(self.ask(secret="x" * 40)[0], 403)                 # someone else's secret
            call("/api/v3/laptops/link", {"device_id": "refterm", "action": "revoke"})
            code, _, b2 = self.ask()
            self.assertEqual((code, b2["off"], b2["path"]), (200, True, None))  # turned off sticks
            self.assertTrue(dev(state(), "refterm")["link_off"])
            call("/api/v3/laptops/link", {"device_id": "refterm", "action": "create"})
            b3 = self.ask()[2]
            self.assertFalse(b3["off"])
            self.assertNotEqual(b3["path"], b["path"])
            call("/api/v3/laptops/remove", {"device_id": "refterm", "removed": True})
            self.assertEqual(self.ask()[0], 403)                                # removed laptops get nothing
            call("/api/v3/laptops/remove", {"device_id": "refterm", "removed": False})
        finally:
            os.environ.pop("CUM_DASHBOARD_WRITES", None)


class TestModels(unittest.TestCase):

    def test_models_per_account_add_up(self):
        s = state()
        for a in s["accounts"]:
            ms, w = a["models"], a["weekly"]
            if not ms:
                continue
            self.assertAlmostEqual(sum(m["share"] for m in ms), 1.0, places=6)
            # the % of the limit is weighted use (weights.py); the $ stay API-equivalent
            self.assertAlmostEqual(sum(m["units"] for m in ms), w["tracked_units"], places=4, msg=a["account_id"])
            self.assertEqual([m["usd"] for m in ms], sorted((m["usd"] for m in ms), reverse=True))
            for m in ms:
                self.assertEqual(m["tokens"], m["input"] + m["output"] + m["cache_write"])
                if w["budget"]:
                    self.assertAlmostEqual(m["percent"], 100 * m["usd"] / w["budget"], places=6)
                else:
                    self.assertIsNone(m["percent"])
            last = {k: v[-1] for k, v in a["model_series"]["models"].items()}
            for m in ms:                                               # the chart ends at the table's figure
                want = m["percent"] if a["model_series"]["unit"] == "percent" else m["usd"]
                self.assertAlmostEqual(last[m["model"]], want, places=2)
        self.assertEqual({m["model"] for m in acct(s, "teampro")["models"]}, {"Opus 4.1", "Sonnet 4.5", "Haiku 4.5"})

    def test_models_per_laptop_and_private_page(self):
        s = state()
        d = dev(s, "DESKTOP")
        self.assertEqual({m["account_id"] for m in d["models"]}, set(d["accounts"]))
        for aid in d["accounts"]:
            mine = sum(m["usd"] for m in d["models"] if m["account_id"] == aid)
            self.assertAlmostEqual(mine, d["accounts"][aid]["weekly"]["units"], places=4)
        os.environ["CUM_DASHBOARD_WRITES"] = "1"
        try:
            tok = call("/api/v3/laptops/link", {"device_id": "sara", "action": "create"})[2]["token"]
            me = call("/api/me/" + tok)[2]
            team = next(a for a in me["accounts"] if a["account_id"] == "teampro")
            sara = [m for m in dev(state(), "sara")["models"] if m["account_id"] == "teampro"]
            self.assertEqual(team["models"], sara)                    # only her own laptop's models
            call("/api/v3/laptops/link", {"device_id": "sara", "action": "revoke"})
        finally:
            os.environ.pop("CUM_DASHBOARD_WRITES", None)

    def test_model_names(self):
        import store
        self.assertEqual(store.model_label("claude-opus-4-1-20250805"), "Opus 4.1")
        self.assertEqual(store.model_label("claude-3-5-sonnet-20241022"), "Sonnet 3.5")
        self.assertEqual(store.model_label("claude-haiku-4-5"), "Haiku 4.5")
        self.assertEqual(store.model_label("something-else"), "something-else")
        self.assertEqual(store.model_label(None), "unknown")
        # every family and version (2026-11-11: Fable 5.2 and Mythos showed as raw ids)
        self.assertEqual(store.model_label("claude-fable-5-2"), "Fable 5.2")
        self.assertEqual(store.model_label("claude-mythos-5-2"), "Mythos 5.2")
        self.assertEqual(store.model_label("claude-opus-5-5[1m]"), "Opus 5.5")
        self.assertEqual(store.model_label("claude-opus-6"), "Opus 6")


class TestWritesDisabled(unittest.TestCase):

    def test_every_edit_is_refused(self):
        os.environ.pop("CUM_DASHBOARD_WRITES", None)
        for p in ("/api/v3/readings", "/api/v3/readings/delete", "/api/v3/accounts/update",
                  "/api/v3/laptops/update", "/api/manual-limit", "/api/account-name"):
            self.assertEqual(call(p, {"account_id": "indigo"})[0], 403, p)
        for p in ("/api/v3/laptops/remove", "/api/v3/accounts/remove", "/api/v3/laptops/link",
                  "/api/v3/laptops/purge", "/api/v3/accounts/purge"):
            self.assertEqual(call(p, {"device_id": "alan", "account_id": "indigo"})[0], 403, p)
        self.assertFalse(state()["writes_enabled"])


class TestWrites(unittest.TestCase):

    def setUp(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"

    def tearDown(self):
        os.environ.pop("CUM_DASHBOARD_WRITES", None)

    def test_add_and_delete_a_reading(self):
        ok = {"account_id": "empty", "kind": "weekly", "percent": 12, "resets_at": soon(days=4)}
        for bad, code in ((dict(ok, kind="monthly"), 400), (dict(ok, account_id="nobody"), 404),
                          (dict(ok, percent=101), 400), (dict(ok, percent="x"), 400),
                          (dict(ok, resets_at=None), 400), (dict(ok, resets_at="2099-01-01T10:00:00Z"), 400),
                          (dict(ok, resets_at=soon(hours=-1)), 400), (dict(ok, kind="5h"), 400)):
            self.assertEqual(call("/api/v3/readings", bad)[0], code, bad)
        self.assertEqual(call("/api/v3/readings", ok)[0], 200)
        s = state()
        self.assertTrue(s["writes_enabled"])
        r = [x for x in acct(s, "empty")["readings"] if x["percent"] == 12]
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["source"], "typed")
        self.assertEqual(acct(s, "empty")["weekly"]["reported"], 12)
        self.assertEqual(call("/api/v3/readings/delete", {"id": r[0]["id"]})[0], 200)
        self.assertEqual(call("/api/v3/readings/delete", {"id": r[0]["id"]})[0], 404)
        self.assertFalse(acct(state(), "empty")["readings"])

    def test_classic_dashboard_reading(self):
        u = "/api/manual-limit"
        self.assertEqual(call(u, {"account_id": "empty", "weekly_percent": 5,
                                  "weekly_resets_at": "2099-01-01T00:00:00Z"})[0], 400)
        self.assertEqual(call(u, {"account_id": "empty", "weekly_percent": 5, "weekly_resets_at": soon(days=2)})[0], 200)
        r = acct(state(), "empty")["readings"]
        self.assertEqual([x["percent"] for x in r], [5])        # visible at once (cache cleared)
        call("/api/v3/readings/delete", {"id": r[0]["id"]})

    def test_five_hour_reading(self):
        b = {"account_id": "empty", "kind": "5h", "percent": 30, "resets_at": soon(hours=3)}
        self.assertEqual(call("/api/v3/readings", b)[0], 200)
        r = [x for x in acct(state(), "empty")["readings"] if x["kind"] == "5h"]
        self.assertEqual(len(r), 1)
        call("/api/v3/readings/delete", {"id": r[0]["id"]})

    def test_plan_override(self):
        u = "/api/v3/accounts/update"
        self.assertEqual(call(u, {"account_id": "cobalt", "tier_override": "max50"})[0], 400)
        self.assertEqual(call(u, {"account_id": "nobody", "tier_override": "pro"})[0], 404)
        self.assertEqual(call(u, {"account_id": "cobalt", "tier_override": "max20"})[0], 200)
        a = acct(state(), "cobalt")
        self.assertEqual((a["tier"], a["tier_override"]), ("max20", "max20"))
        self.assertNotEqual(a["weekly"]["status"], "not_measured")
        self.assertEqual(call(u, {"account_id": "cobalt", "tier_override": None})[0], 200)
        self.assertIsNone(acct(state(), "cobalt")["tier_override"])

    def test_rename_account_and_laptop(self):
        u = "/api/v3/accounts/update"
        self.assertEqual(call(u, {"account_id": "cobalt", "name": "  "})[0], 400)
        self.assertEqual(call(u, {"account_id": "cobalt", "name": "cobalt@example.com"})[0], 200)
        a = acct(state(), "cobalt")
        self.assertEqual(a["name"], "cobalt@example.com")
        self.assertTrue(a["named"])
        u = "/api/v3/laptops/update"
        self.assertEqual(call(u, {"device_id": "alan", "label": ""})[0], 400)
        self.assertEqual(call(u, {"device_id": "nobody", "label": "x"})[0], 404)
        self.assertEqual(call(u, {"device_id": "alan", "label": "Alan's laptop"})[0], 200)
        self.assertEqual(dev(state(), "alan")["label"], "Alan's laptop")

    def test_bad_json(self):
        req = urllib.request.Request(BASE + "/api/v3/readings", data=b"{not json", method="POST",
                                     headers={"Cookie": SESSION})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 400)


class TestAdmin(unittest.TestCase):
    """Removing / restoring laptops and accounts, renames, private links."""

    def setUp(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"

    def tearDown(self):
        os.environ.pop("CUM_DASHBOARD_WRITES", None)

    def test_rename_survives_the_agents_next_report(self):
        self.assertEqual(call("/api/v3/laptops/update", {"device_id": "sara", "label": "Sara (design)"})[0], 200)
        body = {"device_id": "sara", "label": "sara-mac", "events": [], "account": {"id": "teampro"}}
        self.assertEqual(call("/ingest/usage", body, key=TOKEN)[0], 200)
        d = dev(state(), "sara")
        self.assertEqual((d["label"], d["reported_label"]), ("Sara (design)", "sara-mac"))

    def test_remove_and_restore_a_laptop(self):
        before = acct(state(), "teampro")["weekly"]
        self.assertEqual(call("/api/v3/laptops/remove", {"device_id": "nobody"})[0], 404)
        self.assertEqual(call("/api/v3/laptops/remove", {"device_id": "alan", "removed": True})[0], 200)
        s = state()
        self.assertNotIn("alan", [d["device_id"] for d in s["devices"]])
        self.assertIn("alan", [d["device_id"] for d in s["removed_devices"]])
        w = acct(s, "teampro")["weekly"]
        ids = [d["device_id"] for d in w["devices"]]
        self.assertNotIn("alan", ids)
        self.assertIn("_removed", ids)                                    # still counted, not named
        self.assertAlmostEqual(w["tracked_units"], before["tracked_units"], places=6)
        gone = next(d for d in w["devices"] if d["device_id"] == "_removed")
        alan = next(d for d in before["devices"] if d["device_id"] == "alan")
        self.assertAlmostEqual(gone["percent"], alan["percent"], places=6)
        self.assertIn("_removed", acct(s, "teampro")["series"]["devices"])
        self.assertNotIn("alan", json.dumps(acct(s, "teampro")))
        # its agent is refused while removed
        body = {"device_id": "alan", "label": "alan-laptop", "events": []}
        self.assertEqual(call("/ingest/usage", body, key=TOKEN)[0], 403)
        self.assertEqual(call("/ingest/limits", body, key=TOKEN)[0], 403)
        self.assertEqual(call("/api/v3/laptops/link", {"device_id": "alan"})[0], 400)
        self.assertEqual(call("/api/v3/laptops/remove", {"device_id": "alan", "removed": False})[0], 200)
        self.assertIn("alan", [d["device_id"] for d in state()["devices"]])
        self.assertEqual(call("/ingest/usage", body, key=TOKEN)[0], 200)

    def test_remove_and_restore_an_account(self):
        self.assertEqual(call("/api/v3/accounts/remove", {"account_id": "sidefive", "removed": True})[0], 200)
        s = state()
        self.assertNotIn("sidefive", [a["account_id"] for a in s["accounts"]])
        self.assertEqual([a["account_id"] for a in s["removed_accounts"]], ["sidefive"])
        self.assertNotIn("sidefive", dev(s, "oldpc")["accounts"])
        self.assertEqual(call("/api/v3/accounts/remove", {"account_id": "sidefive", "removed": False})[0], 200)
        self.assertIn("sidefive", [a["account_id"] for a in state()["accounts"]])


class TestPermanentDelete(unittest.TestCase):
    """Uses its own throwaway laptop and account: deleting is for good."""

    def setUp(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"

    def tearDown(self):
        os.environ.pop("CUM_DASHBOARD_WRITES", None)

    def make(self, device, account):
        ev = [{"msg_id": "%s-%d" % (device, i), "ts": "2026-10-16T1%d:00:00.000Z" % i, "model": "claude-opus-4-1",
               "usd": 1.0, "account_id": account} for i in range(3)]
        body = {"device_id": device, "label": device + "-label", "account": {"id": account, "email": account + "@x"},
                "events": ev}
        self.assertEqual(call("/ingest/usage", body, key=TOKEN)[0], 200)
        return body

    def test_laptop(self):
        body = self.make("purge-lap", "purge-lap-acct")
        self.assertEqual(call("/api/v3/laptops/purge", {"device_id": "purge-lap"})[0], 400)    # not removed yet
        self.assertEqual(call("/api/v3/laptops/purge", {"device_id": "nobody"})[0], 404)
        call("/api/v3/laptops/remove", {"device_id": "purge-lap", "removed": True})
        code, _, b = call("/api/v3/laptops/purge", {"device_id": "purge-lap"})
        self.assertEqual((code, b["deleted_rows"]), (200, 3))
        s = state()
        self.assertNotIn("purge-lap", json.dumps(s["devices"]) + json.dumps(s["removed_devices"]))
        self.assertNotIn("blocked", s)                            # gone from the app, no undo
        for _ in range(2):                                        # refused for good
            self.assertEqual(call("/ingest/usage", dict(body, events=[]), key=TOKEN)[0], 403)
        self.assertEqual(call("/api/v3/blocked/unblock", {"kind": "device", "id": "purge-lap"})[0], 404)
        self.assertIsNone(find_dev(state(), "purge-lap"))
        # the same laptop reinstalled from scratch has a new id: a new laptop
        self.make("purge-lap-reinstalled", "purge-lap-acct")
        self.assertIsNotNone(find_dev(state(), "purge-lap-reinstalled"))
        # the setup run again on it (its check-in says "setup"): it comes back by itself,
        # with its own identity, and is asked once for its whole history (Alan, 2026-10-29)
        code, _, b = call("/ingest/usage", dict(body, events=[], setup=True), key=TOKEN)
        self.assertEqual(code, 200)
        self.assertTrue(b.get("resend_history"))
        back = find_dev(state(), "purge-lap")
        self.assertEqual((back["agent"]["restored"] or {}).get("from"), "deleted")
        code, _, b = call("/ingest/usage", body, key=TOKEN)                 # ...and its history counts again
        self.assertEqual((code, b["new"]), (200, 3))
        info = [i for i in state()["health"]["items"] if "came back by itself" in i["text"] and "purge-lap-label" in i["text"]]
        self.assertTrue(info and info[0]["level"] == "info" and "deleted permanently" in info[0]["text"], info)

    def test_an_oversized_report_is_refused(self):
        import urllib.request
        req = urllib.request.Request(BASE + "/ingest/usage", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-Api-Key": TOKEN,
                                              "Content-Length": str(64 * 1024 * 1024)})
        try:
            urllib.request.urlopen(req, timeout=10)
            code = 200
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception:
            code = 400                            # the server may close the connection early
        self.assertEqual(code, 400)

    def test_laptop_removed_comes_back_with_the_setup(self):
        body = self.make("hide-lap", "hide-lap-acct")
        call("/api/v3/laptops/remove", {"device_id": "hide-lap", "removed": True})
        self.assertEqual(call("/ingest/usage", dict(body, events=[]), key=TOKEN)[0], 403)   # its own reports: refused
        self.assertEqual(call("/ingest/usage", dict(body, events=[], setup=True), key=TOKEN)[0], 200)
        s = state()
        self.assertIsNotNone(find_dev(s, "hide-lap"))
        self.assertNotIn("hide-lap", [d["device_id"] for d in s["removed_devices"]])
        self.assertEqual(find_dev(s, "hide-lap")["agent"]["restored"]["from"], "removed")
        self.assertEqual(call("/ingest/usage", dict(body, events=[]), key=TOKEN)[0], 200)
        # a laptop that was never removed: the setup's check-in changes nothing
        self.assertEqual(call("/ingest/usage", dict(body, events=[], setup=True), key=TOKEN)[0], 200)
        self.assertEqual(find_dev(state(), "hide-lap")["agent"]["restored"]["from"], "removed")

    def test_account(self):
        body = self.make("purge-acct-lap", "purge-acct")
        call("/api/v3/accounts/remove", {"account_id": "purge-acct", "removed": True})
        code, _, b = call("/api/v3/accounts/purge", {"account_id": "purge-acct"})
        self.assertEqual((code, b["deleted_rows"]), (200, 3))
        s = state()
        self.assertNotIn("purge-acct", [a["account_id"] for a in s["accounts"] + s["removed_accounts"]])
        # another laptop's old history for it (sent before it was deleted) stays dropped
        other = {"device_id": "purge-other-lap", "label": "purge-other-lap", "account": {"id": "purge-other-acct"},
                 "events": [dict(body["events"][0], msg_id="purge-acct-old")]}
        code, _, b = call("/ingest/usage", other, key=TOKEN)
        self.assertEqual((code, b["received"], b.get("resend_history")), (200, 0, None))
        lim = {"device_id": "purge-other-lap", "account": {"id": "purge-acct"}, "captured_at": "2026-10-16T10:00:00Z",
               "windows": [{"label": "Weekly - all models", "percentUsed": 5, "resetsAt": "2026-10-20T10:00:00Z"}]}
        self.assertEqual(call("/ingest/limits", lim, key=TOKEN)[2].get("ignored"), "account deleted")
        call("/ingest/plan-usage", {"device_id": "purge-other-lap", "samples": [
            {"t": "2026-10-16T09:00:00Z", "account_id": "purge-acct", "five_hour": 10, "seven_day": 20}]}, key=TOKEN)
        s = state()
        self.assertNotIn("purge-acct", [a["account_id"] for a in s["accounts"]])
        # ...but that laptop doesn't just look idle (Upton, 2026-10-28): it notes what it sent
        # for the deleted account, and Health names the account
        use = find_dev(s, "purge-other-lap")["agent"]["deleted_use"]
        self.assertEqual([(u["account_id"], u["events"], u["samples"]) for u in use], [("purge-acct", 1, 1)])
        self.assertTrue(use[0]["name"] and not use[0].get("signed_in_at"))
        warn = [i["text"] for i in s["health"]["items"] if "deleted permanently" in i["text"] and "purge-other-lap" in i["text"]]
        self.assertTrue(warn and "has been using" in warn[0] and "1 message and 1 % reading" in warn[0], warn)

    def test_account_comes_back(self):
        """A deleted account that a laptop is signed in to again comes back by
        itself (the admin, 2026-10-28: "I don't have to do anything else")."""
        body = self.make("back-lap", "back-acct")
        call("/api/v3/accounts/remove", {"account_id": "back-acct", "removed": True})
        call("/api/v3/accounts/purge", {"account_id": "back-acct"})
        # a laptop on another account sends an old message for it: dropped and noted
        other = {"device_id": "back-other-lap", "label": "back-other-lap", "account": {"id": "back-other-acct"},
                 "events": [dict(body["events"][0], msg_id="back-old")]}
        self.assertEqual(call("/ingest/usage", other, key=TOKEN)[2]["received"], 0)
        self.assertNotIn("back-acct", [a["account_id"] for a in state()["accounts"]])
        # a laptop signed in to it now: it is back, with what's sent from now on
        code, _, b = call("/ingest/usage", dict(body, events=[dict(body["events"][0], msg_id="back-new")]), key=TOKEN)
        self.assertEqual((code, b["received"], b["new"]), (200, 1, 1))
        s = state()
        acct = next(a for a in s["accounts"] if a["account_id"] == "back-acct")
        self.assertEqual(acct["restored"]["restored_by"], "back-lap")
        self.assertTrue(acct["restored"]["deleted_at"] <= acct["restored"]["restored_at"])
        info = [i for i in s["health"]["items"] if "came back by itself" in i["text"]]
        self.assertTrue(info and info[0]["level"] == "info" and "back-lap-label" in info[0]["text"], info)
        self.assertFalse(find_dev(s, "back-other-lap")["agent"].get("deleted_use"))
        # the laptop whose messages were thrown away is asked once for its history...
        code, _, b = call("/ingest/usage", dict(other, events=[]), key=TOKEN)
        self.assertTrue(b.get("resend_history"))
        code, _, b = call("/ingest/usage", other, key=TOKEN)          # ...and now it's kept
        self.assertEqual((b["received"], b["new"]), (1, 1))
        self.assertIsNone(call("/ingest/usage", dict(body, events=[]), key=TOKEN)[2].get("resend_history"))
        # a % read after the deletion brings an account back too
        self.make("back-lap2", "back-acct2")
        call("/api/v3/accounts/remove", {"account_id": "back-acct2", "removed": True})
        call("/api/v3/accounts/purge", {"account_id": "back-acct2"})
        call("/ingest/plan-usage", {"device_id": "back-other-lap", "samples": [
            {"t": "2026-10-16T09:00:00Z", "account_id": "back-acct2", "five_hour": 10, "seven_day": 20}]}, key=TOKEN)
        self.assertNotIn("back-acct2", [a["account_id"] for a in state()["accounts"]])     # old: no
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 5))
        code, _, b = call("/ingest/plan-usage", {"device_id": "back-other-lap", "samples": [
            {"t": now, "account_id": "back-acct2", "five_hour": 10, "seven_day": 20}]}, key=TOKEN)
        self.assertEqual(code, 200)
        self.assertIn("back-acct2", [a["account_id"] for a in state()["accounts"]])


class TestPrivateLinks(unittest.TestCase):

    def setUp(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"

    def tearDown(self):
        os.environ.pop("CUM_DASHBOARD_WRITES", None)

    def link(self, device):
        code, _, b = call("/api/v3/laptops/link", {"device_id": device, "action": "create"})
        self.assertEqual(code, 200)
        return b["token"]

    def test_a_person_sees_only_their_own_laptop(self):
        tok = self.link("DESKTOP")
        self.assertEqual(dev(state(), "DESKTOP")["link"]["token"], tok)
        code, h, page = call("/me/" + tok)
        self.assertEqual(code, 200)
        self.assertIn(b"/app/me.js", page)
        self.assertEqual(h["Referrer-Policy"], "no-referrer")
        code, _, me = call("/api/me/" + tok)
        self.assertEqual(code, 200)
        self.assertEqual(me["label"], "DESKTOP-A1TESTC")
        self.assertEqual({a["account_id"] for a in me["accounts"]}, {"indigo", "cobalt"})
        text = json.dumps(me)
        for other in ("alan", "sara", "silent", "refterm", "alan-laptop", "sara-mac", "silent-pc", "ref-term", "team@example.com"):
            self.assertNotIn('"%s"' % other, text, other)
        self.assertNotIn("devices", me["accounts"][0]["weekly"])
        indigo = next(a for a in me["accounts"] if a["account_id"] == "indigo")
        mine = dev(state(), "DESKTOP")["accounts"]["indigo"]["weekly"]["percent"]
        self.assertAlmostEqual(indigo["weekly"]["percent"], mine, places=6)

    def test_new_link_replaces_old_and_revoke_turns_it_off(self):
        old = self.link("sara")
        new = self.link("sara")
        self.assertEqual(call("/api/me/" + old)[0], 404)
        self.assertEqual(call("/api/me/" + new)[0], 200)
        self.assertEqual(call("/api/v3/laptops/link", {"device_id": "sara", "action": "revoke"})[0], 200)
        self.assertEqual(call("/api/me/" + new)[0], 404)
        self.assertIsNone(dev(state(), "sara")["link"])
        for bad in ("", "x", "a" * 40):
            self.assertEqual(call("/api/me/" + bad)[0], 404)

    def test_removing_a_laptop_turns_its_link_off(self):
        tok = self.link("refterm")
        call("/api/v3/laptops/remove", {"device_id": "refterm", "removed": True})
        self.assertEqual(call("/api/me/" + tok)[0], 404)
        call("/api/v3/laptops/remove", {"device_id": "refterm", "removed": False})
        self.assertEqual(call("/api/me/" + tok)[0], 404)                  # restoring doesn't revive it

    def test_a_person_adds_readings_only_for_their_accounts(self):
        tok = self.link("alan")
        ok = {"account_id": "teampro", "kind": "weekly", "percent": 100, "resets_at": soon(days=2)}
        self.assertEqual(call("/api/me/%s/readings" % tok, dict(ok, account_id="indigo"))[0], 403)
        self.assertEqual(call("/api/me/%s/readings" % ("b" * 32), ok)[0], 404)
        self.assertEqual(call("/api/me/%s/nope" % tok, ok)[0], 404)
        self.assertEqual(call("/api/me/%s/readings" % tok, dict(ok, percent=150))[0], 400)
        self.assertEqual(call("/api/me/%s/readings" % tok, ok)[0], 200)
        r = acct(state(), "teampro")["readings"][0]
        self.assertEqual((r["percent"], r["source"]), (100, "typed"))
        call("/api/v3/readings/delete", {"id": r["id"]})
        os.environ.pop("CUM_DASHBOARD_WRITES")
        self.assertEqual(call("/api/me/%s/readings" % tok, ok)[0], 403)


class TestIngest(unittest.TestCase):

    def test_token_required(self):
        body = {"device_id": "api-test", "events": []}
        self.assertEqual(call("/ingest/usage", body)[0], 401)
        self.assertEqual(call("/ingest/usage", body, key="wrong")[0], 401)
        self.assertEqual(call("/ingest/limits", body)[0], 401)
        self.assertEqual(call("/ingest/agent/manifest")[0], 401)
        self.assertEqual(call("/ingest/agent/package")[0], 401)

    def test_heartbeat_reports_agent_and_account(self):
        body = {"device_id": "api-test", "label": "api-test", "platform": "Windows 11", "events": [],
                "account": {"id": "indigo"},
                "agent": {"version": "3.1.0", "os": "Windows 11", "python": "3.12.10"}}
        code, _, b = call("/ingest/usage", body, key=TOKEN)
        self.assertEqual((code, b["ok"]), (200, True))
        d = dev(call("/api/v3/state")[2], "api-test")              # no manual invalidate
        self.assertEqual(d["account_now"], "indigo")
        self.assertEqual(d["agent"]["version"], "3.1.0")
        self.assertFalse(d["agent"]["update_available"])
        self.assertEqual(call("/ingest/usage", {"events": []}, key=TOKEN)[0], 400)

    def test_release_endpoints(self):
        code, _, m = call("/ingest/agent/manifest", key=TOKEN)
        self.assertEqual((code, m["version"]), (200, "3.1.0"))
        self.assertEqual(call("/ingest/agent/package", key=TOKEN)[0], 404)   # demo has no zip
        with open(os.path.join(REL, "claude-usage-agent.zip"), "wb") as fh:
            fh.write(b"PK zip bytes")
        code, h, body = call("/ingest/agent/package", key=TOKEN)
        self.assertEqual((code, h["Content-Type"], body), (200, "application/zip", b"PK zip bytes"))


class TestDesktopOnlyAccount(unittest.TestCase):
    """0c0c0c03 (wade-pc-office), 2026-10-21: an account used from one laptop
    in the desktop app only, whose app writes a sample every ~12 hours. Its
    weekly reset was never seen within 6 h (all its weekly readings were
    dropped), its plan wasn't detected (no %), and its 5-hour limit was taken
    as 5x the Pro unit although it measured ~2x."""

    def test_plan_weekly_and_five_hour_from_sparse_desktop_samples(self):
        s0 = state()
        B, B5 = s0["fits"]["weekly"]["budget"], s0["fits"]["5h"]["budget"]
        now = datetime.now(timezone.utc).replace(microsecond=0)
        t0 = now - timedelta(days=4)
        iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
        samples = [{"t": iso(t0 - timedelta(hours=8)), "account_id": "solo-acct", "seven_day": 40.0, "five_hour": 0.0},
                   {"t": iso(t0), "account_id": "solo-acct", "seven_day": 1.0, "five_hour": 0.0}]   # reset somewhere in those 8 h
        events, n, used5 = [], 0, []
        for k, jit in enumerate((1.0, 1.1, 0.95, 1.05, 1.0, 0.9)):        # six 12-hour steps of +10 points on Max 5x
            a, b = t0 + timedelta(hours=12 * k), t0 + timedelta(hours=12 * (k + 1))
            units = 0.10 * engine.mult("weekly", "max5") * B * jit
            for i in range(12):
                n += 1
                events.append({"msg_id": "solo-%d" % n, "ts": iso(a + (b - a) * (i + 0.5) / 12), "usd": units / 12,
                               "account_id": "solo-acct", "acct_src": "session", "entrypoint": "claude-desktop"})
            used5.append(units / 12 * 5)                                   # what it used in the 5 hours before b
            samples.append({"t": iso(b), "account_id": "solo-acct", "seven_day": 1.0 + 10 * (k + 1), "five_hour": 100.0})
        body = {"device_id": "solo-pc", "label": "solo-pc", "platform": "Windows 11", "account": {"id": "solo-acct"},
                "events": events}
        self.assertEqual(call("/ingest/usage", body, key=TOKEN, cookie=None)[0], 200)
        self.assertEqual(call("/ingest/plan-usage", {"device_id": "solo-pc", "label": "solo-pc", "samples": samples},
                              key=TOKEN, cookie=None)[0], 200)
        a = acct(state(), "solo-acct")
        self.assertEqual((a["tier"], a["tier_source"]), ("max5", "detected"))          # plan detected
        self.assertEqual(a["weekly"]["reported"], 61.0)                                  # weekly readings kept
        own = a["five_own"]
        self.assertEqual(own["limit_hits"], 6)
        self.assertAlmostEqual(own["budget"], min(used5), delta=0.02 * min(used5))       # 5-hour from its own limit hits
        self.assertLess(own["budget"], 5 * B5)                                           # not the 5x multiple


class TestPlanUsageIngest(unittest.TestCase):
    """Agent 3.3 sends the desktop app's plan-usage samples: automatic readings."""

    def test_samples_become_the_accounts_readings(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        s0 = state()
        a = acct(s0, "sidefive")
        resets = a["weekly"]["resets_at"]                                   # known from typed readings
        samples = [{"t": (now - timedelta(minutes=30 - 15 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "account_id": "sidefive",
                    "five_hour": 20.0 + i, "seven_day": 70.0 + i} for i in range(3)]
        body = {"device_id": "sara", "label": "sara-mac", "samples": samples}
        code, _, out = call("/ingest/plan-usage", body, key=TOKEN, cookie=None)
        self.assertEqual((code, out["new"]), (200, 3))
        self.assertEqual(call("/ingest/plan-usage", body, key=TOKEN, cookie=None)[2]["new"], 0)   # repeats ignored
        s = state()
        w = acct(s, "sidefive")["weekly"]
        self.assertEqual((w["reported"], w["reported_source"], w["resets_at"]), (72.0, "desktop", resets))
        f = acct(s, "sidefive")["five_now"]
        self.assertEqual(f["reported"], 22.0)
        latest = [r for r in acct(s, "sidefive")["readings"] if r["source"] == "desktop"]
        self.assertEqual(sorted(r["kind"] for r in latest), ["5h", "weekly"])     # only the newest of each kind listed
        self.assertTrue(all(r["id"] is None for r in latest))
        self.assertEqual(call("/ingest/plan-usage", body, key="wrong", cookie=None)[0], 401)

    def test_unknown_account_created_future_time_clamped_deleted_with_its_laptop(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = {"device_id": "pu-laptop", "label": "pu", "samples": [
            {"t": future, "account_id": "pu-new-acct", "five_hour": 5, "seven_day": 9}]}
        self.assertEqual(call("/ingest/plan-usage", body, key=TOKEN, cookie=None)[0], 200)
        c = db.connect()
        try:
            row = c.execute("SELECT t FROM plan_usage WHERE device_id='pu-laptop'").fetchone()
            self.assertLess(row["t"], future)
            self.assertTrue(c.execute("SELECT 1 FROM accounts WHERE account_id='pu-new-acct'").fetchone())
            db.purge_device(c, "pu-laptop")
            self.assertIsNone(c.execute("SELECT 1 FROM plan_usage WHERE device_id='pu-laptop'").fetchone())
            with c:
                c.execute("DELETE FROM blocked WHERE id='pu-laptop'")
                c.execute("DELETE FROM accounts WHERE account_id='pu-new-acct'")
        finally:
            c.close()


class TestOpenTabsReload(unittest.TestCase):
    def test_state_carries_a_fingerprint_of_the_pages_code(self):
        b = state()["app_build"]
        self.assertTrue(isinstance(b, str) and len(b) == 12)
        self.assertEqual(b, store.app_build())                 # stable while the code doesn't change


class TestUserPagesOff(unittest.TestCase):
    """Since 2026-10-19 only the admin sees usage: no private pages, and agents
    are told to remove their "My Claude usage" shortcut."""

    def setUp(self):
        self.writes = os.environ.get("CUM_DASHBOARD_WRITES")
        os.environ["CUM_DASHBOARD_WRITES"] = "1"
        os.environ["CUM_USER_PAGES"] = "off"
        store.invalidate()

    def tearDown(self):
        os.environ["CUM_USER_PAGES"] = "on"
        if self.writes is None:
            os.environ.pop("CUM_DASHBOARD_WRITES", None)
        else:
            os.environ["CUM_DASHBOARD_WRITES"] = self.writes
        store.invalidate()

    def test_private_pages_answer_nothing(self):
        did = state()["devices"][0]["device_id"]
        resp = call("/api/v3/laptops/link", {"device_id": did, "action": "create"})
        self.assertEqual(resp[0], 200, resp[2])
        tok = resp[2]["token"]
        code, _, out = call("/api/me/" + tok, cookie=None)
        self.assertEqual((code, out["error"]), (404, "usage is visible to the admin only"))
        code, _, _ = call("/api/me/%s/readings" % tok, {"account_id": "teampro", "kind": "weekly", "percent": 5,
                                                        "resets_at": "2099-01-01T00:00:00Z"}, cookie=None)
        self.assertEqual(code, 404)
        self.assertFalse(state()["user_pages"])

    def test_agents_get_no_link(self):
        code, _, out = call("/ingest/my-link", {"device_id": "alan", "device_secret": "s" * 40}, key=TOKEN, cookie=None)
        self.assertEqual((code, out["off"], out["path"]), (200, True, None))

    def test_admin_still_sees_everything(self):
        self.assertTrue(state()["devices"])


if __name__ == "__main__":
    unittest.main()


class TestOneAdmin(unittest.TestCase):
    """This edition has one admin: no organizations, people, groups or View as -
    the admin sees and changes everything; their notifications are their own."""

    def setUp(self):
        os.environ["CUM_DASHBOARD_WRITES"] = "1"

    def tearDown(self):
        os.environ.pop("CUM_DASHBOARD_WRITES", None)
        store.invalidate()

    def test_no_organizations_people_groups_or_view_as(self):
        for path, body in (("/api/v3/orgs/create", {"name": "X"}), ("/api/v3/people/save", {"username": "a@b.test", "role": "user"}),
                           ("/api/v3/groups/save", {"name": "G"}), ("/api/v3/accounts/move", {"account_id": "indigo", "org_id": None})):
            self.assertEqual(call(path, body)[0], 404, path)
        self.assertEqual(call("/org")[0], 404)
        self.assertEqual(call("/api/v3/setup/download")[0], 404)
        st = state()
        for k in ("orgs", "org_view", "viewing_as", "owners", "page_names"):
            self.assertNotIn(k, st)
        self.assertEqual((st["me"]["role"], st["me"]["fable"]), ("owner", True))
        viewed = call("/api/v3/state?as=someone%40example.com&org=x")[2]          # old query values change nothing
        self.assertEqual(sorted(a["account_id"] for a in viewed["accounts"]), sorted(a["account_id"] for a in st["accounts"]))
        self.assertEqual(sorted(d["device_id"] for d in viewed["devices"]), sorted(d["device_id"] for d in st["devices"]))

    def test_the_admin_sees_everything_and_the_old_views(self):
        st = state()
        self.assertTrue({a["account_id"] for a in st["accounts"]} >= {"indigo", "teampro"})
        for p in ("/api/overview", "/api/weekly", "/api/calibration", "/classic", "/api/v3/history?tz=0"):
            self.assertEqual(call(p)[0], 200, p)
        self.assertEqual(call("/api/v3/history?tz=0&as=someone%40example.com")[0], 200)

    def test_the_admin_hides_and_shows_the_fable_limit(self):
        self.assertEqual(call("/api/v3/admin/prefs", {"hide_fable": True})[0], 200)
        st = state()
        self.assertIs(st["me"]["fable"], False)
        self.assertTrue(all(a.get("fable") is None and a.get("fable_weeks") is None for a in st["accounts"]))
        self.assertEqual(call("/api/v3/admin/prefs", {"hide_fable": False})[0], 200)
        self.assertIs(state()["me"]["fable"], True)

    def test_the_admin_marks_notifications(self):
        st = state()
        keys = [x["key"] for x in (st.get("health") or {}).get("items") or []]
        self.assertTrue(keys and all(keys), "every note has a key")
        self.assertEqual(call("/api/v3/notices", {"action": "read", "keys": keys[:1]})[0], 200)
        self.assertEqual(call("/api/v3/notices", {"action": "hide", "keys": keys[1:2] + ["gone-note-key"]})[0], 200)
        st = state()
        self.assertEqual(st["notices"].get(keys[0]), "read")
        if len(keys) > 1:
            self.assertEqual(st["notices"].get(keys[1]), "hidden")
        self.assertNotIn("gone-note-key", st["notices"])          # a note that went away loses its mark
        c = db.connect()
        self.assertFalse(c.execute("SELECT 1 FROM notice_marks WHERE key='gone-note-key'").fetchone())
        c.close()
        self.assertEqual(call("/api/v3/notices", {"action": "nope", "keys": keys[:1]})[0], 400)
        call("/api/v3/notices", {"action": "unread", "keys": keys[:1]})
        call("/api/v3/notices", {"action": "show", "keys": keys[1:2]})
        self.assertEqual(state()["notices"], {})

    def test_a_switched_off_sign_in_cant_sign_in(self):
        c = db.connect()
        auth.set_password(c, "spare", "spare-password-123")
        with c:
            c.execute("UPDATE admins SET active=0 WHERE username='spare'")
        c.close()
        try:
            code, _, out = call("/api/login", {"username": "spare", "password": "spare-password-123"}, cookie=None)
            self.assertEqual((code, out["error"]), (403, "This sign-in is switched off."))
        finally:
            c = db.connect()
            with c:
                c.execute("DELETE FROM admins WHERE username='spare'")
            c.close()
