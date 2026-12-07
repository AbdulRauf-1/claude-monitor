r"""Central ingest + dashboard. Standard library only.

    python server\app.py --port 8787 --token mysecret

Endpoints
    POST /ingest/usage    {device_id, label, platform, events:[...]}
    POST /ingest/limits   {device_id, captured_at, plan, windows:[...]}
    GET  /api/overview    KPIs, per-day, per-model, per-project, per-device
    GET  /api/window      current window + per-device attribution + residual
    GET  /api/calibration raw calibration fits
    GET  /                dashboard
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import auth  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import history  # noqa: E402
import fable  # noqa: E402
import ingest  # noqa: E402
import orgs  # noqa: E402
import planusage  # noqa: E402
import store  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = os.environ.get("CUM_TOKEN")
# Where release.py publishes the agent: manifest.json + claude-usage-agent.zip.
RELEASE_DIR = os.environ.get("CUM_RELEASE_DIR") or os.path.join(os.path.dirname(db.DB_PATH), "agent-release")


def _tzinfo(offset_minutes):
    return timezone(timedelta(minutes=offset_minutes))


def _project_name(project, cwd):
    """Readable project name: the working directory's last component.

    Claude Code names transcript folders after the full path with separators
    replaced ("C--Users-you-Downloads-PMS-main"), which is unreadable; the cwd
    recorded on each message is the real path.
    """
    if cwd:
        name = cwd.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if name:
            return name
    return project or "—"


def overview(conn, tz_offset=0, days=14, device=None, account=None):
    """Dashboard payload.

    `device` / `account` narrow the consumption breakdowns (per-day,
    per-model, per-project, totals). They deliberately do NOT narrow
    `devices` or `accounts`: the roster is the comparison, and plan limits
    are per-account facts that a filter cannot change.

    `account` is an account id, or "none" for devices whose agent has not
    reported one yet.
    """
    tz = _tzinfo(tz_offset)
    now = datetime.now(timezone.utc)
    out = {"generated_at": db.iso(now), "tz_offset_minutes": tz_offset,
           "days": days, "filter_device": device, "filter_account": account}

    # Appended to every breakdown query so a filter cannot be applied in one
    # place and forgotten in another.
    scope_sql, scope_arg = "", []
    if device:
        scope_sql += " AND device_id = ?"
        scope_arg.append(device)
    if account == "none":
        scope_sql += " AND account_id IS NULL"
    elif account:
        scope_sql += " AND account_id = ?"
        scope_arg.append(account)
    # Synthetic rows are client-side placeholders with no real tokens.
    real = " AND COALESCE(model,'') != '<synthetic>'"

    # --- per local day, overall and per device -----------------------------
    since = db.iso(now - timedelta(days=days))
    rows = conn.execute(
        "SELECT ts, device_id, raw_total, weighted, usd, input_tokens, cache_write,"
        " output_tokens, cache_read FROM usage_events WHERE ts >= ?" + scope_sql + real
        + " ORDER BY ts",
        [since] + scope_arg,
    ).fetchall()

    per_day, per_day_device = {}, {}
    for r in rows:
        d = db.parse(r["ts"]).astimezone(tz).strftime("%Y-%m-%d")
        fresh = r["input_tokens"] + r["cache_write"] + r["output_tokens"]
        slot = per_day.setdefault(d, {"date": d, "messages": 0, "raw": 0, "fresh": 0,
                                      "cache_read": 0, "weighted": 0.0, "usd": 0.0})
        slot["messages"] += 1
        slot["raw"] += r["raw_total"]
        slot["fresh"] += fresh
        slot["cache_read"] += r["cache_read"]
        slot["weighted"] += r["weighted"]
        slot["usd"] += r["usd"]
        dev = per_day_device.setdefault(d, {}).setdefault(
            r["device_id"], {"messages": 0, "fresh": 0, "weighted": 0.0, "usd": 0.0})
        dev["messages"] += 1
        dev["fresh"] += fresh
        dev["weighted"] += r["weighted"]
        dev["usd"] += r["usd"]
    out["per_day"] = [per_day[k] for k in sorted(per_day)]
    out["per_day_device"] = {k: per_day_device[k] for k in sorted(per_day_device)}

    # --- totals for the useful spans --------------------------------------
    today_start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    spans = {
        "today": (today_start, None),
        "yesterday": (today_start - timedelta(days=1), today_start),
        "last_7d": (now - timedelta(days=7), None),
        "last_30d": (now - timedelta(days=30), None),
        "all": (None, None),
    }
    out["totals"] = {}
    for name, (start, end) in spans.items():
        q = """SELECT COUNT(*) msgs, COALESCE(SUM(raw_total),0) raw,
                      COALESCE(SUM(weighted),0) weighted, COALESCE(SUM(usd),0) usd,
                      COALESCE(SUM(input_tokens),0) inp, COALESCE(SUM(cache_write),0) cw,
                      COALESCE(SUM(cache_read),0) cr, COALESCE(SUM(output_tokens),0) outp,
                      COALESCE(SUM(thinking_tokens),0) think
                 FROM usage_events WHERE 1=1""" + real
        args = []
        if start is not None:
            q += " AND ts >= ?"
            args.append(db.iso(start))
        if end is not None:
            q += " AND ts < ?"
            args.append(db.iso(end))
        r = dict(conn.execute(q + scope_sql, args + scope_arg).fetchone())
        r["fresh"] = r["inp"] + r["cw"] + r["outp"]
        out["totals"][name] = r

    # --- breakdowns over the selected range --------------------------------
    out["per_model"] = [dict(r) for r in conn.execute(
        "SELECT model, COUNT(*) msgs, SUM(raw_total) raw, SUM(weighted) weighted,"
        " SUM(usd) usd, SUM(input_tokens + cache_write + output_tokens) fresh,"
        " SUM(output_tokens) outp, SUM(thinking_tokens) think"
        " FROM usage_events WHERE ts >= ?" + scope_sql + real
        + " GROUP BY model ORDER BY weighted DESC",
        [since] + scope_arg,
    ).fetchall()]

    projects = []
    for r in conn.execute(
        "SELECT project, MAX(cwd) cwd, COUNT(*) msgs, SUM(raw_total) raw, SUM(weighted) weighted,"
        " SUM(usd) usd, SUM(input_tokens + cache_write + output_tokens) fresh,"
        " COUNT(DISTINCT device_id) devices, MAX(ts) last_used"
        " FROM usage_events WHERE ts >= ?" + scope_sql + real
        + " GROUP BY project ORDER BY weighted DESC LIMIT 25",
        [since] + scope_arg,
    ).fetchall():
        p = dict(r)
        p["name"] = _project_name(p["project"], p.pop("cwd"))
        projects.append(p)
    out["per_project"] = projects

    # --- roster: every device, unfiltered ---------------------------------
    week_ago = db.iso(now - timedelta(days=7))
    out["devices"] = [dict(r) for r in conn.execute(
        """SELECT d.device_id, COALESCE(d.label,d.device_id) label, d.platform,
                  d.first_seen, d.last_seen, d.account_id, a.email account_email,
                  d.capture_at, d.capture_limits, d.agent_version, d.agent_os, d.agent_python, d.agent_error,
                  COALESCE(SUM(u.raw_total),0) raw, COALESCE(SUM(u.weighted),0) weighted,
                  COALESCE(SUM(u.usd),0) usd, COUNT(u.msg_id) msgs,
                  COALESCE(SUM(CASE WHEN u.ts > ? THEN u.weighted END),0) week_weighted,
                  COALESCE(SUM(CASE WHEN u.ts > ? THEN u.input_tokens + u.cache_write + u.output_tokens END),0) week_fresh,
                  COALESCE(SUM(CASE WHEN u.ts > ? THEN u.usd END),0) week_usd,
                  COUNT(CASE WHEN u.ts > ? THEN 1 END) week_msgs,
                  MAX(u.ts) last_event
             FROM devices d
        LEFT JOIN usage_events u ON u.device_id = d.device_id
        LEFT JOIN accounts a ON a.account_id = d.account_id
         GROUP BY d.device_id ORDER BY week_weighted DESC, weighted DESC""",
        [week_ago] * 4,
    ).fetchall()]

    # --- plan limits, per account -----------------------------------------
    out["accounts"] = db.account_limits(conn, now)

    # The same numbers seen from each device: every account it used this
    # week and its share of that account's weekly and 5-hour limit.
    by_dev = {}
    for a in out["accounts"]:
        if not a["account_id"]:
            continue
        for d in a["devices"]:
            if not d["week_msgs"] and not d["current"]:
                continue
            by_dev.setdefault(d["device_id"], []).append({
                "account_id": a["account_id"], "email": a["email"], "current": d["current"],
                "week_msgs": d["week_msgs"],
                "weekly_percent": d["weekly_percent"], "five_hour_percent": d["five_hour_percent"],
                "account_weekly": (a["windows"].get("weekly") or {}).get("percent"),
                "weekly_method": (a["windows"].get("weekly") or {}).get("method"),
                "account_untracked": (a["windows"].get("weekly") or {}).get("untracked_percent"),
                "account_five_hour": (a["windows"].get("5h") or {}).get("percent"),
            })
    for d in out["devices"]:
        d["limits"] = sorted(by_dev.get(d["device_id"], []), key=lambda x: (not x["current"], -x["week_msgs"]))
    return out


def weekly(conn):
    """Payload for the simple weekly page: one entry per linked account."""
    now = datetime.now(timezone.utc)
    week_ago = db.iso(now - timedelta(days=7))
    out = {"generated_at": db.iso(now), "accounts": [], "unlinked_devices": []}
    for a in db.account_limits(conn, now):
        if not a["account_id"]:
            out["unlinked_devices"] = [d["label"] for d in a["devices"]]
            continue
        wk = a["windows"].get("weekly")
        # Who used it, even before any reading: each device's share of the
        # account's usage over the last 7 days.
        rows = conn.execute(
            """SELECT u.device_id, COALESCE(d.label, u.device_id) label, SUM(u.weighted) w
                 FROM usage_events u LEFT JOIN devices d USING(device_id)
                WHERE u.account_id = ? AND u.ts > ?
             GROUP BY u.device_id ORDER BY w DESC""",
            (a["account_id"], week_ago),
        ).fetchall()
        total = sum(r["w"] or 0 for r in rows)
        out["accounts"].append({
            "account_id": a["account_id"],
            "email": a["email"],
            "name": a["name"],
            "plan": a["plan"],
            "weekly": wk,
            "five_hour": a["windows"].get("5h"),
            "curve": db.weekly_curve(conn, a["account_id"], wk),
            "usage_share": [{"device_id": r["device_id"], "label": r["label"],
                             "share": (r["w"] or 0) / total if total else 0} for r in rows],
            "devices": [{"device_id": d["device_id"], "label": d["label"], "current": d["current"],
                         "last_seen": d["last_seen"], "week_msgs": d["week_msgs"],
                         "week_weighted": d["week_weighted"]} for d in a["devices"]],
        })
    return out


# Reachable without signing in (each checks its own key, or has no data).
PUBLIC_PATHS = {"/login", "/api/login", "/api/health"}
PUBLIC_PREFIXES = ("/ingest/", "/me/", "/api/me/", "/app/")
# A laptop whose clock runs ahead sends times in the future: those would be
# left out of every window until the real time catches up. Anything more than
# this far ahead is counted at the time it arrives instead.
CLOCK_AHEAD = timedelta(minutes=10)


def _no_future(items, key):
    limit = datetime.now(timezone.utc) + CLOCK_AHEAD
    out = []
    for e in items:
        try:
            ahead = db.parse(e[key]) > limit
        except Exception:
            ahead = False
        out.append(dict(e, **{key: db.now_iso()}) if ahead else e)
    return out


# People's own pages (/me/<token>, the "My Claude usage" shortcut). Off since
# 2026-10-19: only the admin sees usage. Off, agents (3.1+) remove their
# shortcut within 15 minutes and every private link answers 404.
OFF_MESSAGE = "usage is visible to the admin only"


def user_pages():
    return os.environ.get("CUM_USER_PAGES", "off") == "on"


APP_ROUTES = {"/", "/index.html", "/my", "/account", "/accounts", "/laptops", "/history", "/not-tracked", "/accuracy", "/setup",
              "/health"}
APP_PREFIXES = ("/accounts/", "/laptops/", "/not-tracked/")


_INLINE_SCRIPT = re.compile(rb"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)
_csp_cache = {}


def csp_for(html):
    """The page's Content-Security-Policy (2026-11-20): scripts only from this
    site, plus the page's own inline <script> blocks by their SHA-256 - so
    markup that ever got into a page can't run a script (no inline handlers, no
    other sites), can't post a form elsewhere and can't be framed. Styles stay
    inline-capable: the app writes style="" attributes (bar widths, colours)."""
    key = hashlib.sha256(html).digest()
    if key not in _csp_cache:
        import base64
        hashes = " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(m).digest()).decode()
                          for m in _INLINE_SCRIPT.findall(html))
        if len(_csp_cache) > 50:
            _csp_cache.clear()
        _csp_cache[key] = ("default-src 'self'; script-src 'self'%s; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                           "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
                           "frame-ancestors 'none'" % ((" " + hashes) if hashes else ""))
    return _csp_cache[key]


def safe_next(nxt):
    """Where to go after signing in: a path on this site, nothing else. Browsers
    read "/\\host" and "/<tab>/host" as another site, so those go to "/" too."""
    if not isinstance(nxt, str) or not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt \
            or any(ord(c) < 0x20 or ord(c) == 0x7f for c in nxt):
        return "/"
    return nxt


class Handler(BaseHTTPRequestHandler):
    server_version = "claude-usage-monitor"
    sys_version = ""                     # don't tell the Python version
    timeout = 60                         # a connection that sends nothing is dropped (never holds a thread)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # -- helpers ------------------------------------------------------------
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, default=str).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # private links carry their secret in the URL: never send it on
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", csp_for(body))
        else:
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        if auth.cookie_secure():
            # only over HTTPS from now on (the proxy serves HTTPS; plain-HTTP test servers skip it)
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        for k, v in getattr(self, "_extra", ()):
            self.send_header(k, v)
        self._extra = []
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        """The laptops' shared token. Without one configured, reports are
        refused - a server started without its token must not be open
        (CUM_OPEN_INGEST=1 allows it, for a local try-out)."""
        if not TOKEN:
            return os.environ.get("CUM_OPEN_INGEST") == "1"
        return hmac.compare_digest((self.headers.get("X-Api-Key") or "").encode("utf-8"), TOKEN.encode("utf-8"))

    MAX_BODY = 16 * 1024 * 1024          # an agent's batch is well under 1 MB
    MAX_FORM = 256 * 1024                # what the app itself posts (sign-in, edits) is tiny
    DRAIN_MAX = 2 * 1024 * 1024          # a refused body up to this is read first (see _body)

    def _body(self, limit=None):
        """The request's JSON object. Sign-in and the app's edits are capped at
        MAX_FORM; only a laptop's report (token already checked) may be large."""
        limit = self.MAX_FORM if limit is None else limit
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        if n < 0 or n > limit:
            # (2026-11-26) read what was sent before answering, so the client gets the 400 and not
            # a connection reset (Windows resets a socket closed with unread data - the security
            # test of a 300 KB sign-in body failed that way under load); bigger ones are cut off
            if 0 < n <= self.DRAIN_MAX:
                try:
                    self.rfile.read(n)
                except OSError:
                    pass
            self.close_connection = True
            raise ValueError("request too large (%d bytes)" % n)
        out = json.loads(self.rfile.read(n).decode("utf-8"))
        if not isinstance(out, dict):
            raise ValueError("a JSON object is expected")
        return out

    def _qs(self):
        if "?" not in self.path:
            return {}
        out = {}
        for part in self.path.split("?", 1)[1].split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                out[k] = v
        return out

    # -- sign-in ------------------------------------------------------------
    def _client_ip(self):
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1") and self.headers.get("X-Forwarded-For"):
            # set by Caddy; the LAST entry is the one Caddy itself saw - earlier
            # ones can be written by the client (which would dodge the lockout)
            return self.headers["X-Forwarded-For"].split(",")[-1].strip()[:64]
        return ip

    def _token(self):
        return auth.token_from(self.headers.get("Cookie"))

    def _gate(self, path, method):
        """Everything except the public paths needs a signed-in admin.
        Returns True to go on; otherwise it has already answered."""
        self.user = None
        self.viewer = None
        if path in PUBLIC_PATHS or any(path.startswith(p) for p in PUBLIC_PREFIXES):
            return True
        if not auth.enabled():
            self.user = "admin"
            self.viewer = {"username": "admin", "role": "owner", "active": True, "full_name": None, "hide_fable": False}
            return True
        if method == "POST":
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != (self.headers.get("Host") or ""):
                self._send(403, {"error": "request from another site refused"})
                return False
        conn = db.connect()
        try:
            self.user = auth.session(conn, self._token())
            self.viewer = orgs.viewer(conn, self.user) if self.user else None
        finally:
            conn.close()
        if self.user and self.viewer and self.viewer["active"]:
            return True
        self.user = None
        if method == "GET" and not path.startswith("/api/"):
            self.send_response(302)
            self.send_header("Location", "/login?next=" + quote(self.path, safe=""))
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return False
        self._send(401, {"error": "sign in first", "login": "/login"})
        return False

    def _auth_post(self, path):
        try:
            p = self._body()
        except Exception as exc:
            return self._send(400, {"error": "bad json: %s" % exc})
        conn = db.connect()
        try:
            if path == "/api/login":
                origin = self.headers.get("Origin")
                if origin and urlparse(origin).netloc != (self.headers.get("Host") or ""):
                    return self._send(403, {"error": "request from another site refused"})
                token, err, wait = auth.login(conn, p.get("username"), p.get("password"), bool(p.get("remember")),
                                              self._client_ip(), self.headers.get("User-Agent"))
                if err == "off":
                    return self._send(403, {"error": "This sign-in is switched off."})
                if err == "locked" or (err and wait):
                    mins = max(1, (wait + 59) // 60)
                    return self._send(429, {"error": "Too many wrong attempts. Try again in %d minute%s."
                                                     % (mins, "" if mins == 1 else "s"), "retry_after": wait})
                if err:
                    return self._send(401, {"error": "Wrong user name or password."})
                self._extra = [("Set-Cookie", auth.cookie_header(token, bool(p.get("remember"))))]
                return self._send(200, {"ok": True})
            if path == "/api/logout":
                auth.logout(conn, self._token())
                self._extra = [("Set-Cookie", auth.clear_cookie_header())]
                return self._send(200, {"ok": True})
            if path == "/api/v3/admin/sessions/end-others":
                return self._send(200, {"ok": True, "ended": auth.end_other_sessions(conn, self.user, self._token())})
            if path == "/api/v3/admin/prefs":
                # your own: hide the weekly Fable limit everywhere (2026-11-13)
                with conn:
                    conn.execute("UPDATE admins SET hide_fable=? WHERE username=?", (1 if p.get("hide_fable") else None, self.user))
                store.invalidate()
                return self._send(200, {"ok": True, "hide_fable": bool(p.get("hide_fable"))})
            if path == "/api/v3/notices":
                # the bell (2026-11-15): mark notes read / unread, hide / show
                act = p.get("action")
                keys = [str(k)[:32] for k in (p.get("keys") or []) if k][:500]
                if act not in ("read", "unread", "hide", "show") or not keys:
                    return self._send(400, {"error": "action: read, unread, hide or show; keys: the notes"})
                with conn:
                    if act in ("unread", "show"):
                        conn.executemany("DELETE FROM notice_marks WHERE username=? AND key=?", [(self.user, k) for k in keys])
                    else:
                        state_ = "read" if act == "read" else "hidden"
                        conn.executemany("INSERT INTO notice_marks(username, key, state, at) VALUES(?,?,?,?) "
                                         "ON CONFLICT(username, key) DO UPDATE SET state=excluded.state, at=excluded.at",
                                         [(self.user, k, state_, db.now_iso()) for k in keys])
                return self._send(200, {"ok": True})
            if path == "/api/v3/admin/password":
                err = auth.change_password(conn, self.user, p.get("current"), p.get("new"), self._token())
                if err:
                    return self._send(400, {"error": err})
                return self._send(200, {"ok": True})
        finally:
            conn.close()

    # -- routes -------------------------------------------------------------
    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if not self._gate(path, "POST"):
            return
        if path in ("/api/login", "/api/logout", "/api/v3/admin/password", "/api/v3/admin/sessions/end-others", "/api/v3/admin/prefs",
                    "/api/v3/notices"):
            return self._auth_post(path)
        if path.startswith("/api/me/"):
            return self._me_write(path)
        if path.startswith("/api/v3/"):
            try:
                return self._v3_write(path)
            except (TypeError, AttributeError):
                return self._send(400, {"error": "a value of the wrong type"})
        if path == "/api/manual-limit":
            return self._manual_limit()
        if path == "/api/account-name":
            return self._account_name()
        if not self._authed():
            return self._send(401, {"error": "bad or missing X-Api-Key"})
        try:
            payload = self._body(self.MAX_BODY)
        except Exception as exc:
            return self._send(400, {"error": "bad json: %s" % exc})
        # every field a laptop sends is checked: type, size, range (server/ingest.py)
        refused = 0
        if path in ("/ingest/usage", "/ingest/plan-usage", "/ingest/limits"):
            clean = {"/ingest/usage": ingest.usage, "/ingest/plan-usage": ingest.plan_usage, "/ingest/limits": ingest.limits}[path](payload)
            if clean is None:
                return self._send(400, {"error": "device_id required"})
            refused = clean.pop("refused", 0)
            payload = clean
        elif path == "/ingest/my-link":
            payload = {"device_id": ingest.device_id(payload.get("device_id")),
                       "device_secret": ingest.text(payload.get("device_secret"), 200) or ""}

        conn = db.connect()
        try:
            if path in ("/ingest/usage", "/ingest/plan-usage", "/ingest/limits") and payload.get("device_id"):
                refusal = self._device_key(conn, payload["device_id"])
                if refusal:
                    return self._send(403, {"error": refusal})
            laptop_back = None
            if path == "/ingest/usage" and payload.get("setup") and payload.get("device_id"):
                # the setup was run again on a laptop the admin removed / deleted: it's back
                laptop_back = db.device_comeback(conn, payload["device_id"])
            if path in ("/ingest/usage", "/ingest/limits", "/ingest/my-link") and db.device_removed(conn, payload.get("device_id")):
                return self._send(403, {"error": "this laptop was removed from the monitor by its admin"})
            if path == "/ingest/my-link":
                return self._my_link(conn, payload)
            if path == "/ingest/usage":
                dev = payload.get("device_id")
                if not dev:
                    return self._send(400, {"error": "device_id required"})
                events = payload.get("events") or []
                # a deleted account in use again comes back by itself: the laptop is
                # signed in to it now, or sends messages from after its deletion
                # (an old history upload alone doesn't bring it back)
                deleted = db.blocked_at(conn, "account")
                if deleted:
                    cur = (payload.get("account") or {}).get("id")
                    back = {cur} & set(deleted)
                    for e in events:
                        a = e.get("account_id") or cur
                        if a in deleted and str(e.get("ts") or "") > deleted[a]:
                            back.add(a)
                    for a in back:
                        db.account_comeback(conn, a, dev)
                acct = db.upsert_account(conn, payload.get("account"))
                for other in payload.get("accounts") or []:
                    db.upsert_account(conn, other, current=False)   # its plan is from back then
                db.upsert_device(conn, dev, payload.get("label"), payload.get("platform"), acct,
                                 payload.get("capture"), payload.get("agent"), payload.get("desktop"))
                if getattr(self, "_first_key", None):
                    with conn:
                        conn.execute("UPDATE devices SET secret_hash=? WHERE device_id=? AND secret_hash IS NULL", (self._first_key, dev))
                if laptop_back:
                    db.note_device_back(conn, dev, laptop_back)
                gone = db.blocked_ids(conn, "account")
                if gone:
                    # permanently deleted accounts: their messages are dropped - but the
                    # laptop notes it, so a laptop working on one doesn't just look idle
                    fallback = (payload.get("account") or {}).get("id")
                    if fallback in gone:
                        db.note_deleted_use(conn, dev, fallback, signed_in=True)
                    dropped = {}
                    for e in events:
                        a = e.get("account_id") or fallback
                        if a in gone:
                            dropped[a] = dropped.get(a, 0) + 1
                    for a, n in dropped.items():
                        db.note_deleted_use(conn, dev, a, events=n)
                    events = [e for e in events if (e.get("account_id") or fallback) not in gone]
                events = _no_future(events, "ts")
                new = db.insert_events(conn, dev, events, acct) if events else 0
                store.invalidate()
                out = {"ok": True, "received": len(events), "new": new}
                if refused:
                    out["refused"] = refused                # events that weren't usable (wrong types / values)
                    print("ingest: %d unusable event(s) from %s refused" % (refused, dev[:40]), file=sys.stderr)
                tok = conn.execute("SELECT resend_token FROM devices WHERE device_id=?", (dev,)).fetchone()
                if tok and tok[0]:
                    out["resend_history"] = tok[0]          # agent 3.3.10+: send the history again once
                return self._send(200, out)

            if path == "/ingest/plan-usage":
                dev = payload.get("device_id")
                if not dev:
                    return self._send(400, {"error": "device_id required"})
                db.upsert_device(conn, dev, payload.get("label"), payload.get("platform"))
                raw = payload.get("samples") or []
                deleted = db.blocked_at(conn, "account")
                for a in {s["account_id"] for s in raw if s["account_id"] in deleted and str(s.get("t") or "") > deleted[s["account_id"]]}:
                    db.account_comeback(conn, a, dev)                  # a % read after its deletion: it's in use
                gone = db.blocked_ids(conn, "account")
                for a in {s["account_id"] for s in raw} & gone:
                    db.note_deleted_use(conn, dev, a, samples=sum(1 for s in raw if s["account_id"] == a))
                samples = [s for s in raw if s["account_id"] not in gone]
                for aid in {s["account_id"] for s in samples}:
                    db.upsert_account(conn, {"id": aid})
                new = db.insert_plan_usage(conn, dev, _no_future(samples, "t"))
                store.invalidate()
                return self._send(200, {"ok": True, "received": len(samples), "new": new})

            if path == "/ingest/limits":
                dev = payload.get("device_id")
                if not dev:
                    return self._send(400, {"error": "device_id required"})
                if db.blocked(conn, "account", (payload.get("account") or {}).get("id")):
                    return self._send(200, {"ok": True, "windows": 0, "ignored": "account deleted"})
                acct = db.upsert_account(conn, payload.get("account"))
                # The reading's account is the one signed in when it was TAKEN,
                # which may predate a switch; it must not move the device.
                db.upsert_device(conn, dev, payload.get("label"), payload.get("platform"))
                db.insert_snapshot(
                    conn, dev,
                    _no_future([{"at": payload.get("captured_at") or db.now_iso()}], "at")[0]["at"],
                    payload.get("plan"),
                    payload.get("windows") or [],
                    acct,
                )
                store.invalidate()
                return self._send(200, {"ok": True, "windows": len(payload.get("windows") or [])})

            return self._send(404, {"error": "no such endpoint"})
        finally:
            conn.close()

    def _manual_limit(self):
        """A limit reading typed into the dashboard, for an account whose
        devices cannot capture one (no statusline support, or no agent).

        No API key here: the dashboard does not have one. So this is off
        unless CUM_DASHBOARD_WRITES=1, which is only safe when a reverse proxy
        puts its own login in front of every non-ingest path.
        """
        if os.environ.get("CUM_DASHBOARD_WRITES") != "1":
            return self._send(403, {"error": "manual readings are disabled on this server"})
        try:
            p = self._body()
        except Exception as exc:
            return self._send(400, {"error": "bad json: %s" % exc})
        acct = p.get("account_id")
        windows = []
        for kind, label in (("weekly", "Weekly - all models"), ("five_hour", "5-hour limit")):
            pct, resets = p.get(kind + "_percent"), p.get(kind + "_resets_at")
            if pct in (None, ""):
                continue
            try:
                pct = float(pct)
                ahead = (db.parse(resets) - db.parse(db.now_iso())).total_seconds()
            except Exception:
                return self._send(400, {"error": "%s needs a number and a reset time" % kind})
            if not 0 <= pct <= 100:
                return self._send(400, {"error": "percent must be 0-100"})
            if not 0 < ahead <= (7 * 86400 if kind == "weekly" else 5 * 3600) + 3600:
                return self._send(400, {"error": "%s reset time must be in the coming %s" %
                                        (kind, "7 days" if kind == "weekly" else "5 hours")})
            windows.append({"label": label, "percentUsed": pct, "resetsAt": resets})
        if not windows:
            return self._send(400, {"error": "enter at least the weekly percent and reset time"})
        conn = db.connect()
        try:
            known = conn.execute("SELECT 1 FROM accounts WHERE account_id = ?", (acct,)).fetchone()
            if not known:
                return self._send(400, {"error": "unknown account"})
            db.insert_snapshot(conn, "dashboard-entry", db.now_iso(), None, windows, acct)
            store.invalidate()
            return self._send(200, {"ok": True, "windows": len(windows)})
        finally:
            conn.close()

    def _signed_in(self):
        conn = db.connect()
        try:
            return auth.session(conn, self._token())
        finally:
            conn.close()

    def _redirect(self, to):
        try:
            to.encode("latin-1")
        except (UnicodeEncodeError, AttributeError):
            to = "/"                                        # (v4.69) a non-latin next= dropped the connection
        self.send_response(302)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _static(self, name):
        """Files of the app shell (server/app/), nothing outside it."""
        if "/" in name or "\\" in name or ":" in name or name.startswith(".") or not name:
            return self._send(404, {"error": "not found"})
        base = os.path.realpath(os.path.join(HERE, "app"))
        path = os.path.realpath(os.path.join(base, name))
        if os.path.dirname(path) != base or not os.path.isfile(path):
            return self._send(404, {"error": "not found"})
        ctype = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
                 "svg": "image/svg+xml"}.get(name.rsplit(".", 1)[-1], "application/octet-stream")
        with open(path, "rb") as fh:
            return self._send(200, fh.read(), ctype)

    def _v3_write(self, path):
        """Edits made in the app. No API key: the dashboard doesn't have one,
        so these are only enabled where the proxy requires a login
        (CUM_DASHBOARD_WRITES=1), like manual readings."""
        if os.environ.get("CUM_DASHBOARD_WRITES") != "1":
            return self._send(403, {"error": "editing is disabled on this server"})
        try:
            p = self._body()
        except Exception as exc:
            return self._send(400, {"error": "bad json: %s" % exc})
        conn = db.connect()
        try:
            denied = self._v3_denied(conn, path, p)
            if denied:
                return self._send(403, {"error": denied})
            if path == "/api/v3/readings":
                return self._v3_add_reading(conn, p)
            if path == "/api/v3/readings/delete":
                with conn:
                    cur = conn.execute("DELETE FROM limit_snapshots WHERE id=?", (p.get("id"),))
                if not cur.rowcount:
                    return self._send(404, {"error": "no such reading"})
                store.invalidate()
                return self._send(200, {"ok": True})
            if path == "/api/v3/accounts/update":
                aid = p.get("account_id")
                if not conn.execute("SELECT 1 FROM accounts WHERE account_id=?", (aid,)).fetchone():
                    return self._send(404, {"error": "unknown account"})
                with conn:
                    if "name" in p:
                        name = (p.get("name") or "").strip()[:120]
                        if not name:
                            return self._send(400, {"error": "type a name"})
                        conn.execute("UPDATE accounts SET email=? WHERE account_id=?", (name, aid))
                    if "tier_override" in p:
                        t = p.get("tier_override") or None
                        if t is not None and t not in engine.TIERS:
                            return self._send(400, {"error": "plan must be pro, max5 or max20"})
                        conn.execute("UPDATE accounts SET tier_override=? WHERE account_id=?", (t, aid))
                    if "weekly_reset" in p:
                        err = self._check_reset(conn, aid, p.get("weekly_reset"))
                        if err:
                            return self._send(400, {"error": err})
                        conn.execute("UPDATE accounts SET weekly_reset=?, weekly_reset_by=? WHERE account_id=?",
                                     (db.iso(db.parse(p["weekly_reset"])) if p.get("weekly_reset") else None,
                                      self.user if p.get("weekly_reset") else None, aid))
                if "name" in p and set(p) <= {"account_id", "name"}:
                    # (v4.70) a rename changes no number: the cached numbers get the new name at once
                    store.patch("account", aid, name=name, named=True)
                else:
                    store.invalidate()
                return self._send(200, {"ok": True})
            if path == "/api/v3/laptops/update" and "notes_hidden" in p:
                with conn:
                    cur = conn.execute("UPDATE devices SET notes_hidden=? WHERE device_id=?",
                                       (1 if p.get("notes_hidden") else None, p.get("device_id")))
                if not cur.rowcount:
                    return self._send(404, {"error": "unknown laptop"})
                store.invalidate()                     # its Health notes come and go with it
                return self._send(200, {"ok": True})
            if path == "/api/v3/laptops/update":
                label = (p.get("label") or "").strip()[:80]
                if not label:
                    return self._send(400, {"error": "type a name"})
                # display_name: the agent's own label arrives with every report
                with conn:
                    cur = conn.execute("UPDATE devices SET display_name=? WHERE device_id=?", (label, p.get("device_id")))
                if not cur.rowcount:
                    return self._send(404, {"error": "unknown laptop"})
                # a laptop's name also decides the other laptops' "· COMPUTER" names and Health notes: a full rebuild
                # (the page shows the new name at once by itself, v4.70)
                store.invalidate()
                return self._send(200, {"ok": True})
            if path in ("/api/v3/laptops/remove", "/api/v3/accounts/remove"):
                laptop = "laptops" in path
                table, key = ("devices", "device_id") if laptop else ("accounts", "account_id")
                when = db.now_iso() if p.get("removed", True) else None
                with conn:
                    cur = conn.execute("UPDATE %s SET hidden_at=? WHERE %s=?" % (table, key), (when, p.get(key)))
                    if laptop and when:
                        # a removed laptop's private link stops working
                        conn.execute("UPDATE share_links SET revoked_at=? WHERE device_id=? AND revoked_at IS NULL",
                                     (when, p.get(key)))
                if not cur.rowcount:
                    return self._send(404, {"error": "unknown " + ("laptop" if laptop else "account")})
                store.invalidate()
                return self._send(200, {"ok": True})
            if path in ("/api/v3/laptops/purge", "/api/v3/accounts/purge"):
                laptop = "laptops" in path
                key = "device_id" if laptop else "account_id"
                ident = p.get(key)
                row = conn.execute("SELECT * FROM %s WHERE %s=?" % ("devices" if laptop else "accounts", key),
                                   (ident,)).fetchone()
                if not row:
                    return self._send(404, {"error": "unknown " + ("laptop" if laptop else "account")})
                if not row["hidden_at"]:
                    return self._send(400, {"error": "remove it first; only removed items can be deleted permanently"})
                if laptop:
                    n = db.purge_device(conn, ident, row["display_name"] or row["label"])
                else:
                    n = db.purge_account(conn, ident, row["email"] or row["name"] or "Account %s" % ident[:8])
                store.invalidate()
                return self._send(200, {"ok": True, "deleted_rows": n})
            if path == "/api/v3/settings/budget":
                vals = {}
                for k, key in (("weekly", "budget_weekly"), ("five_hour", "budget_5h")):
                    v = p.get(k)
                    if v in (None, ""):
                        vals[key] = None
                        continue
                    try:
                        v = float(v)
                    except (TypeError, ValueError):
                        return self._send(400, {"error": "type a number of dollars"})
                    if not 0 < v < 1000000:
                        return self._send(400, {"error": "the budget must be above 0"})
                    vals[key] = str(v)
                with conn:
                    for key, v in vals.items():
                        if v is None:
                            conn.execute("DELETE FROM settings WHERE key=?", (key,))
                        else:
                            conn.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                         (key, v))
                store.invalidate()
                return self._send(200, {"ok": True})
            if path == "/api/v3/laptops/link":
                did, action = p.get("device_id"), p.get("action") or "create"
                row = conn.execute("SELECT hidden_at FROM devices WHERE device_id=?", (did,)).fetchone()
                if not row:
                    return self._send(404, {"error": "unknown laptop"})
                if action not in ("create", "revoke"):
                    return self._send(400, {"error": "action must be create or revoke"})
                now = db.now_iso()
                token = None
                with conn:
                    conn.execute("UPDATE share_links SET revoked_at=? WHERE device_id=? AND revoked_at IS NULL", (now, did))
                    # "turn off" also stops the laptop's agent getting a new one by itself
                    conn.execute("UPDATE devices SET link_off=? WHERE device_id=?", (1 if action == "revoke" else 0, did))
                    if action == "create":
                        if row["hidden_at"]:
                            return self._send(400, {"error": "restore this laptop first"})
                        token = secrets.token_urlsafe(24)
                        conn.execute("INSERT INTO share_links(token, device_id, created_at) VALUES(?,?,?)",
                                     (token, did, now))
                store.invalidate()
                return self._send(200, {"ok": True, "token": token})
            return self._send(404, {"error": "no such endpoint"})
        finally:
            conn.close()

    def _my_link(self, conn, p):
        """Agent 3.1+: the laptop's own private link, for its "My Claude usage"
        shortcut. Besides the shared token it needs the laptop's own secret:
        the first request claims it (only a hash is kept), later ones must
        match - so the token alone can't fetch another laptop's link."""
        did, secret = p.get("device_id"), p.get("device_secret") or ""
        if len(secret) < 32:
            return self._send(400, {"error": "device_secret required"})
        if not user_pages():
            return self._send(200, {"ok": True, "path": None, "off": True})
        row = conn.execute("SELECT secret_hash, link_off FROM devices WHERE device_id=?", (did,)).fetchone()
        if not row:
            return self._send(404, {"error": "unknown laptop - it reports first"})
        h = hashlib.sha256(secret.encode("utf-8")).hexdigest()
        with conn:
            if not row["secret_hash"]:
                conn.execute("UPDATE devices SET secret_hash=? WHERE device_id=? AND secret_hash IS NULL", (h, did))
            elif not hmac.compare_digest(row["secret_hash"], h):
                return self._send(403, {"error": "this laptop's secret doesn't match"})
        if row["link_off"]:
            return self._send(200, {"ok": True, "path": None, "off": True})
        r = conn.execute("SELECT token FROM share_links WHERE device_id=? AND revoked_at IS NULL "
                         "ORDER BY created_at DESC LIMIT 1", (did,)).fetchone()
        token = r["token"] if r else None
        if not token:
            token = secrets.token_urlsafe(24)
            with conn:
                conn.execute("INSERT INTO share_links(token, device_id, created_at) VALUES(?,?,?)",
                             (token, did, db.now_iso()))
            store.invalidate()
        return self._send(200, {"ok": True, "path": "/me/" + token, "off": False})

    def _v3_denied(self, conn, path, p):
        """Why this change is refused, or None: the signed-in admin may make
        every change (this edition has one admin, no organizations)."""
        return None if self.viewer else "sign in first"

    def _check_reset(self, conn, aid, value):
        """A weekly reset someone knows must fit what Claude's own readings
        allow: inside the range when only a range is known, within an hour of
        the reset when it is known (2026-11-04: "no miscommunication")."""
        if not value:
            return None
        try:
            t = db.parse(value)
        except (ValueError, TypeError):
            return "type the date and time of one weekly reset"
        a = next((x for x in store.state(conn).get("accounts") or [] if x["account_id"] == aid), None)
        w = (a or {}).get("weekly") or {}
        near = lambda lo, hi, slack: planusage.fits_week(t, lo, hi, slack)
        if w.get("resets_range"):
            lo, hi = db.parse(w["resets_range"][0]), db.parse(w["resets_range"][1])
            if not near(lo, hi, timedelta(minutes=30)):
                return "Claude's own readings say this account's week resets between %s and %s UTC each week" % (
                    lo.strftime("%a %H:%M"), hi.strftime("%a %H:%M"))
        elif w.get("window_known") and w.get("resets_at") and not (a or {}).get("weekly_reset_set"):
            r = w["resets_at"] if isinstance(w["resets_at"], datetime) else db.parse(str(w["resets_at"]))
            if not near(r, r, timedelta(hours=1)):
                return "Claude's own readings put this account's weekly reset at %s UTC" % r.strftime("%a %H:%M")
        return None

    def _is_owner(self):
        return not self.viewer or self.viewer.get("role") == "owner"

    def _device_key(self, conn, did):
        """(v4.67) Each laptop's own key (agent 3.3.18+ sends X-Device-Secret on every report): learned on first
        sight, from then on required - so the shared token alone can't report as another laptop, bring a removed
        one back or change its numbers. A laptop without a key yet (older agent, or brand new) is still accepted.
        Returns a refusal text, or None."""
        key = self.headers.get("X-Device-Secret") or ""
        row = conn.execute("SELECT secret_hash FROM devices WHERE device_id=?", (did,)).fetchone()
        h = hashlib.sha256(key.encode("utf-8")).hexdigest() if 32 <= len(key) <= 200 else None
        self._first_key = None                              # (one connection can carry several requests)
        if not row:
            self._first_key = h                             # a new laptop: kept as its row is made (v4.69: was its next report)
            return None
        if row["secret_hash"]:
            if not h or not hmac.compare_digest(row["secret_hash"], h):
                return "this laptop's own key doesn't match"
            return None
        if h:
            with conn:
                conn.execute("UPDATE devices SET secret_hash=? WHERE device_id=? AND secret_hash IS NULL", (h, did))
        return None

    def _state_for(self, conn):
        """The app's data: everything, for the signed-in admin (the weekly
        Fable limit left out when they hid it)."""
        v = self.viewer
        s = store.state(conn)
        if not orgs.sees_fable(v):
            s = dict(s, accounts=[dict(a, fable=None, fable_weeks=None) for a in s.get("accounts") or []])
            if s.get("health"):        # and its "Fable limit reached" notes (2026-11-24)
                s = dict(s, health=dict(s["health"], items=[x for x in s["health"].get("items") or []
                                                            if x.get("group") != "fable-limit"]))
        return dict(s, admin=self.user, me=dict(v, fable=orgs.sees_fable(v)),
                    notices=self._notice_marks(conn, s.get("health"), v["username"]))

    def _notice_marks(self, conn, health, username=None, prune=True):
        """This person's read / hidden notifications (2026-11-15). A mark
        whose note is gone (the problem went away) is dropped, so the same
        problem coming back later shows again."""
        username = username or self.user
        if not health or not username:
            return {}
        live = {x.get("key") for x in health.get("items") or [] if x.get("key")}
        rows = conn.execute("SELECT key, state FROM notice_marks WHERE username=?", (username,)).fetchall()
        gone = [r[0] for r in rows if r[0] not in live]
        if gone and prune:
            with conn:
                conn.executemany("DELETE FROM notice_marks WHERE username=? AND key=?", [(username, k) for k in gone])
        return {r[0]: r[1] for r in rows if r[0] in live}

    def _history(self, conn, q):
        """The History page (2026-11-05): the last 4 weeks and 30 days."""
        s = self._state_for(conn)
        h = history.history(conn, q.get("tz", "0"))
        out = history.scope(h, [a["account_id"] for a in s.get("accounts") or []], None)
        # the Fable weeks exactly as the state has them (gone when the admin hid the Fable limit)
        fw = {a["account_id"]: a.get("fable_weeks") for a in s.get("accounts") or []}
        out = dict(out, accounts=[dict(a, fable_weeks=fw.get(a["account_id"])) for a in out["accounts"]])
        return self._send(200, out)

    def _me_write(self, path):
        """A reading typed by a person on their private page, for an account
        their own laptop uses. Same guard as the admin edits."""
        if not user_pages():
            return self._send(404, {"error": OFF_MESSAGE})
        if os.environ.get("CUM_DASHBOARD_WRITES") != "1":
            return self._send(403, {"error": "editing is disabled on this server"})
        parts = path.split("/")          # ['', 'api', 'me', token, 'readings']
        if len(parts) != 5 or parts[4] != "readings":
            return self._send(404, {"error": "no such endpoint"})
        try:
            p = self._body()
        except Exception as exc:
            return self._send(400, {"error": "bad json: %s" % exc})
        conn = db.connect()
        try:
            mine = store.me(conn, parts[3])
            if mine is None:
                return self._send(404, {"error": "this link doesn't work any more"})
            if p.get("account_id") not in {a["account_id"] for a in mine["accounts"]}:
                return self._send(403, {"error": "this laptop doesn't use that account"})
            return self._v3_add_reading(conn, p)
        finally:
            conn.close()

    def _v3_add_reading(self, conn, p):
        aid, kind = p.get("account_id"), p.get("kind") or "weekly"
        if kind not in ("weekly", "5h", "fable"):
            return self._send(400, {"error": "kind must be weekly, 5h or fable"})
        if not conn.execute("SELECT 1 FROM accounts WHERE account_id=?", (aid,)).fetchone():
            return self._send(404, {"error": "unknown account"})
        try:
            pct = float(p.get("percent"))
        except (TypeError, ValueError):
            return self._send(400, {"error": "type the % shown in /usage"})
        if not 0 <= pct <= 100:
            return self._send(400, {"error": "the % must be between 0 and 100"})
        try:
            resets = db.parse(p.get("resets_at"))
            if resets is None:
                raise ValueError
        except Exception:
            return self._send(400, {"error": "add when this limit resets"})
        # the reset must be in the coming week (or 5 hours): a mistyped date
        # would start a window of its own and hide the reading
        ahead = (db.parse(db.iso(resets)) - db.parse(db.now_iso())).total_seconds()
        span = 5 * 3600 if kind == "5h" else 7 * 86400
        if not 0 < ahead <= span + 3600:
            return self._send(400, {"error": "the reset time must be within the next %s" %
                                    ("5 hours" if kind == "5h" else "7 days")})
        label = {"weekly": "Weekly - all models", "5h": "5-hour limit", "fable": fable.LABEL}[kind]
        db.insert_snapshot(conn, "dashboard-entry", db.now_iso(), None,
                           [{"label": label, "percentUsed": pct, "resetsAt": db.iso(resets)}], aid)
        store.invalidate()
        return self._send(200, {"ok": True})

    def _agent_release(self, path):
        """The latest agent build, for agents checking for updates.

        Under /ingest/ so laptops reach it with their ingest token (no
        dashboard password). release.py writes both files.
        """
        if not self._authed():
            return self._send(401, {"error": "bad or missing X-Api-Key"})
        if path == "/ingest/agent/manifest":
            try:
                with open(os.path.join(RELEASE_DIR, "manifest.json"), encoding="utf-8") as fh:
                    return self._send(200, json.load(fh))
            except (OSError, ValueError):
                return self._send(404, {"error": "no agent release published"})
        if path == "/ingest/agent/package":
            try:
                with open(os.path.join(RELEASE_DIR, "claude-usage-agent.zip"), "rb") as fh:
                    return self._send(200, fh.read(), "application/zip")
            except OSError:
                return self._send(404, {"error": "no agent release published"})
        return self._send(404, {"error": "no such endpoint"})

    def _account_name(self):
        """Name an account from the dashboard. The desktop app only reveals
        account ids, so a new account shows as "Account 0b0b0b02" until named.
        Same guard as manual readings."""
        if os.environ.get("CUM_DASHBOARD_WRITES") != "1":
            return self._send(403, {"error": "editing is disabled on this server"})
        try:
            p = self._body()
        except Exception as exc:
            return self._send(400, {"error": "bad json: %s" % exc})
        name = (p.get("name") or "").strip()[:120]
        if not name:
            return self._send(400, {"error": "type a name"})
        conn = db.connect()
        try:
            with conn:
                cur = conn.execute("UPDATE accounts SET email=? WHERE account_id=?", (name, p.get("account_id")))
            if not cur.rowcount:
                return self._send(400, {"error": "unknown account"})
            store.invalidate()
            return self._send(200, {"ok": True})
        finally:
            conn.close()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        q = self._qs()
        if not self._gate(path, "GET"):
            return

        if path == "/login":
            nxt = safe_next(unquote(q.get("next", "/")))
            conn = db.connect()
            try:
                signed_in = auth.enabled() and auth.session(conn, self._token())
            finally:
                conn.close()
            if signed_in:
                return self._redirect(nxt)
            with open(os.path.join(HERE, "app", "login.html"), "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")
        if path == "/api/health" and auth.enabled() and not self._signed_in():
            return self._send(200, {"ok": True})        # public: up or down, nothing more

        if path.startswith("/ingest/agent/"):
            return self._agent_release(path)

        # the app (v3): every page route serves the same shell
        if path in APP_ROUTES or any(path.startswith(p) for p in APP_PREFIXES):
            with open(os.path.join(HERE, "app", "index.html"), "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")
        if path.startswith("/app/"):
            return self._static(path[len("/app/"):])
        if path.startswith("/me/"):
            # a person's private page; the data comes from /api/me/<token>
            with open(os.path.join(HERE, "app", "me.html"), "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")
        if path.startswith("/api/me/"):
            if not user_pages():
                return self._send(404, {"error": OFF_MESSAGE})
            conn = db.connect()
            try:
                out = store.me(conn, path[len("/api/me/"):])
            finally:
                conn.close()
            if out is None:
                return self._send(404, {"error": "this link doesn't work any more"})
            return self._send(200, out)
        if path in ("/weekly", "/weekly/"):
            return self._redirect("/")
        if path in ("/classic", "/classic/"):
            with open(os.path.join(HERE, "dashboard.html"), "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")

        if path.startswith("/api/"):
            conn = db.connect()
            try:
                if path == "/api/overview":
                    try:
                        tz = int(q.get("tz", "0"))
                        days = int(q.get("days", "14"))
                    except ValueError:
                        return self._send(400, {"error": "tz and days must be integers"})
                    days = min(max(days, 1), 366)
                    dev = unquote(q.get("device", "")) or None
                    acct = unquote(q.get("account", "")) or None
                    return self._send(200, overview(conn, tz, days, dev, acct))
                if path == "/api/v3/admin/sessions":
                    return self._send(200, {"username": self.user,
                                            "sessions": auth.sessions_of(conn, self.user, self._token())})
                if path == "/api/v3/state":
                    return self._send(200, self._state_for(conn))
                if path == "/api/v3/history":
                    return self._history(conn, q)
                if path == "/api/weekly":
                    return self._send(200, weekly(conn))
                if path == "/api/window":
                    kind = q.get("kind", "weekly")
                    w = db.current_window(conn, kind)
                    return self._send(200, w or {"error": "no snapshots yet for %s" % kind})
                if path == "/api/calibration":
                    return self._send(200, db.calibrate(conn, q.get("kind", "weekly")))
                if path == "/api/health":
                    n = conn.execute("SELECT COUNT(*) c FROM usage_events").fetchone()["c"]
                    s = conn.execute("SELECT COUNT(*) c FROM limit_snapshots").fetchone()["c"]
                    a = conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"]
                    if self.viewer and self.viewer["role"] != "owner":
                        return self._send(200, {"ok": True})            # (v4.69) every organization's counts: owner only
                    return self._send(200, {"ok": True, "events": n, "snapshots": s,
                                            "accounts": a, "auth": bool(TOKEN)})
                return self._send(404, {"error": "no such endpoint"})
            finally:
                conn.close()

        return self._send(404, {"error": "not found"})


