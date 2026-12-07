"""Admin sign-in for the app.

The app has one kind of user: the admin(s) who see everything. People who
install the agent never sign in (they get a download-only login from the
proxy, and their own numbers through private links).

    passwords   PBKDF2-HMAC-SHA256, 310,000 rounds, random salt (table admins)
    sessions    random 32-byte token in an HttpOnly, SameSite=Strict cookie;
                only its SHA-256 is stored (table sessions)
    expiry      12 hours without activity; "keep me signed in": 30 days
    lockout     5 wrong passwords from one address, or 10 for one user name,
                within 15 minutes -> locked for the rest of those 15 minutes

Set or reset a password on the server (as the service user, so the
database stays owned by it):

    sudo -u claudemon CUM_DB=/var/lib/claude-usage-monitor/usage.db \\
        python3 /opt/claude-usage-monitor/server/auth.py set-password admin
"""

import base64
import getpass
import hashlib
import hmac
import os
import secrets
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db  # noqa: E402

COOKIE = "cum_session"
ROUNDS = 310000
IDLE = timedelta(hours=12)
REMEMBER = timedelta(days=30)
WINDOW = 15 * 60
MAX_PER_IP = 5
MAX_PER_USER = 10           # per person from one address
MAX_PER_USER_ALL = 100      # per person from every address together (v4.67)
MIN_PASSWORD = 12

_fails = {}            # key -> [failure times]
_lock = threading.Lock()


def enabled():
    return os.environ.get("CUM_AUTH", "on") != "off"


def cookie_secure():
    return os.environ.get("CUM_COOKIE_SECURE", "1") != "0"


# --------------------------------------------------------------------------
# passwords
# --------------------------------------------------------------------------

def hash_password(password, salt=None, rounds=ROUNDS):
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return "pbkdf2_sha256$%d$%s$%s" % (rounds, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def check_password(password, stored):
    try:
        algo, rounds, salt, want = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt), int(rounds))
        return hmac.compare_digest(base64.b64encode(dk).decode(), want)
    except Exception:
        return False


def set_password(conn, username, password):
    if len(password) < MIN_PASSWORD:
        raise ValueError("use at least %d characters" % MIN_PASSWORD)
    with conn:
        conn.execute("INSERT INTO admins(username, pw_hash, updated_at) VALUES(?,?,?) "
                     "ON CONFLICT(username) DO UPDATE SET pw_hash=excluded.pw_hash, updated_at=excluded.updated_at",
                     (username, hash_password(password), db.now_iso()))


def bootstrap(conn):
    """Tests and first installs: CUM_ADMIN_BOOTSTRAP="user:password" creates
    the admin when there is none yet. Ignored once an admin exists."""
    spec = os.environ.get("CUM_ADMIN_BOOTSTRAP")
    if not spec or ":" not in spec:
        return
    if conn.execute("SELECT 1 FROM admins").fetchone():
        return
    user, pw = spec.split(":", 1)
    set_password(conn, user, pw)


def has_admin(conn):
    return conn.execute("SELECT 1 FROM admins").fetchone() is not None


# --------------------------------------------------------------------------
# lockout
# --------------------------------------------------------------------------

def _recent(key, now):
    return [t for t in _fails.get(key, []) if now - t < WINDOW]


def locked_for(ip, username):
    """Seconds until another attempt is allowed (0 = allowed)."""
    now = time.time()
    with _lock:
        waits = []
        u = username.lower()
        for key, limit in (("ip:" + ip, MAX_PER_IP), ("user:" + u + "|" + ip, MAX_PER_USER), ("user:" + u, MAX_PER_USER_ALL)):
            ts = _recent(key, now)
            _fails[key] = ts
            if len(ts) >= limit:
                waits.append(int(WINDOW - (now - ts[-limit])) + 1)
        return max(waits) if waits else 0


def _note_failure(ip, username):
    now = time.time()
    with _lock:
        u = username.lower()
        for key in ("ip:" + ip, "user:" + u + "|" + ip, "user:" + u):
            _fails[key] = _recent(key, now) + [now]


def _clear_failures(ip, username):
    with _lock:
        _fails.pop("ip:" + ip, None)
        _fails.pop("user:" + username.lower() + "|" + ip, None)


def reset_lockouts():
    with _lock:
        _fails.clear()


# --------------------------------------------------------------------------
# sessions
# --------------------------------------------------------------------------

_DUMMY = []


def _dummy_hash():
    """A hash made once, checked against for a name that doesn't exist: the same time as a wrong password."""
    if not _DUMMY:
        _DUMMY.append(hash_password(secrets.token_urlsafe(16), rounds=ROUNDS))
    return _DUMMY[0]


