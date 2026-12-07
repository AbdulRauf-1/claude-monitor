"""End-to-end QA: real agents on several fake laptops against a throwaway
server - install, ship, switch accounts, terminal readings, typed readings,
private links, rename, remove/restore, permanent delete, admin sign-in, outages.

    python tests/qa_e2e.py [--keep]

Never touches this PC's live agent, ~/.claude or the live server: every
laptop is a copy of dist/claude-usage-agent in its own fake home, and the
server runs on a free local port with a scratch database.
Exit code 0 when every scenario passes.
"""

import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "dist", "claude-usage-agent")
TOKEN = "e2e-token-not-secret"
ADMIN_PW = "e2e-admin-password"
RESULTS = []
ACCT = {"indigo": ("0a11ce01-0000-4000-8000-000000000001", "indigo@example.com", "default_claude_max_20x"),
        "cobalt": ("0b0b0b02-0000-4000-8000-000000000002", "cobalt@example.com", "default_claude_max_20x"),
        "team": ("7a7a7a7a-0000-4000-8000-000000000003", "team@example.com", "default_claude_pro"),
        "noplan": ("9d9d9d9d-0000-4000-8000-000000000004", "farley@example.com", None),
        # Claude reports Pro as default_claude_ai (2026-10-30)
        "proai": ("5e5e5e5e-0000-4000-8000-000000000005", "zinc@example.com", "default_claude_ai"),
        # Claude's plans since 2026-11: Pro, Max (5x), Ultra (the former Max 20x)
        "ultra": ("6f6f6f6f-0000-4000-8000-000000000006", "ultra@example.com", "default_claude_ultra"),
        # an account of another team (2026-11-02), on its own email domain
        "acme": ("7e7e7e7e-0000-4000-8000-000000000007", "dev@acme.test", "default_claude_ai"),
        # a limit hit (2026-11-04): an account no other scenario gives readings to
        "limit": ("8e8e8e8e-0000-4000-8000-000000000008", "limit@example.com", "default_claude_ai")}


def step(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, (" - " + str(detail)[:1500]) if detail and not ok else ""))
    return ok


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (dt.microsecond // 1000)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Server:
    def __init__(self, scratch, user_pages=True):
        self.db = os.path.join(scratch, "e2e.db")
        self.port = free_port()
        self.base = "http://127.0.0.1:%d" % self.port
        self.env = dict(os.environ, CUM_DB=self.db, CUM_TOKEN=TOKEN, CUM_HOST="127.0.0.1", CUM_PORT=str(self.port),
                        CUM_DASHBOARD_WRITES="1", CUM_RELEASE_DIR=os.path.join(scratch, "rel"), PYTHONDONTWRITEBYTECODE="1",
                        CUM_ADMIN_BOOTSTRAP="admin:" + ADMIN_PW, CUM_COOKIE_SECURE="0",
                        CUM_USER_PAGES="on" if user_pages else "off")
        self.proc = None
        self.cookie = None

    def start(self):
        self.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server", "app.py")], env=self.env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                urllib.request.urlopen(self.base + "/api/health", timeout=2)
                break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")
        self.sign_in()

    def sign_in(self, password=ADMIN_PW, username="admin"):
        req = urllib.request.Request(self.base + "/api/login", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"username": username, "password": password}).encode())
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                self.cookie = r.headers["Set-Cookie"].split(";")[0]
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=20)
            self.proc = None

    def call(self, path, body=None, key=None, signed_in=True):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET")
        if signed_in and self.cookie:
            req.add_header("Cookie", self.cookie)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if key:
            req.add_header("X-Api-Key", key)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw or b"null")
            except ValueError:
                return e.code, None

    def state(self):
        return self.call("/api/v3/state")[1]

    def sql(self, q, *a):
        c = sqlite3.connect(self.db)
        try:
            return c.execute(q, a).fetchall()
        finally:
            c.close()