def _builder():
    """Rebuilds the numbers in the background a few seconds before they run
    out, or right after a laptop's report made them stale, while someone is
    looking at the app - so a page load finds them ready instead of waiting
    ~2 s for the build (2026-11-05)."""
    while True:
        time.sleep(2)
        try:
            if store.needs_warming():
                conn = db.connect()
                try:
                    store.warm(conn)
                finally:
                    conn.close()
        except Exception as exc:                          # never stop the builder
            print("builder: %s" % exc, file=sys.stderr)
            time.sleep(10)


def main():
    global TOKEN
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("CUM_PORT", 8787)))
    ap.add_argument("--host", default=os.environ.get("CUM_HOST", "127.0.0.1"))     # (v4.67) not every interface
    ap.add_argument("--token", default=TOKEN,
                    help="shared secret devices must send as X-Api-Key")
    args = ap.parse_args()
    TOKEN = args.token

    db.init()
    c = db.connect()
    auth.bootstrap(c)
    no_admin = auth.enabled() and not auth.has_admin(c)
    c.close()
    print("db      : %s" % db.DB_PATH)
    print("sign-in : %s" % ("OFF (CUM_AUTH=off)" if not auth.enabled() else
                            "no admin yet - set one: python3 server/auth.py set-password admin" if no_admin else "on"))
    print("auth    : %s" % ("X-Api-Key required" if TOKEN else "OPEN (no token set)"))
    print("listening on http://%s:%d/" % (args.host, args.port))
    if args.host == "0.0.0.0" and not TOKEN:
        print("WARNING: bound to all interfaces with no token. Pass --token.", file=sys.stderr)
    threading.Thread(target=_builder, name="builder", daemon=True).start()
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