def _digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def login(conn, username, password, remember, ip, user_agent):
    """-> (token, error, retry_after). The same error for an unknown user
    and a wrong password, so names can't be probed."""
    username = (username if isinstance(username, str) else "").strip()     # (v4.69) a list / number: just wrong
    password = password if isinstance(password, str) else ""
    wait = locked_for(ip, username)
    if wait:
        return None, "locked", wait
    row = conn.execute("SELECT * FROM admins WHERE username=?", (username,)).fetchone()
    if not row or not check_password(password or "", row["pw_hash"]):
        if not row:
            check_password(password or "", _dummy_hash())   # one check, like a real one (v4.69: hashing + checking took 2x)
        _note_failure(ip, username)
        return None, "wrong", locked_for(ip, username)
    _clear_failures(ip, username)
    if "active" in row.keys() and row["active"] is not None and not row["active"]:
        return None, "off", 0            # this sign-in is switched off (admins.active = 0)
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + (REMEMBER if remember else IDLE)
    with conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (db.iso(now),))
        conn.execute("INSERT INTO sessions(token_hash, username, created_at, expires_at, last_seen, ip, user_agent, remember) "
                     "VALUES(?,?,?,?,?,?,?,?)", (_digest(token), username, db.iso(now), db.iso(expires), db.iso(now),
                                                 ip, (user_agent or "")[:200], 1 if remember else 0))
    return token, None, 0


def session(conn, token):
    """The signed-in admin's name for this cookie, or None. Slides the 12-hour
    window forward on use (not past 30 days for "keep me signed in")."""
    if not token:
        return None
    row = conn.execute("SELECT username, expires_at, remember FROM sessions WHERE token_hash=?",
                       (_digest(token),)).fetchone()
    if not row:
        return None
    now = datetime.now(timezone.utc)
    if db.parse(row["expires_at"]) <= now:
        with conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token),))
        return None
    if not row["remember"]:
        with conn:
            conn.execute("UPDATE sessions SET expires_at=?, last_seen=? WHERE token_hash=?",
                         (db.iso(now + IDLE), db.iso(now), _digest(token)))
    return row["username"]


def sessions_of(conn, username, current_token):
    out = []
    for r in conn.execute("SELECT token_hash, created_at, last_seen, expires_at, ip, user_agent, remember FROM sessions "
                          "WHERE username=? AND expires_at > ? ORDER BY last_seen DESC", (username, db.now_iso())):
        out.append({"id": r["token_hash"][:16], "created_at": r["created_at"], "last_seen": r["last_seen"],
                    "expires_at": r["expires_at"], "ip": r["ip"], "user_agent": r["user_agent"],
                    "remember": bool(r["remember"]), "current": r["token_hash"] == _digest(current_token or "")})
    return out


def end_other_sessions(conn, username, current_token):
    with conn:
        return conn.execute("DELETE FROM sessions WHERE username=? AND token_hash != ?",
                            (username, _digest(current_token or ""))).rowcount


def logout(conn, token):
    if token:
        with conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token),))


def change_password(conn, username, current, new, keep_token):
    row = conn.execute("SELECT pw_hash FROM admins WHERE username=?", (username,)).fetchone()
    if not row or not check_password(current or "", row["pw_hash"]):
        return "the current password is wrong"
    if len(new or "") < MIN_PASSWORD:
        return "use at least %d characters" % MIN_PASSWORD
    set_password(conn, username, new)
    with conn:   # sign out everywhere else
        conn.execute("DELETE FROM sessions WHERE username=? AND token_hash != ?", (username, _digest(keep_token or "")))
    return None


def cookie_header(token, remember):
    parts = ["%s=%s" % (COOKIE, token), "Path=/", "HttpOnly", "SameSite=Strict"]
    if remember:
        parts.append("Max-Age=%d" % int(REMEMBER.total_seconds()))
    if cookie_secure():
        parts.append("Secure")
    return "; ".join(parts)


def clear_cookie_header():
    parts = ["%s=" % COOKIE, "Path=/", "HttpOnly", "SameSite=Strict", "Max-Age=0"]
    if cookie_secure():
        parts.append("Secure")
    return "; ".join(parts)


def token_from(cookie_text):
    for part in (cookie_text or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE and v:
            return v
    return None


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------

def main(argv):
    if len(argv) < 2 or argv[0] != "set-password":
        print(__doc__)
        return 2
    db.init()
    conn = db.connect()
    pw = sys.stdin.readline().rstrip("\n") if not sys.stdin.isatty() else getpass.getpass("New password for %s: " % argv[1])
    if sys.stdin.isatty() and getpass.getpass("Again: ") != pw:
        print("The two passwords differ; nothing changed.")
        return 1
    try:
        set_password(conn, argv[1], pw)
    except ValueError as exc:
        print("Not changed: %s." % exc)
        return 1
    with conn:
        conn.execute("DELETE FROM sessions WHERE username=?", (argv[1],))
    print("Password set for %s; existing sign-ins ended." % argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