class Laptop:
    """One fake laptop: a home folder with Claude Code data and the agent."""

    def __init__(self, scratch, name, server):
        self.name = name
        self.home = os.path.join(scratch, "home-" + name)
        self.agent = os.path.join(self.home, "claude-usage-agent")
        shutil.copytree(PKG, self.agent, ignore=shutil.ignore_patterns("state", "__pycache__", "logs", "config.json"))
        with open(os.path.join(self.agent, "config.json"), "w") as fh:
            json.dump({"server": server.base, "token": TOKEN, "label": name}, fh)
        os.makedirs(os.path.join(self.home, ".claude", "projects"), exist_ok=True)
        os.makedirs(os.path.join(self.home, "Desktop"), exist_ok=True)
        self.env = dict(os.environ, USERPROFILE=self.home, HOME=self.home, CUM_NO_NOTIFY="1",
                        CUM_CHECK_EVERY="0", CUM_NO_RESCHEDULE="1",   # never touch this PC's scheduled task
                        CUM_NO_REVIVE="1", CUM_NO_TASKCHECK="1",      # no rescues / task reads unless a test asks
                        APPDATA=os.path.join(self.home, "AppData", "Roaming"),
                        LOCALAPPDATA=os.path.join(self.home, "AppData", "Local"), PYTHONDONTWRITEBYTECODE="1")
        for k in ("CUM_UPDATER_ROOT", "CUM_UPDATER_COPY", "CLAUDE_CONFIG_DIR"):
            self.env.pop(k, None)
        self.n = 0

    def sign_in(self, who):
        uuid, email, plan = ACCT[who]
        with open(os.path.join(self.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": uuid, "emailAddress": email, "userRateLimitTier": plan}}, fh)
        # Claude Code runs the Stop hook after every reply: it logs the switch
        self.run("statusline.py", "--hook", stdin="{}")

    def messages(self, count, model="claude-opus-4-1-20250805", at=None, project="proj", session="s1",
                 cw=4000, cr=60000, out=800, entrypoint=None, spacing=1.0):
        path = os.path.join(self.home, ".claude", "projects", project, session + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        at = at or datetime.now(timezone.utc)
        with open(path, "a") as fh:
            for i in range(count):
                self.n += 1
                fh.write(json.dumps({"type": "assistant", "sessionId": session, "cwd": "C:/code/" + project,
                                     **({"entrypoint": entrypoint} if entrypoint else {}),
                                     "timestamp": iso(at + timedelta(seconds=i * spacing)),
                                     "message": {"id": "msg_%s_%d" % (self.name, self.n), "model": model,
                                                 "usage": {"input_tokens": 10, "cache_creation_input_tokens": cw,
                                                           "cache_read_input_tokens": cr, "output_tokens": out}}}) + "\n")

    def limit_notice(self, text, at=None, session="s1", project="proj"):
        """What Claude Code writes instead of a reply when the account hits a limit."""
        path = os.path.join(self.home, ".claude", "projects", project, session + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.n += 1
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant", "sessionId": session, "timestamp": iso(at or datetime.now(timezone.utc)),
                                 "requestId": "req_%s_%d" % (self.name, self.n), "error": "rate_limit", "isApiErrorMessage": True,
                                 "message": {"id": "msg_%s_%d" % (self.name, self.n), "model": "<synthetic>", "role": "assistant",
                                             "usage": {"input_tokens": 0, "output_tokens": 0},
                                             "content": [{"type": "text", "text": text}]}}) + "\n")

    def terminal_reading(self, weekly, five_hour=None, resets_in_h=60):
        """What terminal Claude Code pipes to its status line after a reply."""
        now = time.time()
        rl = {"seven_day": {"used_percentage": weekly, "resets_at": int(now + resets_in_h * 3600)}}
        if five_hour is not None:
            rl["five_hour"] = {"used_percentage": five_hour, "resets_at": int(now + 3 * 3600)}
        return self.run("statusline.py", stdin=json.dumps({"rate_limits": rl, "model": {"display_name": "Opus"}}))

    def run(self, script, *args, stdin=None, env=None):
        return subprocess.run([sys.executable, os.path.join(self.agent, "agent", script)] + list(args),
                              cwd=self.agent, env=dict(self.env, **(env or {})), input=stdin, capture_output=True,
                              text=True, timeout=300)

    def ship(self, *args):
        return self.run("shipper.py", "--once", *args)

    def device_id(self, srv):
        rows = srv.sql("SELECT device_id FROM devices WHERE label=?", self.name)
        return rows[0][0] if rows else None


def dev(state, label):
    return next((d for d in state["devices"] if d["label"] == label), None)


def where_(x, needle, path=""):
    """Every path in a JSON value where `needle` appears (as a key or in a string)."""
    out = []
    if isinstance(x, dict):
        for k, v in x.items():
            if needle in str(k):
                out.append(path + "/" + str(k))
            out += where_(v, needle, path + "/" + str(k))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            out += where_(v, needle, "%s[%d]" % (path, i))
    elif isinstance(x, str) and needle in x:
        out.append(path)
    return out


def acct(state, who):
    return next((a for a in state["accounts"] if a["account_id"] == ACCT[who][0]), None)


def main():
    keep = "--keep" in sys.argv
    scratch = tempfile.mkdtemp(prefix="cum-e2e-")
    real_settings = os.path.expanduser("~/.claude/settings.json")
    before = os.path.getmtime(real_settings) if os.path.exists(real_settings) else None
    srv = Server(scratch)
    srv.start()
    try:
        a, b, c = Laptop(scratch, "laptop-a", srv), Laptop(scratch, "laptop-b", srv), Laptop(scratch, "laptop-c", srv)
        indigo, cobalt, team = (ACCT[x][0] for x in ("indigo", "cobalt", "team"))
        base_t = datetime.now(timezone.utc) - timedelta(hours=3)

        # S1 install: a new laptop appears with its account, plan, agent version
        a.sign_in("indigo")
        a.messages(20, at=base_t)
        r = a.ship()
        s = srv.state()
        d = dev(s, "laptop-a")
        step("S1 new laptop reports and appears", r.returncode == 0 and d and d["status"] == "reporting", r.stderr)
        step("S1 agent version reported", d and d["agent"]["version"] and not d["agent"]["needs_reinstall"], d and d["agent"])
        x = acct(s, "indigo")
        step("S1 account created automatically with plan from Claude Code", x and x["name"] == "indigo@example.com"
             and x["tier"] == "max20" and x["tier_source"] == "reported", x and (x["name"], x["tier"], x["tier_source"]))
        step("S1 messages credited to the signed-in account", srv.sql("SELECT COUNT(*) FROM usage_events WHERE account_id=?", indigo)[0][0] == 20)

        # S2 models and tokens
        a.messages(10, model="claude-sonnet-4-5-20250929", at=base_t + timedelta(minutes=20))
        a.ship()
        ms = {m["model"]: m for m in acct(srv.state(), "indigo")["models"]}
        step("S2 model breakdown: Opus 4.1 x20, Sonnet 4.5 x10", ms.get("Opus 4.1", {}).get("messages") == 20
             and ms.get("Sonnet 4.5", {}).get("messages") == 10, list(ms))
        step("S2 tokens = input + output + cache writes", ms["Opus 4.1"]["tokens"] == 20 * (10 + 800 + 4000)
             and ms["Opus 4.1"]["cache_read"] == 20 * 60000, ms.get("Opus 4.1"))
        step("S2 Opus costs more than Sonnet per message", ms["Opus 4.1"]["usd"] / 20 > ms["Sonnet 4.5"]["usd"] / 10)

        # S3 re-sending everything never double counts
        a.ship("--reset")
        step("S3 --reset re-send is idempotent", srv.sql("SELECT COUNT(*) FROM usage_events")[0][0] == 30)

        # S4 a second laptop on the same account (shared account)
        b.sign_in("indigo")
        b.messages(15, at=base_t + timedelta(minutes=30))
        b.ship()
        x = acct(srv.state(), "indigo")
        ids = {d["device_id"] for d in x["weekly"]["devices"]}
        step("S4 both laptops listed under the shared account", {a.device_id(srv), b.device_id(srv)} <= ids, ids)

        # S5 terminal Claude Code readings arrive automatically
        r1 = a.terminal_reading(10.0, 3.0)
        a.ship()
        # sent while the agent runs (its account log covers them), all between
        # the two readings whatever the PC's speed (40 within 0.8 s, then a pause)
        time.sleep(1.1)
        a.messages(40, at=datetime.now(timezone.utc), spacing=0.02)
        a.ship()
        time.sleep(1.1)
        r2 = a.terminal_reading(18.0, 9.0)
        a.ship()
        x = acct(srv.state(), "indigo")
        src = [r for r in x["readings"] if r["kind"] == "weekly"]
        step("S5 status line readings shipped automatically", r1.returncode == 0 and r2.returncode == 0 and x["weekly"]["reported"] == 18.0
             and src and src[0]["source"] == "terminal", (x["weekly"]["reported"], src[:1]))
        step("S5 5-hour reading too", x["five_hour"]["reported"] == 9.0, x["five_hour"]["reported"])
        step("S5 plan budget learned from the readings", srv.state()["fits"]["weekly"]["budget"], srv.state()["fits"]["weekly"])
        w = x["weekly"]
        step("S5 laptops' % computed and account total consistent",
             all(d["percent"] is not None for d in w["devices"]) and w["account_now_at_least"] >= w["reported"] - 0.01,
             [(d["device_id"], d["percent"]) for d in w["devices"]])

        # S6 / S7 account switch on one laptop; the new account appears by itself
        time.sleep(2)
        a.sign_in("cobalt")
        # 12 messages one second apart, all after the logged switch and none
        # in the future: switch, wait 14 s, stamp them from 12.5 s ago
        time.sleep(14)
        a.messages(12, model="claude-opus-4-1-20250805", at=datetime.now(timezone.utc) - timedelta(seconds=12.5))
        a.ship()
        s = srv.state()
        d = dev(s, "laptop-a")
        step("S6 laptop now signed in to the new account", d["account_now"] == cobalt, d["account_now"])
        step("S6 laptop shows both accounts this week", {indigo, cobalt} <= set(d["accounts"]), list(d["accounts"]))
        step("S6 switch recorded on the timeline", any(sw["account_id"] == cobalt for sw in d["switches"]), d["switches"])
        step("S6 only messages after the switch go to the new account",
             srv.sql("SELECT COUNT(*) FROM usage_events WHERE account_id=?", cobalt)[0][0] == 12)
        x = acct(s, "cobalt")
        step("S7 new account created automatically", x and x["name"] == "cobalt@example.com", x and x["name"])
        im = next((d for d in acct(s, "indigo")["weekly"]["devices"] if d["device_id"] == a.device_id(srv)), None)
        step("S7 the laptop is on cobalt now; on indigo it keeps when it last used it (shown as 'on cobalt now')",
             d["account_now"] == cobalt and im and im.get("last_at") and im["last_at"] < datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.999Z"),
             im)

        # S8 typed readings (admin) and the overview grid
        resets = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        code, _ = srv.call("/api/v3/readings", {"account_id": cobalt, "kind": "weekly", "percent": 7, "resets_at": resets})
        x = acct(srv.state(), "cobalt")
        step("S8 typed reading accepted and shown as typed", code == 200 and x["weekly"]["reported"] == 7
             and x["readings"][0]["source"] == "typed", (code, x["weekly"]["reported"]))
        code, _ = srv.call("/api/v3/readings", {"account_id": cobalt, "kind": "weekly", "percent": 7, "resets_at": "2099-01-01T00:00:00Z"})
        step("S8 reading with an impossible reset date refused", code == 400, code)

        # S9 private link: only the laptop's own data; person can type a reading
        code, body = srv.call("/api/v3/laptops/link", {"device_id": b.device_id(srv), "action": "create"})
        tok = (body or {}).get("token")
        code, me = srv.call("/api/me/%s" % tok)
        text = json.dumps(me)
        step("S9 private link shows its laptop only", code == 200 and me["label"] == "laptop-b" and "laptop-a" not in text
             and a.device_id(srv) not in text, code)
        code, _ = srv.call("/api/me/%s/readings" % tok, {"account_id": indigo, "kind": "weekly", "percent": 19, "resets_at": resets})
        code2, _ = srv.call("/api/me/%s/readings" % tok, {"account_id": cobalt, "kind": "weekly", "percent": 9, "resets_at": resets})
        step("S9 person types a reading for their own account only", code == 200 and code2 == 403, (code, code2))

        # S10 rename sticks across the agent's next report
        srv.call("/api/v3/laptops/update", {"device_id": b.device_id(srv), "label": "Blake's laptop"})
        b.ship()
        d = next(x for x in srv.state()["devices"] if x["device_id"] == b.device_id(srv))
        step("S10 rename survives the agent's next report", d["label"] == "Blake's laptop" and d["reported_label"] == "laptop-b", d["label"])
        # S38 (2026-10-28) the person runs the setup again and enters their full name:
        # that new name replaces the admin's earlier rename
        bid = b.device_id(srv)
        cfg_b = json.load(open(os.path.join(b.agent, "config.json")))
        with open(os.path.join(b.agent, "config.json"), "w") as fh:
            json.dump(dict(cfg_b, label="Blake Archer"), fh)
        b.ship()
        d = next(x for x in srv.state()["devices"] if x["device_id"] == bid)
        step("S38 a full name entered in the setup replaces the admin's earlier rename", d["label"] == "Blake Archer", d["label"])
        with open(os.path.join(b.agent, "config.json"), "w") as fh:
            json.dump(cfg_b, fh)                                             # back to laptop-b for the next steps
        b.ship()

        # S11 remove a laptop: agent refused, data queued; restore: it arrives
        bid = b.device_id(srv)
        srv.call("/api/v3/laptops/remove", {"device_id": bid, "removed": True})
        before_n = srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=?", bid)[0][0]
        b.messages(5, at=datetime.now(timezone.utc))
        r = b.ship()
        s = srv.state()
        step("S11 removed laptop hidden and its agent refused", r.returncode != 0 and not dev(s, "Blake's laptop")
             and srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=?", bid)[0][0] == before_n, r.returncode)
        step("S11 its usage still counts as 'Removed laptops'", any(x["device_id"] == "_removed" for x in acct(s, "indigo")["weekly"]["devices"]))
        step("S11 its private link stops working", srv.call("/api/me/%s" % tok)[0] == 404)
        srv.call("/api/v3/laptops/remove", {"device_id": bid, "removed": False})
        r = b.ship()
        step("S11 restored: queued messages arrive, nothing lost", r.returncode == 0 and
             srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=?", bid)[0][0] == before_n + 5)

        # S12 remove + restore an account
        srv.call("/api/v3/accounts/remove", {"account_id": cobalt, "removed": True})
        s = srv.state()
        step("S12 removed account hidden everywhere", not acct(s, "cobalt") and cobalt not in dev(s, "laptop-a")["accounts"])
        srv.call("/api/v3/accounts/remove", {"account_id": cobalt, "removed": False})
        step("S12 restored account back", acct(srv.state(), "cobalt") is not None)

        # S13 permanent delete of a laptop
        c.sign_in("team")
        c.messages(8, at=datetime.now(timezone.utc) - timedelta(minutes=5))
        c.ship()
        cid = c.device_id(srv)
        code, _ = srv.call("/api/v3/laptops/purge", {"device_id": cid})
        step("S13 permanent delete needs 'remove' first", code == 400, code)
        srv.call("/api/v3/laptops/remove", {"device_id": cid, "removed": True})
        code, body = srv.call("/api/v3/laptops/purge", {"device_id": cid})
        left = srv.sql("SELECT (SELECT COUNT(*) FROM usage_events WHERE device_id=?) + (SELECT COUNT(*) FROM devices WHERE device_id=?)"
                       " + (SELECT COUNT(*) FROM limit_snapshots WHERE device_id=?)", cid, cid, cid)[0][0]
        s = srv.state()
        step("S13 laptop and all its data deleted from the server", code == 200 and left == 0
             and cid not in json.dumps(s["devices"]) and cid not in json.dumps(s["removed_devices"]), (code, left))
        step("S13 nothing about it left in the app (no undo list)", "blocked" not in s and cid not in json.dumps(s))
        c.messages(3, at=datetime.now(timezone.utc))
        r = c.ship()
        step("S13 its agent is refused and it doesn't come back", r.returncode != 0 and
             srv.sql("SELECT COUNT(*) FROM devices WHERE device_id=?", cid)[0][0] == 0)
        step("S13 there is no unblock", srv.call("/api/v3/blocked/unblock", {"kind": "device", "id": cid})[0] == 404)
        shutil.rmtree(os.path.join(c.agent, "state"))                          # reinstalled from scratch
        r = c.ship()
        new = c.device_id(srv)
        step("S13 reinstalled from scratch: shows up as a new laptop", r.returncode == 0 and new and new != cid
             and dev(srv.state(), "laptop-c") is not None, (r.returncode, new))

        # S14 permanent delete of an account (used on two laptops)
        b.sign_in("cobalt")
        time.sleep(1)
        b.messages(6, at=datetime.now(timezone.utc) + timedelta(seconds=2))
        b.ship()
        l14 = Laptop(scratch, "laptop-l", srv)                             # worked on cobalt, reports later
        l14.sign_in("cobalt")
        time.sleep(1)
        l14.messages(5, at=datetime.now(timezone.utc) + timedelta(seconds=1), session="l1", spacing=0.1)
        time.sleep(3)
        srv.call("/api/v3/accounts/remove", {"account_id": cobalt, "removed": True})
        code, _ = srv.call("/api/v3/accounts/purge", {"account_id": cobalt})
        n = srv.sql("SELECT (SELECT COUNT(*) FROM usage_events WHERE account_id=?) + (SELECT COUNT(*) FROM limit_snapshots WHERE account_id=?)"
                    " + (SELECT COUNT(*) FROM accounts WHERE account_id=?)", cobalt, cobalt, cobalt)[0][0]
        step("S14 account and its messages on every laptop deleted", code == 200 and n == 0, (code, n))
        l14.sign_in("indigo")
        time.sleep(1)
        r = l14.ship()                                                     # its cobalt messages are from before the delete
        n = srv.sql("SELECT (SELECT COUNT(*) FROM usage_events WHERE account_id=?) + (SELECT COUNT(*) FROM accounts WHERE account_id=?)",
                    cobalt, cobalt)[0][0]
        step("S14 old history for the deleted account is dropped, account not re-created", r.returncode == 0 and n == 0, n)
        h14 = [i["text"] for i in srv.state()["health"]["items"] if "laptop-l" in i["text"] and "deleted permanently" in i["text"]]
        step("S14 Health says which laptop sent messages for the deleted account", h14 and "5 messages" in h14[0], h14)

        # S39 (Upton, 2026-10-28) a deleted account in use again comes back by itself
        a.messages(4, at=datetime.now(timezone.utc) + timedelta(seconds=1))         # laptop-a still signed in to cobalt
        r = a.ship()
        s = srv.state()
        x = acct(s, "cobalt") or {}
        step("S39 a deleted account a laptop is signed in to again comes back by itself", r.returncode == 0
             and (x.get("restored") or {}).get("restored_by") == a.device_id(srv), (r.returncode, x.get("restored")))
        per = dict(srv.sql("SELECT device_id, COUNT(*) FROM usage_events WHERE account_id=? GROUP BY device_id", cobalt))
        step("S39 what's sent from now on counts; erased messages no laptop sends again stay erased",
             per.get(a.device_id(srv)) == 4 and b.device_id(srv) not in per, per)
        h39 = [i for i in s["health"]["items"] if "came back by itself" in i["text"] and "laptop-a" in i["text"]]
        step("S39 Health tells the admin it came back (info, nothing to do)", h39 and h39[0]["level"] == "info", h39)
        step("S14 the laptop itself kept reporting", dev(s, "laptop-a")["status"] == "reporting")
        r = l14.ship()                                                     # the server asks it for its history again
        n = srv.sql("SELECT COUNT(*) FROM usage_events WHERE account_id=? AND device_id=?", cobalt, l14.device_id(srv))[0][0]
        step("S39 the laptop whose messages were thrown away sends them again by itself", r.returncode == 0 and n == 5
             and "the server asked" in r.stdout and not dev(srv.state(), "laptop-l")["agent"].get("deleted_use"), (n, r.stdout[-300:]))
        r = l14.ship()
        step("S39 ...only once", r.returncode == 0 and "re-sending" not in r.stdout, r.stdout[-300:])
        a.sign_in("indigo")                                                      # back on another account

        # S15 server outage: nothing lost
        srv.stop()
        a.messages(7, at=datetime.now(timezone.utc) + timedelta(seconds=1))
        r = a.ship()
        srv.start()
        n0 = srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=?", a.device_id(srv))[0][0]
        r2 = a.ship()
        n1 = srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=?", a.device_id(srv))[0][0]
        step("S15 server down: agent fails cleanly, then catches up", r.returncode != 0 and r2.returncode == 0 and n1 == n0 + 7, (n0, n1))

        # S16 security
        code, _ = srv.call("/ingest/usage", {"device_id": "x", "events": []})
        code2, _ = srv.call("/ingest/usage", {"device_id": "x", "events": []}, key="wrong")
        step("S16 ingest without / with a wrong token refused", code == 401 and code2 == 401, (code, code2))
        step("S16 unknown private link refused", srv.call("/api/me/" + "z" * 32)[0] == 404)

        # S17 overview grid matches the laptops' numbers
        s = srv.state()
        ok = True
        for d in s["devices"]:
            for aid, x in d["accounts"].items():
                a_ = next((y for y in s["accounts"] if y["account_id"] == aid), None)
                row = next((y for y in (a_ or {"weekly": {"devices": []}})["weekly"]["devices"] if y["device_id"] == d["device_id"]), None)
                ok &= row is not None and abs((row["percent"] or 0) - (x["weekly"]["percent"] or 0)) < 1e-9
        step("S17 laptop view and account view agree for every cell", ok)

        # S18 per-model numbers add up to each account's usage
        ok = all(abs(sum(m["usd"] for m in y["models"]) - y["weekly"]["tracked_units"]) < 1e-4 for y in s["accounts"] if y["models"])
        step("S18 model breakdown adds up for every account", ok)
        ms = s["measurements"]
        step("S18 measurements behind the budget listed", ms and all(m["rise"] > 0 and m["usd"] >= 0 for m in ms),
             (len(ms), [(x["name"], [(r["kind"], r["percent"], r["at"], r.get("doubtful")) for r in x.get("readings") or []])
                        for x in s["accounts"]], s.get("doubtful")))

        # S19 every page route answers
        def page(p):
            req = urllib.request.Request(srv.base + p, headers={"Cookie": srv.cookie})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.geturl()
        bad = [p for p in ("/", "/my", "/account", "/accounts", "/laptops", "/accuracy", "/setup", "/me/x", "/app/app.js", "/app/me.js")
               if page(p)[0] != 200 or "/login" in page(p)[1]]
        step("S19 every page answers when signed in", not bad, bad)

        # S21 admin sign-in
        with urllib.request.urlopen(srv.base + "/laptops", timeout=20) as r:      # follows the redirect
            step("S21 signed out: pages send you to the sign-in page", "/login?next=%2Flaptops" in r.geturl(), r.geturl())
        code, _ = srv.call("/api/v3/state", signed_in=False)
        step("S21 signed out: no data", code == 401, code)
        step("S21 wrong password refused", srv.sign_in("wrong-password") == 401)
        step("S21 right password signs in", srv.sign_in() == 200 and srv.call("/api/v3/state")[1]["admin"] == "admin")
        code, _ = srv.call("/api/logout", {})
        step("S21 sign out ends the session", code == 200 and srv.call("/api/v3/state")[0] == 401)
        srv.sign_in()
        step("S21 agents and private links need no sign-in", a.ship().returncode == 0)

        # S22 agent 3.1: the laptop gets its own page and a "My Claude usage" shortcut
        a.ship()
        ext = ".url" if os.name == "nt" else (".webloc" if sys.platform == "darwin" else ".desktop")
        name = "My Claude usage" + ext if ext != ".desktop" else "my-claude-usage.desktop"
        short_desk = os.path.join(a.home, "Desktop", name)
        short_dir = os.path.join(a.agent, name)
        step("S22 shortcut on the desktop and in the agent folder", os.path.exists(short_desk) and os.path.exists(short_dir))
        url = json.load(open(os.path.join(a.agent, "state", "my_link.json")))["url"]
        step("S22 it opens this laptop's own page", url and url in open(short_desk).read()
             and srv.call("/api/me/" + url.rsplit("/", 1)[1], signed_in=False)[1]["label"] == "laptop-a", url)
        srv.call("/api/v3/laptops/link", {"device_id": a.device_id(srv), "action": "revoke"})
        a.ship()
        step("S22 admin turns the link off: shortcuts removed", not os.path.exists(short_desk) and not os.path.exists(short_dir))
        srv.call("/api/v3/laptops/link", {"device_id": a.device_id(srv), "action": "create"})
        a.ship()
        url2 = json.load(open(os.path.join(a.agent, "state", "my_link.json")))["url"]
        step("S22 new link: shortcut back with the new address", os.path.exists(short_desk) and url2 != url
             and url2 in open(short_desk).read())
        r = a.run("shipper.py", "--version")
        step("S22 agent version is the release being tested", r.stdout.strip().endswith(open(os.path.join(a.agent, "agent", "version.py")).read().split('"')[1]))

        # S23 5-hour windows per laptop
        d = dev(srv.state(), "laptop-a")
        cur = [w for w in d["five_hour"] if w["current"]]
        step("S23 the laptop's current 5-hour window is shown", cur and cur[0]["usd"] > 0
             and cur[0]["end"] > datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), d["five_hour"][:2])

        # S25 (A12/E5) no laptop above its account, weekly and 5-hour
        bad = [(x["name"], d["device_id"]) for x in s["accounts"] for d in x["weekly"]["devices"]
               if x["weekly"]["account_now_at_least"] is not None and d["percent"] is not None
               and d["percent"] > x["weekly"]["account_now_at_least"] + 0.05]
        bad += [(x["name"], k) for x in s["accounts"] if x.get("five_now") and x["five_now"]["account_now"] is not None
                for k, v in x["five_now"]["devices"].items() if v is not None and v > x["five_now"]["account_now"] + 0.05]
        step("S25 no laptop shows more than its whole account", not bad, bad)

        # S26 (A11, doctor) a typo is listed on Health, left out, deleted in one click
        rw = (datetime.now(timezone.utc) + timedelta(hours=59)).strftime("%Y-%m-%dT%H:%M:00Z")
        srv.call("/api/v3/readings", {"account_id": indigo, "kind": "weekly", "percent": 1, "resets_at": rw})
        s = srv.state()
        hit = [x for x in s["health"]["items"] if x.get("action", {}).get("act") == "delete-reading"]
        step("S26 Health lists the reading that doesn't fit, with a delete button", hit and "indigo" in hit[0]["text"], s["health"]["items"][:3])
        step("S26 it is left out: the account still shows its real %", acct(s, "indigo")["weekly"]["reported"] > 1)
        code, _ = srv.call("/api/v3/readings/delete", {"id": hit[0]["action"]["id"]} if hit else {"id": -1})
        s = srv.state()
        step("S26 deleted: gone from Health", code == 200 and not any(x.get("action") for x in s["health"]["items"]), code)

        # S27 (C3) terminal on one account and the desktop app on another, at the same time
        e = Laptop(scratch, "laptop-e", srv)
        e.sign_in("indigo")                                                 # terminal Claude Code: indigo
        desk = os.path.join(e.home, "AppData", "Roaming", "Claude")
        org = os.path.join(desk, "claude-code-sessions", team, "org1")
        os.makedirs(org)
        with open(os.path.join(desk, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": team}, fh)                   # desktop app: team
        with open(os.path.join(org, "local_1.json"), "w") as fh:
            json.dump({"cliSessionId": "desk1"}, fh)
        t = datetime.now(timezone.utc) - timedelta(minutes=20)
        e.messages(7, at=t, session="term1")
        e.messages(5, at=t, session="desk1", project="deskproj")
        r = e.ship()
        eid = e.device_id(srv)
        n_i = srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=? AND account_id=?", eid, indigo)[0][0]
        n_t = srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=? AND account_id=?", eid, team)[0][0]
        step("S27 terminal and desktop on different accounts: each message to its own account", r.returncode == 0
             and (n_i, n_t) == (7, 5), (r.returncode, n_i, n_t, r.stderr[-300:]))

        # S24 (B2) the desktop account's 5-hour window was only guessed (from its
        # first message 20 min ago); /usage says it resets in 2 hours: that wins
        s = srv.state()
        g = [w for w in dev(s, "laptop-e")["five_hour"] if w["current"] and w["account_id"] == team]
        step("S24 before: window guessed from the first message", g and not g[0]["exact"], g[:1])
        r5 = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:00Z")
        code, _ = srv.call("/api/v3/readings", {"account_id": team, "kind": "5h", "percent": 30, "resets_at": r5})
        s = srv.state()
        cur = [w for w in dev(s, "laptop-e")["five_hour"] if w["current"] and w["account_id"] == team]
        step("S24 after the 5-hour % from /usage: the window ends at its reset", code == 200 and cur and cur[0]["end"] == r5
             and cur[0]["exact"] and cur[0]["usd"] > 0, (code, cur[:1]))
        f = acct(s, "team")["five_now"]
        step("S24 account's 5-hour figure = the reading (+ use since)", f and f["end"] == r5 and f["account_now"] >= 30
             and f["reported"] == 30, f)
        bad = [(x["name"], k) for x in s["accounts"] if x.get("five_now") and x["five_now"]["account_now"] is not None
               for k, v in x["five_now"]["devices"].items() if v is not None and v > x["five_now"]["account_now"] + 0.05]
        step("S24 no laptop above its account in the 5-hour window", not bad, bad)

        # S28 (C9) a laptop whose clock runs 2 hours ahead: counted now, not lost
        f_ = Laptop(scratch, "laptop-f", srv)
        f_.sign_in("indigo")
        f_.messages(6, at=datetime.now(timezone.utc) + timedelta(hours=2))
        f_.ship()
        s = srv.state()
        fd = dev(s, "laptop-f")
        x = (fd or {}).get("accounts", {}).get(indigo, {}).get("weekly") or {}
        step("S28 clock 2 h ahead: messages counted at arrival, shown this week", fd and (x.get("units") or 0) > 0
             and srv.sql("SELECT MAX(ts) FROM usage_events WHERE device_id=?", f_.device_id(srv))[0][0]
             <= (datetime.now(timezone.utc) + timedelta(minutes=11)).strftime("%Y-%m-%dT%H:%M:%S"), x)

        # (S24 typed 30% for this account's current 5-hour window: the samples go on from there)
        # S30 (A15/B8) a desktop-app-only laptop: the account's weekly and
        # 5-hour % update by themselves from the app's own samples - nothing typed
        g = Laptop(scratch, "laptop-g", srv)
        g.sign_in("team")
        gd = os.path.join(g.home, "AppData", "Roaming", "Claude")
        os.makedirs(os.path.join(gd, "claude-code-sessions", team, "org-team"))
        with open(os.path.join(gd, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": team}, fh)
        reset_w = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:00Z")
        srv.call("/api/v3/readings", {"account_id": team, "kind": "weekly", "percent": 20, "resets_at": reset_w})
        base_ms = int((time.time() - 3600) * 1000)
        hist = {"version": 2, "samples": [{"t": base_ms + i * 900000, "org": "org-team", "u": {"fh": 32 + 2 * i, "sd": 30 + i}}
                                          for i in range(4)]}
        def write_hist():
            with open(os.path.join(gd, "plan-usage-history.json"), "w") as fh:
                json.dump(hist, fh)
        write_hist()
        g.messages(3, at=datetime.now(timezone.utc) - timedelta(minutes=50))
        r = g.ship()
        x = acct(srv.state(), "team")
        step("S30 desktop app's % sent by the agent and shown, nothing typed", r.returncode == 0 and "plan use: 4 sample(s)" in r.stdout
             and x["weekly"]["reported"] == 33.0 and x["weekly"]["reported_source"] == "desktop", (r.stdout[-300:], x["weekly"]["reported"]))
        step("S30 5-hour % from the app too", x["five_now"] and x["five_now"]["reported"] == 38.0, x["five_now"])
        hist["samples"].append({"t": base_ms + 4 * 900000, "org": "org-team", "u": {"fh": 41, "sd": 35}})
        write_hist()
        r = g.ship()
        x = acct(srv.state(), "team")
        step("S30 15 minutes later: the new % arrives on the next run by itself", "plan use: 1 sample(s)" in r.stdout
             and x["weekly"]["reported"] == 35.0 and x["five_now"]["reported"] == 41.0, (x["weekly"]["reported"], x["five_now"]))
        dg = (dev(srv.state(), "laptop-g") or {}).get("desktop") or {}
        step("S30 the agent reports what it sees of the desktop app's usage record", dg.get("app") and dg.get("file")
             and dg.get("entries") == 5 and dg.get("latest_org_known") is True and dg.get("sent_upto"), dg)
        step("S30 the account's figure is no longer flagged as old", not any("team@example.com: the last weekly" in i["text"]
                                                                          for i in srv.state()["health"]["items"]))
        # S33 the desktop app records the % only for a day after its tray icon
        # was opened: the agent reports when that was (and nothing else of the app's config)
        tray_ms = int((time.time() - 30 * 3600) * 1000)
        with open(os.path.join(gd, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": team, "planUsageLastTrayOpenAt": tray_ms, "secretThing": "never-sent"}, fh)
        r = g.ship()
        dg = (dev(srv.state(), "laptop-g") or {}).get("desktop") or {}
        raw = srv.sql("SELECT desktop_diag FROM devices WHERE device_id=?", g.device_id(srv))[0][0] or ""
        step("S33 the agent reports when the desktop app's tray icon was last opened", r.returncode == 0
             and (dg.get("tray_open") or "").startswith(datetime.fromtimestamp(tray_ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M"))
             and "never-sent" not in raw, (dg, raw[:200]))

        # S34 a desktop app update moves its data folder (as on 2026-10-20:
        # Roaming/Claude -> Local/Claude-Data/claude_*): the agent follows it by
        # itself - readings and the app's account keep coming
        moved = os.path.join(g.home, "AppData", "Local", "Claude-Data", "claude_test1")
        os.makedirs(os.path.dirname(moved), exist_ok=True)
        shutil.move(gd, moved)
        os.makedirs(gd)
        open(os.path.join(gd, ".user-data-left.claude_test1"), "w").close()
        hist["samples"].append({"t": max(x["t"] for x in hist["samples"]) + 60000, "org": "org-team", "u": {"fh": 44, "sd": 37}})
        with open(os.path.join(moved, "plan-usage-history.json"), "w") as fh:
            json.dump(hist, fh)
        r = g.ship()
        x = acct(srv.state(), "team")
        dg = (dev(srv.state(), "laptop-g") or {}).get("desktop") or {}
        step("S34 desktop app moved its data folder: the agent finds it and the new % arrives",
             r.returncode == 0 and "plan use: 1 sample(s)" in r.stdout and x["weekly"]["reported"] == 37.0
             and dg.get("app") and dg.get("where") == "claude-data", (r.stdout[-300:], x["weekly"]["reported"], dg))
        step("S34 the desktop app's account is still known after the move",
             (dev(srv.state(), "laptop-g") or {}).get("account_now") == team)

        # S35 one laptop's desktop app didn't check (the PC woke from sleep, the
        # app wasn't restarted): another laptop on the same account whose app
        # did check gives the account's exact % - and the stale one, reporting
        # again, doesn't put an older figure back
        q = Laptop(scratch, "laptop-q", srv)
        q.sign_in("team")
        qd = os.path.join(q.home, "AppData", "Local", "Claude-Data", "claude_q")
        os.makedirs(os.path.join(qd, "claude-code-sessions", team, "org-team"))
        with open(os.path.join(qd, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": team}, fh)
        fresh_ms = max(x["t"] for x in hist["samples"]) + 2 * 60000        # newer, and not over 10 min ahead
        with open(os.path.join(qd, "plan-usage-history.json"), "w") as fh:
            json.dump({"version": 2, "samples": [{"t": fresh_ms, "org": "org-team", "u": {"fh": 47, "sd": 39}}]}, fh)
        r = q.ship()
        x = acct(srv.state(), "team")
        step("S35 another laptop's fresh check gives the account's exact % (one app didn't check)",
             r.returncode == 0 and x["weekly"]["reported"] == 39.0 and x["weekly"]["reported_source"] == "desktop",
             (r.stdout[-200:], x["weekly"]["reported"]))
        r = g.ship()                                                   # the stale laptop reports again
        x = acct(srv.state(), "team")
        step("S35 the stale laptop reporting again doesn't bring back its older figure",
             r.returncode == 0 and x["weekly"]["reported"] == 39.0, x["weekly"]["reported"])

        # S36 a new account whose plan can't be known (desktop app only, no
        # readings yet): the admin is asked which plan it is, one click sets it,
        # the question goes away and its laptop gets a % on the plan's own scale
        n_ = Laptop(scratch, "laptop-n", srv)
        n_.sign_in("noplan")
        n_.messages(20, at=datetime.now(timezone.utc) - timedelta(minutes=30))
        n_.ship()
        noplan = ACCT["noplan"][0]
        def asks():
            return [i for i in srv.state()["health"]["items"]
                    if (i.get("action") or {}).get("act") == "ask-plan" and i["action"]["account_id"] == noplan]
        q1 = asks()
        step("S36 new account with no plan: the admin is asked which plan it is", q1 and q1[0]["level"] == "warn"
             and "Which plan is farley@example.com?" in q1[0]["text"], q1)
        code, _ = srv.call("/api/v3/accounts/update", {"account_id": noplan, "tier_override": "pro"})
        x = acct(srv.state(), "noplan")
        d = (x["weekly"]["devices"] or [{}])[0]
        b_week = srv.state()["fits"]["weekly"]["budget"]
        step("S36 one click sets it: no more question, its laptop's % uses the Pro week", code == 200 and not asks()
             and x["tier"] == "pro" and d.get("percent") is not None
             and abs(d["percent"] - 100.0 * d["units"] / b_week) < 0.01, (code, x["tier"], d, b_week))

        # S37 (soren, 2026-10-26) the agent's scheduled task stopped running while
        # the laptop was used: the next Claude reply (the Stop hook) starts the
        # agent again, and Health says the task wasn't running
        s_ = Laptop(scratch, "laptop-s", srv)
        s_.sign_in("cobalt")
        s_.ship()
        seen37 = srv.sql("SELECT last_seen FROM devices WHERE device_id=?", s_.device_id(srv))[0][0]
        old = time.time() - 3 * 3600                                      # its last run, 3 hours ago
        st_dir = os.path.join(s_.agent, "state")
        with open(os.path.join(st_dir, "run.json"), "w") as fh:
            json.dump({"started": old, "finished": old + 5, "started_by": "task"}, fh)
        os.utime(os.path.join(st_dir, "runs.log"), (old, old))
        time.sleep(2)
        s_.messages(3, at=datetime.now(timezone.utc))                     # someone is working in Claude
        r = s_.run("statusline.py", "--hook", stdin="{}", env={"CUM_NO_REVIVE": ""})   # ...and Claude replies
        came_back = None
        for _ in range(60):
            row = srv.sql("SELECT last_seen, agent_health FROM devices WHERE device_id=?", s_.device_id(srv))[0]
            hl = json.loads(row[1] or "{}")
            if row[0] > seen37 and hl.get("started_by") == "claude":
                came_back = hl
                break
            time.sleep(1)
        step("S37 task stopped: the next Claude reply starts the agent again by itself", r.returncode == 0 and came_back,
             (r.stdout[-200:], r.stderr[-200:]))
        rev = json.load(open(os.path.join(st_dir, "revive.json")))
        h37 = [i["text"] for i in srv.state()["health"]["items"] if "laptop-s" in i["text"] and "restarted" in i["text"]]
        step("S37 a run Claude started after a quiet spell, with the task fine, is no fault: no Health note (2026-11-04)",
             not h37 and rev.get("did") and not rev.get("task_fix"), (h37, rev))
        r = s_.run("statusline.py", "--hook", stdin="{}", env={"CUM_NO_REVIVE": ""})
        step("S37 one rescue at a time (the agent just ran: nothing more is started)",
             json.load(open(os.path.join(st_dir, "revive.json")))["at"] == rev["at"])

        # S31 which Claude program each laptop uses (VS Code, terminal, desktop app)
        h = Laptop(scratch, "laptop-h", srv)
        h.sign_in("indigo")
        h.messages(3, at=datetime.now(timezone.utc) - timedelta(minutes=5), entrypoint="claude-vscode", session="v1")
        h.messages(2, at=datetime.now(timezone.utc) - timedelta(minutes=4), entrypoint="cli", session="t1")
        h.ship()
        apps = {x["app"]: x["messages"] for x in (dev(srv.state(), "laptop-h") or {}).get("apps", [])}
        step("S31 the admin sees which Claude program each laptop uses", apps == {"VS Code": 3, "terminal": 2}, apps)

        # S32 how each message's account is known: certain (desktop session, account log) or a guess
        k = Laptop(scratch, "laptop-k", srv)
        k.messages(3, at=datetime.now(timezone.utc) - timedelta(days=2), session="old-term")    # before any account log
        kd = os.path.join(k.home, "AppData", "Roaming", "Claude")
        os.makedirs(os.path.join(kd, "claude-code-sessions", team, "org-k"))
        with open(os.path.join(kd, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": team}, fh)
        with open(os.path.join(kd, "claude-code-sessions", team, "org-k", "local_1.json"), "w") as fh:
            json.dump({"cliSessionId": "old-desk"}, fh)
        k.messages(2, at=datetime.now(timezone.utc) - timedelta(days=2), session="old-desk", project="dp")
        k.sign_in("indigo")
        time.sleep(1)
        k.messages(4, at=datetime.now(timezone.utc) + timedelta(seconds=1), session="new-term", project="np")
        k.ship()
        kid = k.device_id(srv)
        srcs = dict(srv.sql("SELECT session_id, acct_src FROM usage_events WHERE device_id=? GROUP BY session_id", kid))
        step("S32 old terminal history is marked a guess, desktop sessions and new messages certain",
             srcs == {"old-term": "guess", "old-desk": "session", "new-term": "log"}, srcs)

        # S40 (Aston, 2026-10-28) the desktop app's % entries from before the install,
        # its organization filed under two accounts: the account whose desktop
        # session was going then gets them; still ambiguous ones are skipped and
        # the laptop says why
        dq = Laptop(scratch, "laptop-d", srv)
        indigo_id = ACCT["indigo"][0]
        qd = os.path.join(dq.home, "AppData", "Roaming", "Claude")
        hour = 3600 * 1000
        t1 = int((time.time() - 2 * 86400) * 1000)          # two days ago, long before the agent
        t2, t3 = t1 + 6 * hour, t1 + 12 * hour
        for who, name, a, b in ((team, "local_1.json", t1 - hour, t1 + hour), (indigo_id, "local_2.json", t2 - hour, t2 + hour),
                                (team, "local_3.json", t3 - hour, t3 + hour), (indigo_id, "local_4.json", t3 - hour, t3 + hour)):
            os.makedirs(os.path.join(qd, "claude-code-sessions", who, "org-q"), exist_ok=True)
            with open(os.path.join(qd, "claude-code-sessions", who, "org-q", name), "w") as fh:
                json.dump({"cliSessionId": name, "createdAt": a, "lastActivityAt": b}, fh)
        with open(os.path.join(qd, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": indigo_id}, fh)
        with open(os.path.join(qd, "plan-usage-history.json"), "w") as fh:
            json.dump({"version": 2, "samples": [{"t": t1, "org": "org-q", "u": {"fh": 5, "sd": 20}},
                                                 {"t": t2, "org": "org-q", "u": {"fh": 6, "sd": 30}},
                                                 {"t": t3, "org": "org-q", "u": {"fh": 7, "sd": 40}}]}, fh)
        r = dq.ship()
        qid = dq.device_id(srv)
        got = srv.sql("SELECT account_id, seven_day FROM plan_usage WHERE device_id=? ORDER BY t", qid)
        step("S40 desktop % from before the install goes to the account whose session was going then",
             r.returncode == 0 and got == [(team, 20.0), (indigo_id, 30.0)], (got, r.stdout[-300:]))
        dq.ship()                                                          # its next report carries why
        diag = json.loads(srv.sql("SELECT desktop_diag FROM devices WHERE device_id=?", qid)[0][0] or "{}")
        step("S40 an entry both accounts' sessions cover is skipped, and the laptop says why",
             diag.get("skipped") == {"shared_org": 1}, diag.get("skipped"))

        # S41 (Alan, 2026-10-29) a laptop the admin deleted permanently is reinstalled: its own
        # reports stay refused, but the setup's check-in brings it back by itself - same
        # laptop, its history sent again - and Health says so
        r41 = Laptop(scratch, "laptop-r", srv)
        r41.sign_in("indigo")
        r41.messages(5, at=datetime.now(timezone.utc) - timedelta(minutes=3), session="r1")
        r41.ship()
        rid = r41.device_id(srv)
        srv.call("/api/v3/laptops/remove", {"device_id": rid, "removed": True})
        code, _ = srv.call("/api/v3/laptops/purge", {"device_id": rid})
        r = r41.ship()
        step("S41 a deleted laptop's own reports are refused", code == 200 and r.returncode != 0
             and srv.sql("SELECT COUNT(*) FROM devices WHERE device_id=?", rid)[0][0] == 0, (code, r.returncode))
        h = r41.run("shipper.py", "--hello")                               # what the setup runs
        r = r41.ship()
        n = srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id=?", rid)[0][0]
        d41 = dev(srv.state(), "laptop-r") or {}
        step("S41 the setup run again brings it back by itself: same laptop, its history sent again",
             h.returncode == 0 and "hello: ok" in h.stdout and r.returncode == 0 and d41.get("device_id") == rid and n == 5,
             (h.stdout[-200:], r.returncode, n))
        i41 = [i for i in srv.state()["health"]["items"] if "laptop-r came back by itself" in i["text"]]
        step("S41 Health tells the admin it came back (info)", i41 and i41[0]["level"] == "info", i41)

        # S42 (Upton, 2026-10-30) an old desktop session kept open after switching accounts:
        # its messages count for the account signed in when each was sent, not the one
        # the session was started on
        u42 = Laptop(scratch, "laptop-u", srv)
        ud = os.path.join(u42.home, "AppData", "Roaming", "Claude")
        os.makedirs(os.path.join(ud, "claude-code-sessions", indigo, "org-u"))
        with open(os.path.join(ud, "claude-code-sessions", indigo, "org-u", "local_1.json"), "w") as fh:
            json.dump({"cliSessionId": "old-indigo"}, fh)                # started while on indigo
        with open(os.path.join(ud, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": indigo}, fh)
        u42.ship()                                                      # the agent logs: desktop on indigo
        time.sleep(1.2)
        u42.messages(3, at=datetime.now(timezone.utc), session="old-indigo", project="up", spacing=0.1)
        time.sleep(1.2)
        with open(os.path.join(ud, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": team}, fh)                # switched to another account
        u42.run("statusline.py", "--hook", stdin="{}")
        time.sleep(1.2)
        u42.messages(4, at=datetime.now(timezone.utc), session="old-indigo", project="up", spacing=0.1)
        r = u42.ship()
        got = dict(srv.sql("SELECT account_id, COUNT(*) FROM usage_events WHERE device_id=? GROUP BY account_id", u42.device_id(srv)))
        step("S42 an old session kept open after a switch counts for the account signed in then",
             r.returncode == 0 and got.get(indigo) == 3 and got.get(team) == 4, got)

        # S43 (2026-10-30) Claude's own plan label: Pro ("default_claude_ai") is known by itself,
        # and a plan set by hand can't contradict it
        p43 = Laptop(scratch, "laptop-p", srv)
        p43.sign_in("proai")
        p43.messages(2, at=datetime.now(timezone.utc) - timedelta(minutes=2), session="p1")
        p43.ship()
        proai = ACCT["proai"][0]
        x = acct(srv.state(), "proai") or {}
        step("S43 a Pro account is Pro by itself (Claude reports 'default_claude_ai')",
             x.get("tier") == "pro" and x.get("tier_source") == "reported", (x.get("tier"), x.get("tier_source")))
        srv.call("/api/v3/accounts/update", {"account_id": proai, "tier_override": "max20"})
        x = acct(srv.state(), "proai") or {}
        step("S43 a plan set by hand can't contradict the one Claude reports", x.get("tier") == "pro", x.get("tier"))

        # S44 (2026-11-02) Claude's plan names: Pro / Max / Ultra; Ultra has no 5-hour limit
        # (verified accounts) - shown only while Claude reports a 5-hour % for it
        u44 = Laptop(scratch, "laptop-ultra", srv)
        u44.sign_in("ultra")
        u44.messages(3, at=datetime.now(timezone.utc) - timedelta(minutes=3), session="u1")
        u44.ship()
        st44 = srv.state()
        x = acct(st44, "ultra") or {}
        step("S44 the plans are named Pro, Max and Ultra", st44.get("tiers") == {"pro": "Pro", "max5": "Max", "max20": "Ultra"},
             st44.get("tiers"))
        step("S44 an account Claude reports as Ultra is Ultra by itself", x.get("tier") == "max20" and x.get("tier_source") == "reported",
             (x.get("tier"), x.get("tier_source")))
        step("S44 an Ultra account Claude reports no 5-hour % for shows no 5-hour limit",
             x.get("five_no_limit") is True and (x.get("five_now") or {}).get("no_limit") is True, (x.get("five_no_limit"), x.get("five_now")))
        step("S44 the Health and Setup pages answer", page("/health")[0] == 200 and page("/setup")[0] == 200)

        # S45 the public edition has one admin: no organizations, people, groups or View as - the admin
        # sees every Claude account and laptop as soon as it reports, and changes everything
        a45 = Laptop(scratch, "laptop-acme", srv)
        a45.sign_in("acme")
        a45.messages(3, at=datetime.now(timezone.utc) - timedelta(minutes=4), session="a1")
        r45 = a45.ship()
        st = srv.state()
        gone45 = [srv.call(p_, b_)[0] for p_, b_ in (
            ("/api/v3/orgs/create", {"name": "Acme", "domains": "acme.test"}),
            ("/api/v3/people/save", {"username": "user@acme.test", "role": "user"}),
            ("/api/v3/groups/save", {"name": "Team leads"}),
            ("/api/v3/accounts/move", {"account_id": ACCT["acme"][0], "org_id": None}))]
        step("S45 one admin: there are no organizations, people or groups to make",
             gone45 == [404] * 4 and not any(k in st for k in ("orgs", "org_view", "viewing_as")), gone45)
        step("S45 a new account and its laptop show up for the admin by themselves",
             r45.returncode == 0 and acct(st, "acme") is not None and dev(st, "laptop-acme") is not None
             and (acct(st, "acme") or {}).get("org_id") is None, r45.stderr[-300:])
        c45, v45 = srv.call("/api/v3/state?as=user%40acme.test&org=x")
        step("S45 no View as: the state is the admin's whatever the address asks for",
             c45 == 200 and "viewing_as" not in v45 and v45.get("writes_enabled") is True
             and sorted(a_["account_id"] for a_ in v45["accounts"]) == sorted(a_["account_id"] for a_ in st["accounts"]),
             (c45, v45.get("viewing_as")))
        step("S45 the Organization page and the Windows setup download are gone",
             srv.call("/org")[0] == 404 and srv.call("/api/v3/setup/download")[0] == 404)
        dev45 = a45.device_id(srv)
        c_ren = srv.call("/api/v3/laptops/update", {"device_id": dev45, "label": "laptop-acme"})[0]
        c_notes = srv.call("/api/v3/laptops/update", {"device_id": dev45, "notes_hidden": True})[0]
        c_read = srv.call("/api/v3/readings", {"account_id": ACCT["acme"][0], "kind": "weekly", "percent": 10,
                                               "resets_at": iso(datetime.now(timezone.utc) + timedelta(days=3))})[0]
        c_old = srv.call("/api/overview")[0]
        step("S48 the admin renames laptops, hides their notes, types readings and opens the old views",
             (c_ren, c_notes, c_read, c_old) == (200, 200, 200, 200), (c_ren, c_notes, c_read, c_old))
        srv.call("/api/v3/laptops/update", {"device_id": dev45, "notes_hidden": False})
        r_ids = [r_["id"] for r_ in (acct(srv.state(), "acme") or {}).get("readings") or [] if r_.get("source") == "typed"]
        if r_ids:
            srv.call("/api/v3/readings/delete", {"id": r_ids[0]})

        # S49 (2026-11-05) History: the last 4 weeks and 30 days, scoped like every other page
        h49 = Laptop(scratch, "laptop-history", srv)
        h49.sign_in("acme")
        now49 = datetime.now(timezone.utc)
        h49.messages(2, at=now49 - timedelta(days=20), session="h1")       # before the monitor: an estimate
        h49.messages(3, at=now49 - timedelta(days=9), session="h2")
        h49.messages(1, at=now49 - timedelta(minutes=5), session="h3")
        r49 = h49.ship()
        dev49 = h49.device_id(srv)
        code, hs = srv.call("/api/v3/history?tz=300")
        ha = next((x for x in (hs or {}).get("accounts") or [] if x["account_id"] == ACCT["acme"][0]), {})
        mon = (ha.get("month") or {}).get(dev49) or {}
        weeks = ha.get("weeks") or []
        step("S49 the history has every account's last 4 weeks (this one last) and 30 days by day",
             r49.returncode == 0 and code == 200 and len(weeks) == 4 and weeks[-1].get("current") is True
             and len(ha.get("days") or []) == 30 and mon.get("messages") == 6, (code, len(weeks), len(ha.get("days") or []), mon))
        in_week = [sum(d["messages"] for d in w["devices"] if d["device_id"] == dev49) for w in weeks]
        step("S49 each message is in the week it was sent in",
             sum(in_week) == 6 and in_week[-1] == 1, in_week)
        old = [d for w in weeks for d in w["devices"] if d["device_id"] == dev49 and w["start"] < (now49 - timedelta(days=14)).isoformat()]
        step("S49 use from before the laptop had the monitor is marked as an estimate",
             any(d.get("estimated") for d in old), old)
        step("S49 no laptop above its account in any week",
             all(d["percent"] is None or w["account"] is None or d["percent"] <= w["account"] + 0.01
                 for a in hs["accounts"] for w in a["weeks"] for d in w["devices"]))
        step("S49 the History page answers", page("/history")[0] == 200)

        # S50 (2026-11-09) every model counts by its version; a model that isn't Claude counts nothing
        g50 = Laptop(scratch, "laptop-local-model", srv)
        g50.sign_in("noplan")
        g50.messages(3, at=datetime.now(timezone.utc) - timedelta(minutes=6), session="g1")
        g50.ship()
        units0 = (acct(srv.state(), "noplan") or {}).get("weekly", {}).get("tracked_units") or 0.0
        g50.messages(5, model="gemma4:31b", at=datetime.now(timezone.utc) - timedelta(minutes=4), session="g2")
        g50.messages(2, model="claude-opus-4-6", at=datetime.now(timezone.utc) - timedelta(minutes=2), session="g3")
        r50 = g50.ship()
        st50 = srv.state()
        x50 = acct(st50, "noplan") or {}
        units1 = (x50.get("weekly") or {}).get("tracked_units") or 0.0
        n50 = srv.sql("SELECT COUNT(*) FROM usage_events WHERE model='gemma4:31b'")[0][0]
        ms50 = {m["model"]: m for m in x50.get("models") or []}
        step("S50 a local (non-Claude) model's messages arrive but count nothing toward the Claude account",
             r50.returncode == 0 and n50 == 5 and units1 > units0 and "Opus 4.6" in ms50
             and abs((units1 - units0) - ms50["Opus 4.6"]["units"]) < 1e-6, (n50, units0, units1, list(ms50)))

        # S51 (2026-11-10) a laptop that used an account BEFORE keeps that account's old plan in its
        # account log and sends it on every report: it must not change the plan the account's own
        # laptops report now (cobalt flipped Pro / Ultra every minute and every laptop's % shrank 5x)
        o51 = Laptop(scratch, "laptop-old-plan", srv)
        uuid51, email51, _ = ACCT["cobalt"]
        with open(os.path.join(o51.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": uuid51, "emailAddress": email51,
                                        "userRateLimitTier": "default_claude_ai"}}, fh)
        o51.run("statusline.py", "--hook", stdin="{}")
        o51.messages(2, at=datetime.now(timezone.utc) - timedelta(minutes=20), session="o1")   # used cobalt then
        o51.sign_in("team")
        changes0 = srv.sql("SELECT COUNT(*) FROM plan_changes WHERE account_id=?", cobalt)[0][0]
        r51 = [o51.ship() for _ in range(2)]
        plan51 = srv.sql("SELECT plan FROM accounts WHERE account_id=?", cobalt)[0][0]
        changes1 = srv.sql("SELECT COUNT(*) FROM plan_changes WHERE account_id=?", cobalt)[0][0]
        x51 = acct(srv.state(), "cobalt") or {}
        step("S51 an old plan in a laptop's account history doesn't change the account's plan",
             all(r.returncode == 0 for r in r51) and plan51 == "default_claude_max_20x" and changes1 == changes0
             and x51.get("tier") == "max20", (plan51, changes0, changes1, x51.get("tier")))
        n51 = Laptop(scratch, "laptop-new-account", srv)
        new51 = ("5f5f5f5f-0000-4000-8000-0000000000aa", "fresh@example.com")
        with open(os.path.join(n51.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": new51[0], "emailAddress": new51[1],
                                        "organizationRateLimitTier": "default_claude_max_5x"}}, fh)
        n51.run("statusline.py", "--hook", stdin="{}")
        n51.messages(2, at=datetime.now(timezone.utc) - timedelta(minutes=20), session="f1")
        n51.sign_in("team")
        n51.ship()
        step("S51 an account known only from a laptop's history still gets the plan it had there",
             srv.sql("SELECT plan FROM accounts WHERE account_id=?", new51[0]) == [("default_claude_max_5x",)],
             srv.sql("SELECT plan FROM accounts WHERE account_id=?", new51[0]))

        # S52 (2026-11-10) a plan change only Claude's own readings show: indigo went Ultra -> Max while
        # its laptops (desktop app only) kept reporting Ultra; Ultra has no 5-hour %, so its return tells
        u52 = Laptop(scratch, "laptop-plan-change", srv)
        id52, org52 = "4c4c4c4c-0000-4000-8000-0000000000bb", "org-planchange"
        with open(os.path.join(u52.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": id52, "emailAddress": "downgrade@example.com",
                                        "organizationRateLimitTier": "default_claude_max_20x"}}, fh)
        d52 = os.path.join(u52.home, "AppData", "Roaming", "Claude")
        os.makedirs(os.path.join(d52, "claude-code-sessions", id52, org52))
        with open(os.path.join(d52, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": id52}, fh)
        ms52 = int((time.time() - 4 * 3600) * 1000)
        smp52 = [{"t": ms52 + i * 1800000, "org": org52, "u": {"sd": 60 + i}} for i in range(4)]          # Ultra: no 5-hour %
        smp52 += [{"t": ms52 + (5 + i) * 1800000, "org": org52, "u": {"fh": 3 + 2 * i, "sd": 2 + i}} for i in range(2)]
        with open(os.path.join(d52, "plan-usage-history.json"), "w") as fh:
            json.dump({"version": 2, "samples": smp52}, fh)
        u52.run("statusline.py", "--hook", stdin="{}")
        u52.messages(4, at=datetime.now(timezone.utc) - timedelta(minutes=30), session="u1")
        r52 = u52.ship()
        st52 = srv.state()
        x52 = next((a for a in st52["accounts"] if a["account_id"] == id52), {})
        h52 = [h for h in st52["health"]["items"] if "changed its plan" in h["text"] and "downgrade@" in h["text"]]
        step("S52 a plan change seen only in Claude's readings: no longer Ultra, counted as Max until confirmed",
             r52.returncode == 0 and srv.sql("SELECT plan FROM accounts WHERE account_id=?", id52) == [("default_claude_max_20x",)]
             and (x52.get("tier"), x52.get("tier_source"), x52.get("tier_confidence")) == ("max5", "changed", "low")
             and (x52.get("plan_change") or {}).get("from") == "max20",
             (r52.stdout[-300:], {k: x52.get(k) for k in ("tier", "tier_source", "tier_confidence", "plan_change")}))
        step("S52 Health says the plan changed and asks which plan it is now",
             h52 and h52[0]["level"] == "warn" and (h52[0].get("action") or {}).get("act") == "ask-plan", h52)
        srv.call("/api/v3/accounts/update", {"account_id": id52, "tier_override": "pro"})
        x52 = next((a for a in srv.state()["accounts"] if a["account_id"] == id52), {})
        step("S52 the plan the admin picks wins over the old reported Ultra", (x52.get("tier"), x52.get("tier_source")) == ("pro", "override"),
             (x52.get("tier"), x52.get("tier_source")))

        # S53 (2026-11-10) Not tracked: when Claude's % rose and how much the monitored laptops explain -
        # a rise while the laptop worked is explained, a rise while it was idle is someone else
        n53 = Laptop(scratch, "laptop-not-tracked", srv)
        id53, org53 = "3b3b3b3b-0000-4000-8000-0000000000cc", "org-nottracked"
        with open(os.path.join(n53.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": id53, "emailAddress": "shared@example.com",
                                        "organizationRateLimitTier": "default_claude_ai"}}, fh)
        d53 = os.path.join(n53.home, "AppData", "Roaming", "Claude")
        os.makedirs(os.path.join(d53, "claude-code-sessions", id53, org53))
        with open(os.path.join(d53, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": id53}, fh)
        set53 = None
        if not ((srv.state().get("fits") or {}).get("weekly") or {}).get("budget"):
            set53 = srv.call("/api/v3/settings/budget", {"weekly": 1000})[0]
        t53 = int((time.time() - 4 * 3600) * 1000)
        # 10% -> 11% while the laptop worked, then 11% -> 17% while nobody monitored worked
        smp53 = [(0, 10), (30, 11), (60, 11), (90, 17), (120, 17)]
        with open(os.path.join(d53, "plan-usage-history.json"), "w") as fh:
            json.dump({"version": 2, "samples": [{"t": t53 + m * 60000, "org": org53, "u": {"fh": 5, "sd": p}} for m, p in smp53]}, fh)
        n53.run("statusline.py", "--hook", stdin="{}")
        n53.messages(20, at=datetime.fromtimestamp(t53 / 1000 + 10 * 60, timezone.utc), session="n1", spacing=30)
        r53 = n53.ship()
        st53 = srv.state()
        x53 = next((a for a in st53["accounts"] if a["account_id"] == id53), {})
        u53 = x53.get("untracked") or {}
        idle53 = [q for q in u53.get("periods") or [] if q["idle"]]
        step("S53 a rise while no monitored laptop worked is listed as someone else's, with when and how much",
             r53.returncode == 0 and len(idle53) == 1 and idle53[0]["points"] == 6.0 and idle53[0]["laptops"] < 0.5
             # each hour is rounded to 2 decimals; the rise falls into 3-4 hours depending on the clock (7.01 at 06:28)
             and abs(sum(h[1] for h in u53.get("hours") or []) - 7.0) < 0.05,
             (r53.stdout[-200:], u53.get("periods"), sum(h[1] for h in u53.get("hours") or [])))
        step("S53 the rise while the laptop worked is (mostly) explained by it",
             not [q for q in u53.get("periods") or [] if not q["idle"]] and sum(h[2] for h in u53.get("hours") or []) > 0,
             u53.get("periods"))
        step("S53 the Not tracked page answers, for one account too",
             page("/not-tracked")[0] == 200 and page("/not-tracked/" + id53)[0] == 200)
        if set53 == 200:
            srv.call("/api/v3/settings/budget", {"weekly": None})

        # S54 (2026-11-11) the newest models count, named as Claude names them, whatever plan the account has:
        # Fable 5.2 and Mythos 5.2 (a version no reading has taught yet counts like its nearest relative)
        f54 = Laptop(scratch, "laptop-new-models", srv)
        f54.sign_in("proai")
        units54 = (acct(srv.state(), "proai") or {}).get("weekly", {}).get("tracked_units") or 0.0
        f54.messages(3, model="claude-fable-5-2", at=datetime.now(timezone.utc) - timedelta(minutes=4), session="f1")
        f54.messages(2, model="claude-mythos-5-2", at=datetime.now(timezone.utc) - timedelta(minutes=3), session="f2")
        r54 = f54.ship()
        x54 = acct(srv.state(), "proai") or {}
        ms54 = {m["model"]: m for m in x54.get("models") or []}
        step("S54 Fable 5.2 and Mythos 5.2 messages count toward the account and are named as Claude names them",
             r54.returncode == 0 and "Fable 5.2" in ms54 and "Mythos 5.2" in ms54
             and ms54["Fable 5.2"]["units"] > 0 and ms54["Mythos 5.2"]["units"] > 0
             and ((x54.get("weekly") or {}).get("tracked_units") or 0.0) > units54 + 0.5 * (ms54["Fable 5.2"]["units"] + ms54["Mythos 5.2"]["units"]),
             (r54.stdout[-200:], list(ms54)))

        # S55 (2026-11-12) a laptop switching accounts files one reading under the wrong account
        # (zinc 32% -> 18% -> 33%): it must not start a new week and hide the laptops' use
        l55 = Laptop(scratch, "laptop-switch-reading", srv)
        id55, other55 = "2a2a2a2a-0000-4000-8000-0000000000dd", "2b2b2b2b-0000-4000-8000-0000000000ee"
        with open(os.path.join(l55.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": id55, "emailAddress": "shared55@example.com",
                                        "organizationRateLimitTier": "default_claude_ai"}}, fh)
        l55.run("statusline.py", "--hook", stdin="{}")
        n55 = datetime.now(timezone.utc).replace(microsecond=0)
        l55.messages(6, at=n55 - timedelta(hours=4), session="w1")
        r55 = l55.ship()
        iso55 = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
        own = [{"t": iso55(n55 - timedelta(hours=h)), "account_id": id55, "five_hour": 8.0, "seven_day": p}
               for h, p in ((5, 10.0), (3, 32.0), (0.5, 34.0))]
        c1 = srv.call("/ingest/plan-usage", {"device_id": "syed-55", "label": "Syed 55", "samples": own}, key=TOKEN, signed_in=False)[0]
        # the switching laptop: one reading under this account, its own account's minutes later
        mixed = [{"t": iso55(n55 - timedelta(hours=2, minutes=55)), "account_id": id55, "five_hour": 78.0, "seven_day": 18.0},
                 {"t": iso55(n55 - timedelta(hours=2, minutes=46)), "account_id": other55, "five_hour": 100.0, "seven_day": 22.0}]
        c2 = srv.call("/ingest/plan-usage", {"device_id": "farley-55", "label": "Farley 55", "samples": mixed}, key=TOKEN, signed_in=False)[0]
        x55 = next((a for a in srv.state()["accounts"] if a["account_id"] == id55), {})
        w55 = x55.get("weekly") or {}
        d55 = next((d for d in w55.get("devices") or [] if d["device_id"] == l55.device_id(srv)), {})
        ws55 = w55.get("window_start")
        step("S55 a reading filed under the wrong account while a laptop switched doesn't start a new week",
             r55.returncode == 0 and c1 == 200 and c2 == 200 and (d55.get("units") or 0) > 0
             and not (ws55 and n55 - timedelta(hours=3) <= datetime.fromisoformat(str(ws55).replace("Z", "+00:00")) <= n55),
             (r55.stdout[-200:], c1, c2, ws55, d55))

        # S56 (2026-11-13) 5-hour windows per laptop: a window that ended is no longer "now", the next
        # message opens a new one; laptops are never above Claude's 5-hour reading of a window; History
        # counts each week's windows
        l56 = Laptop(scratch, "laptop-five-hour", srv)
        id56 = "1c1c1c1c-0000-4000-8000-0000000000ff"
        with open(os.path.join(l56.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": id56, "emailAddress": "five56@example.com",
                                        "organizationRateLimitTier": "default_claude_ai"}}, fh)
        l56.run("statusline.py", "--hook", stdin="{}")
        n56 = datetime.now(timezone.utc).replace(microsecond=0)
        set56 = None
        if not ((srv.state().get("fits") or {}).get("5h") or {}).get("budget"):
            set56 = srv.call("/api/v3/settings/budget", {"weekly": 1000, "five_hour": 100})[0]
        l56.messages(10, at=n56 - timedelta(hours=7), session="f1", spacing=60)          # a window that has ended
        l56.messages(4, at=n56 - timedelta(minutes=30), session="f2", spacing=60)        # the window now
        r56 = l56.ship()
        iso56 = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
        smp56 = [{"t": iso56(n56 - timedelta(hours=6, minutes=40)), "account_id": id56, "five_hour": 2.0, "seven_day": 5.0},
                 {"t": iso56(n56 - timedelta(hours=6, minutes=50)), "account_id": id56, "five_hour": 1.0, "seven_day": 5.0}]
        c56 = srv.call("/ingest/plan-usage", {"device_id": "five-56-app", "label": "Five 56 app", "samples": smp56}, key=TOKEN, signed_in=False)[0]
        st56 = srv.state()
        x56 = next((a for a in st56["accounts"] if a["account_id"] == id56), {})
        rec56 = x56.get("five_recent") or []
        cur56 = [w for w in rec56 if w["current"]]
        old56 = [w for w in rec56 if not w["current"]]
        p56 = lambda v: datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        step("S56 a 5-hour window that ended is no longer now; the next message opened a new one",
             r56.returncode == 0 and c56 == 200 and len(cur56) == 1 and old56
             and p56(cur56[0]["start"]) >= n56 - timedelta(minutes=35) and p56(cur56[0]["end"]) > n56
             and all(p56(w["end"]) <= n56 for w in old56)
             and x56.get("five_now") and x56["five_now"]["end"] == cur56[0]["end"],
             (r56.stdout[-200:], c56, rec56, x56.get("five_now")))
        step("S56 laptops are never above Claude's own 5-hour reading of a window",
             all(sum(w["devices"].values()) <= max(w["account"] or 0, w["reported"] or 0) + 0.5 for w in rec56 if w["account"] is not None)
             and any(w["reported"] is not None for w in old56), rec56)
        code56, h56 = srv.call("/api/v3/history?tz=345")            # (History keeps its numbers 60 s per time zone - quarter hours since v4.67)
        hh56 = next((a for a in (h56 or {}).get("accounts") or [] if a["account_id"] == id56), {})
        # (a new account whose weekly reset isn't known yet has no weeks in History - its 30 days count)
        f56 = ((hh56.get("weeks") or [{}])[-1].get("five") if hh56.get("weeks") else hh56.get("five_month")) or {}
        step("S56 History counts the 5-hour windows and each laptop's (this week, or the 30 days)",
             code56 == 200 and f56.get("windows", 0) >= 2 and l56.device_id(srv) in (f56.get("devices") or {})
             and sum((d.get("five") or {}).get("windows", 0) for d in hh56.get("days") or []) >= 2,
             (code56, f56, [d.get("five") for d in (hh56.get("days") or [])[-2:]]))
        if set56 == 200:
            srv.call("/api/v3/settings/budget", {"weekly": None, "five_hour": None})

        # S57 (2026-11-13) the weekly Fable limit: a real agent's Fable messages and Claude Code's Fable limit
        # notice; a typed Fable %; the admin can hide it
        l57 = Laptop(scratch, "laptop-fable", srv)
        id57 = "0d0d0d0d-0000-4000-8000-000000000057"
        with open(os.path.join(l57.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": id57, "emailAddress": "fable57@example.com",
                                        "organizationRateLimitTier": "default_claude_ai"}}, fh)
        l57.run("statusline.py", "--hook", stdin="{}")
        n57 = datetime.now(timezone.utc).replace(microsecond=0)
        l57.messages(3, model="claude-fable-5-2", at=n57 - timedelta(hours=1), session="fb1")
        l57.messages(2, model="claude-opus-5-5", at=n57 - timedelta(minutes=50), session="fb1")
        rs57 = (n57 + timedelta(days=2)).astimezone(timezone(timedelta(hours=5)))
        l57.limit_notice("You've hit your weekly Fable limit · resets %s %d, %d%s (Asia/Karachi)" % (
            rs57.strftime("%b"), rs57.day, rs57.hour % 12 or 12, "am" if rs57.hour < 12 else "pm"), at=n57 - timedelta(minutes=10), session="fb1")
        r57 = l57.ship()
        f57 = (next((a for a in srv.state()["accounts"] if a["account_id"] == id57), {}) or {}).get("fable") or {}
        d57 = next((d for d in f57.get("devices") or [] if d["device_id"] == l57.device_id(srv)), {})
        step("S57 a real agent's Fable messages and Fable limit notice: Weekly · Fable at 100%, reset known, its laptop's messages",
             r57.returncode == 0 and f57.get("limit") is True and f57.get("account") == 100.0 and f57.get("source") == "notice"
             and f57.get("window_known") is True and d57.get("messages") == 3 and f57.get("messages") == 3,
             (r57.stdout[-200:], f57))
        bad57 = srv.call("/api/v3/readings", {"account_id": id57, "kind": "nope", "percent": 10, "resets_at": iso(n57 + timedelta(days=1))})[0]
        ok57 = srv.call("/api/v3/readings", {"account_id": id57, "kind": "fable", "percent": 60, "resets_at": iso(n57 + timedelta(days=3))})[0]
        step("S57 a Fable % can be typed (and a wrong kind is refused)", bad57 == 400 and ok57 == 200, (bad57, ok57))
        h57 = srv.call("/api/v3/admin/prefs", {"hide_fable": True})[0]
        st57 = srv.state()
        hid57 = (next((a for a in st57["accounts"] if a["account_id"] == id57), {}) or {}).get("fable")
        srv.call("/api/v3/admin/prefs", {"hide_fable": False})
        back57 = (next((a for a in srv.state()["accounts"] if a["account_id"] == id57), {}) or {}).get("fable")
        step("S57 the owner can hide the Fable limit (gone from the data too) and show it again",
             h57 == 200 and hid57 is None and (st57.get("me") or {}).get("fable") is False and back57 is not None, (h57, hid57, back57 is not None))

        # S59 (2026-11-15) the bell: the admin marks notes read or hidden; a note keeps its key
        st59 = srv.state()
        k59 = [x["key"] for x in (st59.get("health") or {}).get("items") or []]
        r59 = srv.call("/api/v3/notices", {"action": "read", "keys": k59[:1]})[0] if k59 else 0
        h59 = srv.call("/api/v3/notices", {"action": "hide", "keys": k59[1:2]})[0] if len(k59) > 1 else 200
        n59 = srv.state().get("notices") or {}
        step("S59 the bell: notes have keys; read / hidden marks are kept",
             k59 and all(k59) and r59 == 200 and h59 == 200 and n59.get(k59[0]) == "read"
             and (len(k59) < 2 or n59.get(k59[1]) == "hidden"),
             (len(k59), r59, h59, n59))
        srv.call("/api/v3/notices", {"action": "unread", "keys": k59[:1]})
        srv.call("/api/v3/notices", {"action": "show", "keys": k59[1:2]})

        # S60 (2026-11-15) everyone on leave: a real laptop's desktop app saw the weekly reset 3 days ago and
        # read 30% two days ago; nobody has worked since - the account stays at 30%, the laptop keeps its week
        l60 = Laptop(scratch, "laptop-on-leave", srv)
        id60, org60 = "6a6a6a6a-0000-4000-8000-000000000060", "org-leave"
        with open(os.path.join(l60.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": id60, "emailAddress": "leave60@example.com",
                                        "organizationRateLimitTier": "default_claude_ai"}}, fh)
        d60 = os.path.join(l60.home, "AppData", "Roaming", "Claude")
        os.makedirs(os.path.join(d60, "claude-code-sessions", id60, org60))
        with open(os.path.join(d60, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": id60}, fh)
        r60 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(days=3)
        ms = lambda t: int(t.timestamp() * 1000)
        smp60 = [{"t": ms(r60 - timedelta(minutes=30)), "org": org60, "u": {"fh": 4, "sd": 55}},
                 {"t": ms(r60 + timedelta(minutes=10)), "org": org60, "u": {"fh": 0, "sd": 0}},
                 {"t": ms(r60 + timedelta(hours=10)), "org": org60, "u": {"fh": 9, "sd": 12}},
                 {"t": ms(r60 + timedelta(hours=24)), "org": org60, "u": {"fh": 6, "sd": 30}}]
        with open(os.path.join(d60, "plan-usage-history.json"), "w") as fh:
            json.dump({"version": 2, "samples": smp60}, fh)
        l60.run("statusline.py", "--hook", stdin="{}")
        for hh in (2, 6, 12, 20):
            l60.messages(3, at=r60 + timedelta(hours=hh), session="lv")
        rr60 = l60.ship()
        w60 = (next((a for a in srv.state()["accounts"] if a["account_id"] == id60), {}) or {}).get("weekly") or {}
        lp60 = next((d.get("percent") for d in w60.get("devices") or [] if d.get("device_id") == l60.device_id(srv)), None)
        step("S60 everyone on leave: the account stays at Claude's 30% and the laptop keeps its week until the reset",
             rr60.returncode == 0 and w60.get("reported") == 30 and (w60.get("account_now_at_least") or 0) >= 30 - 1e-6
             and (lp60 or 0) > 0 and w60.get("window_known") is True
             and (w60.get("window_start") or "").startswith(iso(r60)[:13]),
             (rr60.stdout[-200:], {k: w60.get(k) for k in ("reported", "account_now_at_least", "window_start", "window_known")}, lp60))

        # S66 (2026-11-25, "is the not tracked correct?") the same real laptop's desktop samples have a 14 h gap
        # (12% -> 30%): the Not tracked timeline counts it as "sometime between" instead of dropping it, the week
        # starts at Claude's 0%, and what the timeline leaves unexplained = the account's own "not tracked"
        st66 = srv.state()
        a66 = next((a for a in st66["accounts"] if a["account_id"] == id60), {}) or {}
        u66, w66 = a66.get("untracked") or {}, a66.get("weekly") or {}
        ws66 = datetime.fromisoformat(str(w66.get("window_start", "")).replace("Z", "+00:00")) if w66.get("window_start") else None
        g66 = [g for g in u66.get("gaps") or [] if ws66 and datetime.fromisoformat(g["to"].replace("Z", "+00:00")) > ws66]
        h66 = [h for h in u66.get("hours") or [] if ws66 and h[0] * 3600 >= ws66.timestamp()]
        tl66 = sum(h[1] - h[2] for h in h66) + sum(g["points"] - g["laptops"] for g in g66)
        step("S66 a 14 h gap between Claude's samples is counted (how much, not when), not dropped",
             len(g66) == 1 and g66[0]["points"] == 18.0 and g66[0]["from"].startswith(iso(r60 + timedelta(hours=10))[:13])
             and g66[0]["to"].startswith(iso(r60 + timedelta(hours=24))[:13]), g66)
        step("S66 the timeline's unexplained part = the account's 'not tracked' (week from Claude's 0%)",
             w66.get("not_tracked_percent") is not None and abs(tl66 - w66["not_tracked_percent"]) <= 0.5,
             (round(tl66, 2), w66.get("not_tracked_percent"), len(h66)))
        step("S66 the Not tracked page answers", page("/not-tracked/" + id60)[0] == 200)

        # S68 (2026-12-01) the account card can say which laptop's Claude icon brings a reading: a real agent
        # reports what it sees of the desktop app's record (app, file, latest entry) with the laptop
        d68 = next((d for d in srv.state()["devices"] if d["device_id"] == l60.device_id(srv)), {}) or {}
        g68 = d68.get("desktop") or {}
        step("S68 a real agent reports the desktop app's record (app, file, latest entry) for the card's hint",
             g68.get("app") is True and g68.get("file") is True and bool(g68.get("latest")), {k: g68.get(k) for k in ("app", "file", "latest")})

        # S69 (2026-12-02, indigo: 49% shown all night, Claude's first reading 41%) an account Claude hasn't read
        # this week shows a range: the low end = the laptops' use against a limit 25% bigger, for it and each laptop;
        # an account with a reading keeps one figure
        st69 = srv.state()
        nr69 = [a for a in st69["accounts"] if (a.get("weekly") or {}).get("reported") is None
                and ((a.get("weekly") or {}).get("tracked_percent") or 0) > 0 and not a["weekly"].get("over_limit")]
        rd69 = [a for a in st69["accounts"] if (a.get("weekly") or {}).get("reported") is not None]
        ok69 = bool(nr69) and all(abs(a["weekly"]["range_low"] - min(a["weekly"]["tracked_percent"], 100) / 1.25) < 0.01
                                  and all(d.get("percent") is None or abs(d["percent_low"] - d["percent"] / 1.25) < 0.01
                                          for d in a["weekly"]["devices"]) for a in nr69)
        step("S69 no reading from Claude this week: the account and its laptops are a range (low end 1 / 1.25)", ok69,
             [(a["name"], a["weekly"].get("tracked_percent"), a["weekly"].get("range_low")) for a in nr69])
        step("S69 with a reading from Claude: one figure, no range",
             bool(rd69) and all(a["weekly"].get("range_low") is None for a in rd69), [(a["name"], a["weekly"].get("range_low")) for a in rd69])

        # S70 (2026-12-03, Dawson: his laptop stopped reporting for 42 h while he used another account, and no
        # page tied the two) a real laptop that stops reporting is "silent" and still names the account it was on,
        # which the account card uses ("Not reporting: ... - its use since then isn't counted yet")
        l70 = Laptop(scratch, "Dawson Seventy", srv)
        l70.sign_in("team")
        l70.messages(2, at=datetime.now(timezone.utc) - timedelta(minutes=30), session="d70")
        r70 = l70.ship()
        id70 = l70.device_id(srv)
        c70 = sqlite3.connect(srv.db)
        with c70:
            c70.execute("UPDATE devices SET last_seen=? WHERE device_id=?", (iso(datetime.now(timezone.utc) - timedelta(hours=42)), id70))
        c70.close()
        l60.ship()                                              # any report rebuilds the numbers
        d70 = next((d for d in srv.state()["devices"] if d["device_id"] == id70), {}) or {}
        step("S70 a laptop silent for 42 h is 'silent' and keeps the account it was signed in to (for the card)",
             d70.get("status") == "silent" and d70.get("account_now") == ACCT["team"][0] and bool(d70.get("last_seen")),
             (r70, {k: d70.get(k) for k in ("status", "account_now", "last_seen")}))
        js70 = urllib.request.urlopen(urllib.request.Request(srv.base + "/app/app.js", headers={"Cookie": srv.cookie}), timeout=20).read().decode("utf-8")
        step("S70 the app names silent laptops on account cards and never says 'nobody used it'",
             "Not reporting: " in js70 and "Laptops not reporting now: " in js70 and "nobody used it" not in js70)

        # S71 (2026-12-04 security review) each laptop's own key: a real agent sends it with every report, the server
        # learns it and then refuses a report for that laptop that carries only the shared token (forged); paths
        # never leave the laptop - only folder names are stored
        l70.messages(1, at=datetime.now(timezone.utc) - timedelta(minutes=5), session="d71")
        l70.ship()
        key71 = srv.sql("SELECT secret_hash FROM devices WHERE device_id=?", id70)
        fake71 = urllib.request.Request(srv.base + "/ingest/usage", data=json.dumps({"device_id": id70, "label": "Forged", "events": []}).encode(),
                                        method="POST", headers={"Content-Type": "application/json", "X-Api-Key": TOKEN})
        try:
            code71 = urllib.request.urlopen(fake71, timeout=20).status
        except urllib.error.HTTPError as exc:
            code71 = exc.code
        step("S71 a real agent's own key is learned and a report with the token alone is refused for that laptop",
             bool(key71 and key71[0][0]) and code71 == 403, (bool(key71 and key71[0][0]), code71))
        paths71 = srv.sql("SELECT count(*) FROM usage_events WHERE cwd LIKE '%/%' OR instr(cwd, char(92)) > 0 OR project LIKE '%--%'")
        step("S71 no stored message carries a folder path, only folder names", paths71[0][0] == 0, paths71)

        # S61 a real laptop whose setup name is a person's full name: shown under that name, on its account
        l61 = Laptop(scratch, "Nadine Keller", srv)
        l61.sign_in("team")
        l61.messages(3, at=datetime.now(timezone.utc) - timedelta(minutes=20), session="n61")
        r61 = l61.ship()
        team61 = ACCT["team"][0]
        did61 = l61.device_id(srv)
        d61 = next((d_ for d_ in srv.state()["devices"] if d_["device_id"] == did61), {})
        step("S61 a laptop set up with a person's full name shows under that name, on its account",
             r61.returncode == 0 and d61.get("label") == "Nadine Keller" and team61 in (d61.get("accounts") or {}),
             (r61.stdout[-200:], d61.get("label"), list(d61.get("accounts") or {})))

        # S62 (2026-11-20, security review) a hostile report with the laptops' token: markup, a NaN, an infinity and
        # a 1 MB name are only ever data - nothing of it is stored as sent, the numbers still build, pages carry a
        # Content-Security-Policy, and without the token nothing is accepted
        evil62 = "<img src=x onerror=alert(1)>"
        raw62 = json.dumps({"device_id": "evil-62", "label": "E" * 1000000, "platform": evil62,
                            "desktop": {"app": True, "file": True, "per_day": [evil62, 4], "nope": evil62},
                            "agent": {"version": "3.3.16", "os": evil62 * 50},
                            "events": [{"msg_id": "e62-ok", "ts": iso(datetime.now(timezone.utc) - timedelta(minutes=5)), "usd": 1.0, "model": "claude-opus-5"},
                                       {"msg_id": "e62-nan", "ts": iso(datetime.now(timezone.utc)), "usd": float("nan")},
                                       {"msg_id": "e62-inf", "ts": iso(datetime.now(timezone.utc)), "usd": float("inf")},
                                       {"msg_id": "e62-neg", "ts": iso(datetime.now(timezone.utc)), "usd": -1}]}).encode()
        rq62 = urllib.request.Request(srv.base + "/ingest/usage", data=raw62, method="POST",
                                      headers={"Content-Type": "application/json", "X-Api-Key": TOKEN})
        try:
            o62 = json.loads(urllib.request.urlopen(rq62, timeout=30).read())
        except Exception as exc:
            o62 = {"error": str(exc)}
        st62 = srv.state()
        d62 = next((d for d in st62["devices"] if d["device_id"] == "evil-62"), {})
        step("S62 a hostile report: unusable events refused, names cut, the desktop record numbers only, the numbers still build",
             o62.get("new") == 1 and o62.get("refused") == 3 and len(d62.get("label") or "") == 120
             and (d62.get("desktop") or {}).get("per_day") == [0, 4] and "nope" not in (d62.get("desktop") or {})
             and len((d62.get("agent") or {}).get("os") or "") <= 80
             and srv.sql("SELECT COUNT(*) FROM usage_events WHERE device_id='evil-62'") == [(1,)], (o62, d62.get("desktop")))
        rq62b = urllib.request.Request(srv.base + "/", headers={"Cookie": srv.cookie})
        with urllib.request.urlopen(rq62b, timeout=30) as r62:
            csp62 = r62.headers.get("Content-Security-Policy") or ""
        c62 = [srv.call("/ingest/usage", {"device_id": "evil-62", "events": []}, key=k, signed_in=False)[0] for k in ("wrong", None)]
        step("S62 pages carry a Content-Security-Policy without inline scripts; no token, no report",
             "script-src 'self'" in csp62 and "unsafe-inline" not in csp62.split("script-src", 1)[1].split(";")[0]
             and "frame-ancestors 'none'" in csp62 and c62 == [401, 401], (csp62[:120], c62))
        srv.call("/api/v3/laptops/remove", {"device_id": "evil-62", "removed": True})
        srv.call("/api/v3/laptops/purge", {"device_id": "evil-62"})

        # S63 (2026-11-24) Mythos counts toward the weekly Fable limit, as on cobalt: one laptop sends Fable, the
        # other Mythos and gets Claude Code's real "You've hit your Fable limit" notice. Both count, the Mythos
        # laptop carries most of the limit and is named as the one Claude told; the bell says the limit is
        # reached until the reset, and that note goes with the Fable limit when it's hidden.
        id63 = "0e0e0e0e-0000-4000-8000-000000000063"
        a63, b63 = Laptop(scratch, "laptop-fable-63", srv), Laptop(scratch, "laptop-mythos-63", srv)
        for lap in (a63, b63):
            with open(os.path.join(lap.home, ".claude.json"), "w") as fh:
                json.dump({"oauthAccount": {"accountUuid": id63, "emailAddress": "mythos63@example.com",
                                            "organizationRateLimitTier": "default_claude_max_20x"}}, fh)
            lap.run("statusline.py", "--hook", stdin="{}")
        n63 = datetime.now(timezone.utc).replace(microsecond=0)
        a63.messages(2, model="claude-fable-5-2", at=n63 - timedelta(hours=3), session="f63")
        b63.messages(6, model="claude-mythos-5-2", at=n63 - timedelta(hours=2), session="m63")
        rs63 = (n63 + timedelta(hours=5)).astimezone(timezone(timedelta(hours=5)))
        b63.limit_notice("You've hit your Fable limit · resets %s %d, %d%s (Asia/Karachi). Switch to another model, or manage usage credits" % (
            rs63.strftime("%b"), rs63.day, rs63.hour % 12 or 12, "am" if rs63.hour < 12 else "pm"), at=n63 - timedelta(minutes=20), session="m63")
        b63.messages(1, model="claude-opus-5-5", at=n63 - timedelta(minutes=19), session="m63")
        ra63, rb63 = a63.ship(), b63.ship()
        st63 = srv.state()
        f63 = (next((a for a in st63["accounts"] if a["account_id"] == id63), {}) or {}).get("fable") or {}
        da63, db63 = a63.device_id(srv), b63.device_id(srv)
        dv63 = {d["device_id"]: d for d in f63.get("devices") or []}
        step("S63 Mythos counts toward the Fable limit: both laptops counted, split into Fable and Mythos, at 100%",
             ra63.returncode == 0 and rb63.returncode == 0 and f63.get("limit") is True and f63.get("account") == 100.0
             and (f63.get("messages"), f63.get("fable_messages"), f63.get("mythos_messages")) == (8, 2, 6)
             and (dv63.get(db63) or {}).get("mythos_messages") == 6 and (dv63.get(da63) or {}).get("fable_messages") == 2
             and (dv63.get(db63) or {}).get("percent", 0) > (dv63.get(da63) or {}).get("percent", 0) > 0,
             f63)
        step("S63 the laptop Claude told is named; the Fable week's reset is exact",
             f63.get("hit_by") == [db63] and f63.get("window_known") is True and bool(f63.get("limit_at")), (f63.get("hit_by"), db63, f63.get("end")))
        note63 = [x for x in (st63.get("health") or {}).get("items") or [] if x.get("group") == "fable-limit" and x.get("href") == "/accounts/" + id63]
        step("S63 the bell: 'reached its weekly Fable limit', until the reset, other models still work",
             len(note63) == 1 and "mythos63@example.com reached its weekly Fable limit" in note63[0]["text"]
             and "other models still work" in note63[0]["text"] and note63[0]["level"] == "warn", note63)
        srv.call("/api/v3/admin/prefs", {"hide_fable": True})
        hid63 = [x for x in (srv.state().get("health") or {}).get("items") or [] if x.get("group") == "fable-limit"]
        srv.call("/api/v3/admin/prefs", {"hide_fable": False})
        step("S63 hiding the Fable limit hides its bell note too; the account page answers",
             hid63 == [] and page("/accounts/" + id63)[0] == 200, hid63)

        # S64 (2026-11-25) about a month of Fable weeks. Team: Nadine's laptop sent
        # Mythos 9 days ago and got Claude Code's "You've hit your Fable limit" (that week's reset 8 days ago);
        # another laptop sends Fable this week. Acme used Fable only 16 days ago. Oscar's laptop is on Team but
        # never used Fable or Mythos.
        n64 = datetime.now(timezone.utc).replace(microsecond=0)
        f64 = Laptop(scratch, "laptop-fable-64", srv)
        f64.sign_in("team")
        f64.messages(3, model="claude-fable-5-2", at=n64 - timedelta(hours=2), session="f64")
        l61.messages(4, model="claude-mythos-5-2", at=n64 - timedelta(days=9, hours=2), session="m64")
        rs64 = (n64 - timedelta(days=8)).astimezone(timezone(timedelta(hours=5)))
        l61.limit_notice("You've hit your Fable limit · resets %s %d, %d%s (Asia/Karachi). Switch to another model, or manage usage credits" % (
            rs64.strftime("%b"), rs64.day, rs64.hour % 12 or 12, "am" if rs64.hour < 12 else "pm"), at=n64 - timedelta(days=9), session="m64")
        a45.messages(2, model="claude-fable-5-1", at=n64 - timedelta(days=16), session="a64")
        o64 = Laptop(scratch, "Oscar Alan", srv)
        o64.sign_in("team")
        o64.messages(2, at=n64 - timedelta(hours=1), session="o64")
        rr64 = [x.ship().returncode for x in (f64, l61, a45, o64)]
        df64, dn64, do64 = f64.device_id(srv), l61.device_id(srv), o64.device_id(srv)
        st64 = srv.state()
        team64 = next((a for a in st64["accounts"] if a["account_id"] == team61), {}) or {}
        acme64 = acct(st64, "acme") or {}
        tw64, aw64 = team64.get("fable_weeks") or [], acme64.get("fable_weeks") or []
        hit64 = [w for w in tw64 if w.get("limit")]
        step("S64 five Fable weeks: an earlier week's limit reached, the laptop Claude told named; this week's Fable on another laptop",
             rr64 == [0, 0, 0, 0] and len(tw64) == 5 and tw64[-1].get("current") is True and len(hit64) == 1 and not hit64[0].get("current")
             and hit64[0].get("hit_by") == [dn64] and hit64[0].get("account") == 100.0
             and [d["device_id"] for d in hit64[0].get("devices") or []] == [dn64]
             and (hit64[0]["devices"][0].get("mythos_messages"), hit64[0]["devices"][0].get("percent")) == (4, 100.0)
             and [d["device_id"] for d in (team64.get("fable") or {}).get("devices") or []] == [df64]
             and (team64.get("fable") or {}).get("limit") is False,
             (rr64, [(w.get("start"), w.get("used"), w.get("limit"), w.get("hit_by")) for w in tw64]))
        step("S64 the weeks follow on from each other, cut at the Fable reset Claude gave",
             all(tw64[k]["end"] == tw64[k + 1]["start"] for k in range(len(tw64) - 1)) and hit64 and tw64[0].get("window_known") is True
             and str(hit64[0].get("end", ""))[:13] == rs64.astimezone(timezone.utc).strftime("%Y-%m-%dT%H"),
             [(w.get("start"), w.get("end")) for w in tw64])
        step("S64 an account that used Fable only weeks ago: no Fable this week, but its weeks are there",
             acme64.get("fable") is None and len(aw64) == 5 and sum(1 for w in aw64 if w.get("used")) == 1
             and not any(w.get("reported") is not None for w in aw64), [(w.get("start"), w.get("messages")) for w in aw64])
        h64 = srv.call("/api/v3/history")[1] or {}
        hfw = {a["account_id"]: a.get("fable_weeks") for a in h64.get("accounts") or []}
        step("S64 History has the same Fable weeks as the other pages",
             hfw.get(team61) == tw64 and hfw.get(ACCT["acme"][0]) == aw64, (bool(hfw.get(team61)), bool(hfw.get(ACCT["acme"][0]))))
        srv.call("/api/v3/admin/prefs", {"hide_fable": True})
        sh64, hh64 = srv.state(), srv.call("/api/v3/history")[1] or {}
        srv.call("/api/v3/admin/prefs", {"hide_fable": False})
        step("S64 Fable hidden: no Fable weeks in the data or History",
             all(a.get("fable_weeks") is None and a.get("fable") is None for a in (sh64.get("accounts") or []) + (hh64.get("accounts") or [])))
        pg64 = [page(x)[0] for x in ("/", "/history", "/accounts/" + team61, "/laptops/" + dn64, "/my", "/accounts", "/laptops")]
        step("S64 every page answers with the Fable weeks", pg64 == [200] * 7, pg64)

        # S65 (2026-11-25) two computers set up with the same name (Alina Amory: an old one still switched on and a new
        # one): every page tells them apart by the computer, Health notes the old one; renaming one in the app, or
        # from the laptop, and removing one all change the names by themselves
        n65 = datetime.now(timezone.utc).replace(microsecond=0)
        t65a, t65b = Laptop(scratch, "twin-65-old", srv), Laptop(scratch, "twin-65-new", srv)
        for lap in (t65a, t65b):
            with open(os.path.join(lap.agent, "config.json"), "w") as fh:
                json.dump({"server": srv.base, "token": TOKEN, "label": "Sara Malik"}, fh)
            lap.sign_in("team")
        t65a.messages(3, at=n65 - timedelta(days=10), session="o65")
        ra65 = t65a.ship()
        ida65 = (srv.sql("SELECT device_id FROM devices WHERE label='Sara Malik'") or [[None]])[0][0]
        t65b.messages(3, at=n65 - timedelta(hours=1), session="n65")
        rb65 = t65b.ship()
        idb65 = next((r[0] for r in srv.sql("SELECT device_id FROM devices WHERE label='Sara Malik'") if r[0] != ida65), None)
        def lab65():
            st_ = srv.state()
            dv = {d["device_id"]: d for d in st_.get("devices") or []}
            return st_, (dv.get(ida65) or {}), (dv.get(idb65) or {})
        st65, a65, b65 = lab65()
        step("S65 two laptops set up with the same name: each shows its computer, the name itself kept apart",
             ra65.returncode == 0 and rb65.returncode == 0 and ida65 and idb65 and a65.get("label") != b65.get("label")
             and str(a65.get("label", "")).startswith("Sara Malik · ") and str(b65.get("label", "")).startswith("Sara Malik · ")
             and a65.get("name") == b65.get("name") == "Sara Malik" and a65.get("twin") is True and b65.get("twin") is True,
             (a65.get("label"), b65.get("label")))
        note65 = [x for x in (st65.get("health") or {}).get("items") or [] if x.get("group") == "old-twin"]
        step("S65 Health: the old one still switched on, no Claude Code message for 10 days, while the other works",
             len(note65) == 1 and note65[0]["href"] == "/laptops/" + ida65 and "for 10 days" in note65[0]["text"]
             and b65.get("label", "?") in note65[0]["text"] and note65[0]["level"] == "info", note65)
        for _i in range(15):                 # History is cached a minute
            hn65 = (srv.call("/api/v3/history")[1] or {}).get("devices") or {}
            if hn65.get(ida65) and hn65.get(idb65):
                break
            time.sleep(5)
        step("S65 History names them like every other page",
             hn65.get(ida65) == a65.get("label") and hn65.get(idb65) == b65.get("label"), (hn65.get(ida65), hn65.get(idb65)))
        cr65 = srv.call("/api/v3/laptops/update", {"device_id": ida65, "label": "Sara Malik (old PC)"})[0]
        st65, a65, b65 = lab65()
        gone65 = [x for x in (st65.get("health") or {}).get("items") or [] if x.get("group") == "old-twin"]
        step("S65 renamed in the app: the names differ, no computer added, the Health note gone",
             cr65 == 200 and a65.get("label") == "Sara Malik (old PC)" and b65.get("label") == "Sara Malik"
             and not a65.get("twin") and not b65.get("twin") and gone65 == [], (cr65, a65.get("label"), b65.get("label")))
        with open(os.path.join(t65b.agent, "config.json"), "w") as fh:
            json.dump({"server": srv.base, "token": TOKEN, "label": "Sara Malik (old PC)"}, fh)
        rr65 = t65b.ship()
        st65, a65, b65 = lab65()
        step("S65 renamed from the laptop (the setup's name) to the same name: told apart again by the computer",
             rr65.returncode == 0 and b65.get("name") == "Sara Malik (old PC)" and a65.get("twin") is True and b65.get("twin") is True
             and a65.get("label") != b65.get("label"), (a65.get("label"), b65.get("label")))
        cx65 = srv.call("/api/v3/laptops/remove", {"device_id": ida65, "removed": True})[0]
        st65, a65, b65 = lab65()
        step("S65 one removed: the other shows its name alone", cx65 == 200 and not a65 and b65.get("label") == "Sara Malik (old PC)"
             and not b65.get("twin"), (cx65, b65.get("label")))
        srv.call("/api/v3/laptops/remove", {"device_id": ida65, "removed": False})
        pg65 = [page(x)[0] for x in ("/", "/laptops", "/laptops/" + ida65, "/laptops/" + idb65, "/accounts/" + ACCT["team"][0], "/history")]
        step("S65 the pages answer", pg65 == [200] * 6, pg65)

        # S67 (2026-11-26, "not tracked goes way above even when all the members are monitored") the plans' weekly
        # sizes are 1 : 5 : 6.5 (Max 5x Pro, measured again), and with the budget per account now: across every
        # account the real agents built here, no account's laptops show more than Claude's own reading
        st67 = srv.state()
        m67 = ((st67.get("fits") or {}).get("weekly") or {}).get("mult") or {}
        step("S67 the plans' weekly sizes: Pro 1, Max 5, Ultra 6.5", m67 == {"pro": 1.0, "max5": 5.0, "max20": 6.5}, m67)
        # an account whose own laptop is more "efficient" than the shared budget says (a real agent, the desktop
        # app's samples): it gets its own budget so its laptop stays within Claude's reading - and nobody else's
        # budget moves (before 2026-11-26 one account's floor set every account's)
        l67 = Laptop(scratch, "laptop-floor-67", srv)
        id67, org67 = "6b6b6b6b-0000-4000-8000-000000000067", "org-floor"
        with open(os.path.join(l67.home, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"accountUuid": id67, "emailAddress": "floor67@example.com",
                                        "organizationRateLimitTier": "default_claude_ai"}}, fh)
        d67 = os.path.join(l67.home, "AppData", "Roaming", "Claude")
        os.makedirs(os.path.join(d67, "claude-code-sessions", id67, org67))
        with open(os.path.join(d67, "config.json"), "w") as fh:
            json.dump({"lastKnownAccountUuid": id67}, fh)
        l67.run("statusline.py", "--hook", stdin="{}")
        n67 = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        rs67 = n67.replace(minute=0) - timedelta(hours=2)    # the week reset 2 h ago
        # the agent has been running since before the reset: its account log says so (else the messages
        # below would be "account guessed" - never part of any budget, by design)
        lg67 = os.path.join(l67.agent, "state", "account_log.jsonl")
        with open(lg67, encoding="utf-8") as fh:
            rows67 = [dict(json.loads(x), at=iso(rs67 - timedelta(minutes=5))) for x in fh if x.strip()]
        with open(lg67, "w", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(x) + "\n" for x in rows67))
        r0_67 = l67.ship()                                   # installed now
        l67.messages(8, at=n67 - timedelta(minutes=50), session="f67", spacing=4.0)
        l67.ship()
        st67a = srv.state()
        b67 = ((st67a.get("fits") or {}).get("weekly") or {}).get("budget")
        others67 = {a["account_id"]: (a.get("weekly") or {}).get("budget") for a in st67a.get("accounts") or [] if a["account_id"] != id67}
        u67 = ((next((a for a in st67a["accounts"] if a["account_id"] == id67), {}) or {}).get("weekly") or {}).get("tracked_units") or 0.0
        p67 = max(3, int(0.4 * 100.0 * u67 / b67)) if b67 else 3        # Claude says well under what the shared budget gives it
        ms = lambda t_: int(t_.timestamp() * 1000)
        with open(os.path.join(d67, "plan-usage-history.json"), "w") as fh:
            json.dump({"version": 2, "samples": [{"t": ms(rs67 - timedelta(minutes=30)), "org": org67, "u": {"fh": 9, "sd": 61}},
                                                 {"t": ms(rs67 + timedelta(minutes=10)), "org": org67, "u": {"fh": 0, "sd": 0}},
                                                 {"t": ms(n67 - timedelta(minutes=1)), "org": org67, "u": {"fh": 9, "sd": p67}}]}, fh)
        l67.run("statusline.py", "--hook", stdin="{}")
        rr67 = l67.ship()
        st67b = srv.state()
        w67 = (next((a for a in st67b["accounts"] if a["account_id"] == id67), {}) or {}).get("weekly") or {}
        conf67 = ((st67b.get("fits") or {}).get("weekly") or {}).get("confidence")
        step("S67 an account more efficient than the shared budget: its laptop stays within Claude's reading "
             "(a small whole-number reading keeps its rounding allowance: 4% can be 4.49%)",
             r0_67.returncode == 0 and rr67.returncode == 0 and b67 and u67 > 0 and w67.get("reported") == p67
             and (w67.get("tracked_percent") or 99) <= p67 + 0.5 + 1e-6 and not w67.get("over_explained")
             and abs((w67.get("budget") or 0) - 100.0 * u67 / (p67 + 0.5)) <= 0.02 * (w67.get("budget") or 1),
             (b67, round(u67, 2), p67, conf67, {k: w67.get(k) for k in ("reported", "budget", "budget_own", "tracked_percent")}))
        b67b = ((st67b.get("fits") or {}).get("weekly") or {}).get("budget")
        # with little evidence (few accounts with enough steps, as on this test server) the engine falls back to
        # the floors: one account's reading then proves the plan's budget for every account of that plan - but
        # never more than it proves; with enough accounts (live: 9) one account can't move it (test_pooled_budget)
        step("S67 the plan's budget moves at most to what this account's reading proves",
             b67b is not None and b67b <= max(b67, 100.0 * u67 / (p67 + 0.5)) + 1e-6, (b67, b67b, conf67))

        # S47 (2026-11-04) Claude Code's "You've hit your weekly limit" notice: the account is at
        # exactly 100% with its exact reset; a reset an admin sets must fit what the readings allow
        n47 = Laptop(scratch, "laptop-notice", srv)
        n47.sign_in("limit")
        hit = datetime.now(timezone.utc) - timedelta(minutes=10)
        rs = (hit + timedelta(days=2)).astimezone(timezone(timedelta(hours=5)))
        n47.messages(3, at=hit - timedelta(minutes=30), session="n1")
        n47.limit_notice("You've hit your weekly limit · resets %s %d, %d%s (Asia/Karachi)" % (
            rs.strftime("%b"), rs.day, rs.hour % 12 or 12, "am" if rs.hour < 12 else "pm"), at=hit, session="n1")
        r = n47.ship()
        x = acct(srv.state(), "limit") or {}
        w = x.get("weekly") or {}
        step("S47 a laptop's 'limit reached' notice makes the account exactly 100%, limit reached",
             r.returncode == 0 and w.get("over_limit") is True and w.get("account_now_at_least") == 100.0,
             (w.get("over_limit"), w.get("account_now_at_least"), w.get("reported"), w.get("readings"), w.get("window_start"),
              [d for d in srv.state().get("doubtful") or [] if d.get("account_id") == ACCT["limit"][0]][:3]))
        step("S47 ...and gives its week's exact reset", w.get("window_known") and str(w.get("resets_at") or "").startswith(rs.astimezone(timezone.utc).strftime("%Y-%m-%d")),
             w.get("resets_at"))
        far = (datetime.now(timezone.utc) + timedelta(days=1, hours=3)).isoformat()
        code_far = srv.call("/api/v3/accounts/update", {"account_id": ACCT["limit"][0], "weekly_reset": far})[0]
        step("S47 a reset that contradicts Claude's own readings is refused", code_far == 400, code_far)
        code_ok = srv.call("/api/v3/accounts/update", {"account_id": ACCT["limit"][0], "weekly_reset": str(w.get("resets_at"))})[0]
        x = acct(srv.state(), "limit") or {}
        step("S47 a reset that fits them is kept, with who set it", code_ok == 200 and (x.get("weekly_reset_set") or {}).get("by") == "admin",
             (code_ok, x.get("weekly_reset_set")))
        srv.call("/api/v3/accounts/update", {"account_id": ACCT["limit"][0], "weekly_reset": None})

        # S72 (v4.67, 2026-12-04, indigo 98% -> 60%) a laptop moves from account A (98%) to account B; the desktop
        # app's next reading - B's 60% - arrives filed under A, and nobody uses A after that. A keeps its own last
        # reading (98%) and its week; it does not turn into a made-up new week at 60%. Through the real server:
        # the laptop's messages (desktop app, account known from its log) and readings come in by HTTP.
        def post72(path, body):
            req = urllib.request.Request(srv.base + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "X-Api-Key": TOKEN,
                                                  "X-Device-Secret": "s72-" + "k" * 40})
            try:
                return urllib.request.urlopen(req, timeout=30).status
            except urllib.error.HTTPError as exc:
                return exc.code
        now72 = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        a72 = {"id": "72a72a72-0000-4000-8000-0000000000aa", "email": "left@example.com", "name": "Left", "plan": "default_claude_ai"}
        b72 = {"id": "72b72b72-0000-4000-8000-0000000000bb", "email": "moved@example.com", "name": "Moved", "plan": "default_claude_ai"}
        ev72 = lambda acct, mins: [{"msg_id": "s72-%s-%d" % (acct["id"][:4], m), "ts": iso(now72 + timedelta(minutes=m)), "model": "claude-opus-5-5",
                                    "input_tokens": 10, "output_tokens": 50, "usd": 0.2, "weighted": 0.2, "account_id": acct["id"],
                                    "entrypoint": "claude-desktop", "acct_src": "log"} for m in mins]
        codes72 = [post72("/ingest/usage", {"device_id": "s72-laptop-0000aaaa", "label": "Switcher 72", "account": a72,
                                            "events": ev72(a72, (-300, -240, -200, -120, -80))}),
                   post72("/ingest/usage", {"device_id": "s72-laptop-0000aaaa", "label": "Switcher 72", "account": b72,
                                            "events": ev72(b72, (-20, -15, -10, -5))}),
                   post72("/ingest/plan-usage", {"device_id": "s72-laptop-0000aaaa", "samples": [
                       {"t": iso(now72 - timedelta(hours=31)), "account_id": a72["id"], "five_hour": 50, "seven_day": 70},
                       {"t": iso(now72 - timedelta(hours=29)), "account_id": a72["id"], "five_hour": 1, "seven_day": 1},    # its real reset
                       {"t": iso(now72 - timedelta(minutes=300)), "account_id": a72["id"], "five_hour": 5, "seven_day": 94},
                       {"t": iso(now72 - timedelta(minutes=90)), "account_id": a72["id"], "five_hour": 0, "seven_day": 98},
                       {"t": iso(now72 - timedelta(minutes=23)), "account_id": a72["id"], "five_hour": 15, "seven_day": 60}]})]
        x72 = next((a for a in srv.state()["accounts"] if a["account_id"] == a72["id"]), {}) or {}
        w72 = x72.get("weekly") or {}
        step("S72 the reading of an account a laptop just left stays its own (98%), not the next account's 60% as a new week",
             codes72 == [200, 200, 200] and w72.get("reported") == 98.0 and w72.get("window_known") is not False,
             (codes72, w72.get("reported"), w72.get("reported_at"), w72.get("window_start")))

        # S73 (v4.68, 2026-12-07, cobalt 97% -> 33%) a weekly reset someone redeemed (Claude's reset option): the week
        # goes back to 0% and keeps its reset time. Claude's own next reading (one is enough) restarts the account
        # from there; the week still ends at the same time; its laptops count from the reset, never above the account
        a73 = {"id": "73a73a73-0000-4000-8000-0000000000cc", "email": "redeem@example.com", "name": "Redeem", "plan": "default_claude_ai"}
        n73 = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        def post73(path, body):
            req = urllib.request.Request(srv.base + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "X-Api-Key": TOKEN,
                                                  "X-Device-Secret": "s73-" + "k" * 40})
            try:
                return urllib.request.urlopen(req, timeout=30).status
            except urllib.error.HTTPError as exc:
                return exc.code
        ev73 = lambda mins: [{"msg_id": "s73-%d" % m, "ts": iso(n73 + timedelta(minutes=m)), "model": "claude-opus-5-5", "input_tokens": 10,
                              "output_tokens": 50, "usd": 2.0, "weighted": 2.0, "account_id": a73["id"], "entrypoint": "claude-desktop",
                              "acct_src": "log"} for m in mins]
        smp73 = lambda pairs: [{"t": iso(n73 - timedelta(minutes=m)), "account_id": a73["id"], "five_hour": 5, "seven_day": p} for m, p in pairs]
        c73 = [post73("/ingest/usage", {"device_id": "s73-laptop-0000cccc", "label": "Redeemer 73", "account": a73,
                                        "events": ev73((-1500, -1000, -400, -200, -100, -30))}),
               post73("/ingest/plan-usage", {"device_id": "s73-laptop-0000cccc", "samples": smp73(
                   ((31 * 60, 70), (29 * 60, 1), (20 * 60, 40), (3 * 60, 97)))})]
        w73a = (next((a for a in srv.state()["accounts"] if a["account_id"] == a73["id"]), {}) or {}).get("weekly") or {}
        c73.append(post73("/ingest/plan-usage", {"device_id": "s73-laptop-0000cccc", "samples": smp73(((10, 12),))}))
        w73 = (next((a for a in srv.state()["accounts"] if a["account_id"] == a73["id"]), {}) or {}).get("weekly") or {}
        step("S73 a redeemed weekly reset: the account starts again from Claude's next reading (12%), not the 97% before it",
             c73 == [200, 200, 200] and w73a.get("reported") == 97.0 and w73.get("reported") == 12.0 and w73.get("early_reset")
             and w73.get("early_from") == 97.0, (c73, w73a.get("reported"), w73.get("reported"), w73.get("early_reset"), w73.get("early_from")))
        step("S73 the week keeps its reset time after a redeemed reset",
             bool(w73a.get("resets_at")) and w73.get("resets_at") == w73a.get("resets_at"), (w73a.get("resets_at"), w73.get("resets_at")))
        p73 = lambda v: datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        step("S73 its laptops count from the reset (after the 97% reading) and never above the account",
             w73.get("window_start") and n73 - timedelta(hours=3, minutes=1) <= p73(w73["window_start"]) <= n73
             and sum(d.get("percent") or 0 for d in w73.get("devices") or []) <= (w73.get("account_now_at_least") or 0) + 0.5,
             (w73.get("window_start"), [d.get("percent") for d in w73.get("devices") or []], w73.get("account_now_at_least")))

        # S74 (v4.70, the admin: "after naming, the name doesn't change, I have to refresh the page" / "while correcting the
        # plan to MAX, I have to click 3-5 times") a rename is in the very next state - no rebuild (17-20 s on the live data)
        # first - and a picked plan is in the reload after it
        import time as _t74
        srv.state()                                               # numbers built and cached
        t74 = _t74.time()
        c74 = srv.call("/api/v3/accounts/update", {"account_id": a73["id"], "name": "renamed74@example.com"})[0]
        s74 = srv.state()
        dt74 = _t74.time() - t74
        n74 = next((a.get("name") for a in s74["accounts"] if a["account_id"] == a73["id"]), None)
        step("S74 a rename is in the very next state, without waiting for a rebuild", c74 == 200 and n74 == "renamed74@example.com",
             (c74, n74, round(dt74, 2)))
        c74b = srv.call("/api/v3/accounts/update", {"account_id": a73["id"], "tier_override": "max5"})[0]
        x74 = next((a for a in srv.state()["accounts"] if a["account_id"] == a73["id"]), {}) or {}
        step("S74 a picked plan is in the next state (one click)", c74b == 200 and x74.get("tier_override") == "max5",
             (c74b, x74.get("tier"), x74.get("tier_source"), x74.get("tier_override")))
        srv.call("/api/v3/accounts/update", {"account_id": a73["id"], "tier_override": None})
        d74 = l70.device_id(srv)
        c74c = srv.call("/api/v3/laptops/update", {"device_id": d74, "label": "Renamed Laptop 74"})[0]
        y74 = next((d for d in srv.state()["devices"] if d["device_id"] == d74), {}) or {}
        step("S74 a laptop rename is in the very next state", c74c == 200 and y74.get("name") == "Renamed Laptop 74", (c74c, y74.get("name")))

        # S75 (v4.71, the admin 2026-12-07: a new account Alan signed in to) an account seen only through the desktop app: the laptop knows
        # its id but not its email (only Claude's sign-in data holds it - never read) - it counts as Pro (assumed) and
        # asks for a name; the admin's rename sticks while the laptop keeps reporting without an email; an email from
        # Claude Code later wins
        a75 = {"id": "75a75a75-0000-4000-8000-0000000000dd"}
        def post75(body):
            req = urllib.request.Request(srv.base + "/ingest/usage", data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "X-Api-Key": TOKEN,
                                                  "X-Device-Secret": "s75-" + "k" * 40})
            try:
                return urllib.request.urlopen(req, timeout=30).status
            except urllib.error.HTTPError as exc:
                return exc.code
        ev75 = lambda tag: [{"msg_id": "s75-%s-%d" % (tag, m), "ts": iso(datetime.now(timezone.utc) - timedelta(minutes=m)), "model": "claude-opus-5-5",
                             "input_tokens": 5, "output_tokens": 20, "usd": 0.1, "weighted": 0.1, "account_id": a75["id"],
                             "entrypoint": "claude-desktop", "acct_src": "session"} for m in (30, 20)]
        c75 = [post75({"device_id": "s75-laptop-0000dddd", "label": "Desktop Only 75", "account": a75, "events": ev75("a")})]
        x75 = next((a for a in srv.state()["accounts"] if a["account_id"] == a75["id"]), {}) or {}
        step("S75 an account known only by its id (desktop app): named by its id, counts as Pro (assumed)",
             c75 == [200] and not x75.get("named") and (x75.get("tier"), x75.get("tier_source")) == ("pro", "assumed"),
             (c75, x75.get("name"), x75.get("named"), x75.get("tier"), x75.get("tier_source")))
        c75.append(srv.call("/api/v3/accounts/update", {"account_id": a75["id"], "name": "desk75@example.com"})[0])
        c75.append(post75({"device_id": "s75-laptop-0000dddd", "label": "Desktop Only 75", "account": a75, "events": ev75("b")}))
        y75 = next((a for a in srv.state()["accounts"] if a["account_id"] == a75["id"]), {}) or {}
        step("S75 the admin's name sticks while the laptop keeps reporting without an email",
             c75[1:] == [200, 200] and y75.get("name") == "desk75@example.com" and y75.get("named"), (c75, y75.get("name")))
        c75.append(post75({"device_id": "s75-laptop-0000dddd", "label": "Desktop Only 75", "events": [],
                           "account": dict(a75, email="real75@example.com", plan="default_claude_max_5x")}))
        z75 = next((a for a in srv.state()["accounts"] if a["account_id"] == a75["id"]), {}) or {}
        step("S75 an email and plan from Claude Code later win (the assumed plan goes away)",
             c75[-1] == 200 and z75.get("name") == "real75@example.com" and (z75.get("tier"), z75.get("tier_source")) == ("max5", "reported"),
             (c75[-1], z75.get("name"), z75.get("tier"), z75.get("tier_source")))

        # S29 the new pages answer
        step("S29 Health page answers", page("/health")[0] == 200)

        # S20 nothing outside the scratch folders was touched
        after = os.path.getmtime(real_settings) if os.path.exists(real_settings) else None
        step("S20 real ~/.claude/settings.json untouched", before == after, (before, after, real_settings))
    finally:
        srv.stop()
        if keep:
            print("kept", scratch)
        else:
            shutil.rmtree(scratch, ignore_errors=True)

    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n%d/%d checks passed" % (passed, len(RESULTS)))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
