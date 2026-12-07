"""SQLite storage and the limit-calibration maths.

The hard problem this schema exists to solve: Claude Code records exact token
counts per message locally on each device, but the plan-limit percentages it
reports are ACCOUNT-WIDE and are not published in token terms. So no single
device can answer "how much of the weekly limit did I personally use".

The way out is calibration. We log two streams:

  usage_events   - exact tokens, attributed to a device (ground truth, local)
  limit_snapshot - the account-wide percentages at a point in time

Within one window instance (identified by its reset time) percent_used rises
monotonically from 0. Fit percent against cumulative weighted tokens and the
slope is "percent of the limit per weighted token" - the conversion factor
that is otherwise unobtainable. Intervals where only one device was active
give the cleanest fit, so those are preferred.

Once the slope is known, a device's own share is slope * its own tokens, and
anything the account burned that local tokens cannot explain is the RESIDUAL:
the other devices.
"""

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

DB_PATH = os.environ.get(
    "CUM_DB",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "usage.db"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id   TEXT PRIMARY KEY,
    label       TEXT,
    platform    TEXT,
    first_seen  TEXT,
    last_seen   TEXT
);

-- msg_id is the Anthropic message id, globally unique per request, which
-- makes ingest idempotent: re-shipping a file or losing the offset state
-- cannot double count.
CREATE TABLE IF NOT EXISTS usage_events (
    msg_id       TEXT PRIMARY KEY,
    device_id    TEXT NOT NULL,
    session_id   TEXT,
    project      TEXT,
    cwd          TEXT,
    ts           TEXT NOT NULL,        -- ISO-8601 UTC
    model        TEXT,
    input_tokens      INTEGER DEFAULT 0,
    cache_write       INTEGER DEFAULT 0,
    cache_read        INTEGER DEFAULT 0,
    output_tokens     INTEGER DEFAULT 0,
    thinking_tokens   INTEGER DEFAULT 0,
    service_tier TEXT,
    raw_total    INTEGER DEFAULT 0,
    weighted     REAL DEFAULT 0,
    usd          REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_usage_ts     ON usage_events(ts);
CREATE INDEX IF NOT EXISTS ix_usage_device ON usage_events(device_id, ts);
CREATE INDEX IF NOT EXISTS ix_usage_model  ON usage_events(model);

-- One row per limit window per snapshot. resets_at identifies the window
-- INSTANCE, so grouping by it keeps a reset from looking like a drop.
-- label_key and resets_at are NORMALISED (see norm_label / norm_reset): the
-- same window must group together whether the label arrived as
-- "Weekly . all models" or "Weekly - all models", and whether the reset time
-- carried milliseconds or not. Without that, one window forks into several
-- and every fit is computed on a fragment.
CREATE TABLE IF NOT EXISTS limit_snapshots (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id    TEXT NOT NULL,
    captured_at  TEXT NOT NULL,
    plan         TEXT,
    label        TEXT NOT NULL,        -- as reported, for display
    label_key    TEXT NOT NULL,        -- normalised, for grouping
    kind         TEXT,                 -- '5h' | 'weekly' | 'weekly_model' | 'other'
    percent_used REAL,
    resets_at    TEXT,                 -- normalised to whole minutes
    UNIQUE(device_id, captured_at, label_key)
);
CREATE INDEX IF NOT EXISTS ix_snap_window ON limit_snapshots(label_key, resets_at, captured_at);

CREATE TABLE IF NOT EXISTS ingest_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT,
    at          TEXT,
    events_sent INTEGER,
    events_new  INTEGER
);

-- A Claude subscription. Plan limits are per ACCOUNT, and one account can be
-- signed in on several devices, so accounts - not devices - own the limit
-- windows. account_id is the Claude account uuid the agent reads from
-- ~/.claude.json.
CREATE TABLE IF NOT EXISTS accounts (
    account_id  TEXT PRIMARY KEY,
    email       TEXT,
    name        TEXT,
    plan        TEXT,
    first_seen  TEXT,
    last_seen   TEXT
);

-- Private read-only links, one person = one laptop: /me/<token> shows only
-- that laptop's numbers. A new link revokes the previous one.
CREATE TABLE IF NOT EXISTS share_links (
    token       TEXT PRIMARY KEY,
    device_id   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    revoked_at  TEXT,
    last_used   TEXT
);
CREATE INDEX IF NOT EXISTS ix_share_device ON share_links(device_id);

-- The admin sign-in (server/auth.py): password hashes and sessions (only a
-- hash of each session token is kept).
CREATE TABLE IF NOT EXISTS admins (
    username    TEXT PRIMARY KEY,
    pw_hash     TEXT NOT NULL,
    updated_at  TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    username    TEXT NOT NULL,
    created_at  TEXT,
    expires_at  TEXT NOT NULL,
    last_seen   TEXT,
    ip          TEXT,
    user_agent  TEXT,
    remember    INTEGER DEFAULT 0
);

-- Admin settings (key/value), e.g. budget_weekly / budget_5h: the admin's own
-- Pro plan budget in API-equivalent $, overriding the learned one.
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT
);

-- Permanently deleted by the admin, for good: a blocked laptop's agent is
-- refused and a blocked account's data is dropped at ingest, so neither
-- comes back. Not shown in the app. (A laptop reinstalled from scratch gets
-- a new id and appears as a new laptop. Undoing a block is a manual SQL
-- step: DELETE FROM blocked WHERE kind=? AND id=?.)
CREATE TABLE IF NOT EXISTS blocked (
    kind        TEXT NOT NULL,          -- 'device' | 'account'
    id          TEXT NOT NULL,
    label       TEXT,
    blocked_at  TEXT NOT NULL,
    PRIMARY KEY (kind, id)
);

-- The desktop app's own samples of an account's plan usage (agent 3.3+,
-- agent/planusage.py): weekly % and 5-hour %, about every 15 minutes while
-- the app runs. No reset time - server/planusage.py works the windows out.
CREATE TABLE IF NOT EXISTS plan_usage (
    account_id  TEXT NOT NULL,
    device_id   TEXT NOT NULL,
    t           TEXT NOT NULL,
    five_hour   REAL,
    seven_day   REAL,
    received_at TEXT,
    UNIQUE(account_id, device_id, t)
);
CREATE INDEX IF NOT EXISTS ix_plan_usage ON plan_usage(account_id, t);

-- an account's plan as Claude reports it, each time it changes (2026-11-05):
-- the History page sizes past weeks by the plan the account had then
CREATE TABLE IF NOT EXISTS plan_changes (
    account_id  TEXT NOT NULL,
    at          TEXT NOT NULL,
    old_plan    TEXT,
    new_plan    TEXT
);

-- the admin's read / hidden notifications (2026-11-15), by a note's stable key
CREATE TABLE IF NOT EXISTS notice_marks (
    username    TEXT NOT NULL,
    key         TEXT NOT NULL,
    state       TEXT NOT NULL,      -- read | hidden
    at          TEXT,
    PRIMARY KEY (username, key)
);
"""

# Columns added after the first release. CREATE TABLE IF NOT EXISTS never
# alters an existing table, so these are added by migrate() on startup.
_ADDED_COLUMNS = [
    ("devices", "account_id", "TEXT"),
    ("usage_events", "account_id", "TEXT"),
    ("usage_events", "entrypoint", "TEXT"),
    ("usage_events", "acct_src", "TEXT"),        # session | log (certain) | guess (agent 3.3.4+)
    ("devices", "desktop_diag", "TEXT"),          # JSON: what the agent sees of the desktop app's usage record (3.3.2+)      # claude-desktop | cli | claude-vscode | sdk-... (agent 3.3.1+)
    ("limit_snapshots", "account_id", "TEXT"),
    # last time the device's status line ran, and whether it carried limits
    ("devices", "capture_at", "TEXT"),
    ("devices", "capture_limits", "INTEGER"),
    # agent v3 reports itself, so the app can show who needs an update
    ("devices", "agent_version", "TEXT"),
    ("devices", "agent_os", "TEXT"),
    ("devices", "agent_python", "TEXT"),
    ("devices", "agent_error", "TEXT"),
    ("devices", "agent_health", "TEXT"),
    ("devices", "deleted_use", "TEXT"),           # JSON: use sent for permanently deleted accounts (2026-10-28)
    ("devices", "resend_token", "TEXT"),          # set: the agent sends its whole history again once (3.3.10+)
    ("devices", "restored_at", "TEXT"),           # the setup was run again on a removed / deleted laptop ...
    ("devices", "restored_from", "TEXT"),         # ... "removed" or "deleted"
    ("devices", "restored_after", "TEXT"),        # ... and when that had been done
    ("accounts", "restored_at", "TEXT"),          # a deleted account that came back by itself ...
    ("accounts", "restored_by", "TEXT"),          # ... the laptop that used it again
    ("accounts", "deleted_at", "TEXT"),           # ... and when it had been deleted          # JSON: previous run, who started it, scheduled task (3.3.9+)
    # a plan set by a person on the account page (wins over detection)
    ("accounts", "tier_override", "TEXT"),
    # name given in the app; agents send their own label on every report,
    # so a rename must not live in `label`
    ("devices", "display_name", "TEXT"),
    # removed by the admin: hidden everywhere, history still counts; a
    # removed laptop's agent is refused at ingest until it is restored
    ("devices", "hidden_at", "TEXT"),
    ("accounts", "hidden_at", "TEXT"),
    # agent 3.1 fetches its own private link: a secret the laptop made on its
    # first request (only its hash is kept), and the admin's "link off" switch
    ("devices", "secret_hash", "TEXT"),
    ("devices", "link_off", "INTEGER"),
    # organizations and roles (2026-11-02): the organization an account is in;
    # who signs in: role owner (sees every organization) / admin (one
    # organization) / user (the pages its admin allows), on or off
    ("accounts", "org_id", "TEXT"),
    ("admins", "role", "TEXT"),
    ("admins", "org_id", "TEXT"),
    ("admins", "pages", "TEXT"),
    ("admins", "active", "INTEGER"),
    ("admins", "full_name", "TEXT"),
    ("admins", "hide_fable", "INTEGER"),
    ("admins", "created_by", "TEXT"),
    ("admins", "laptops", "TEXT"),
    ("admins", "group_id", "TEXT"),               # the user's group (2026-11-15); pages = extras on top
    ("admins", "data_scope", "TEXT"),             # own | org | accounts, for a user in no group
    ("admins", "data_accounts", "TEXT"),
    ("admins", "laptops_off", "TEXT"),            # JSON: laptops named like the person but unticked (2026-11-18)          # JSON account ids (data_scope = accounts)                # JSON: the laptops a person's "My usage" shows (2026-11-03)
    ("usage_events", "notice", "TEXT"),           # Claude Code's "limit reached" notice text (agent 3.3.16, 2026-11-04)
    # a weekly reset the owner / an admin knows (ISO time of one reset; it
    # repeats every 7 days) - for an account whose reset Claude wasn't read close to
    ("accounts", "weekly_reset", "TEXT"),
    ("accounts", "weekly_reset_by", "TEXT"),
    # its agent / desktop-app notes kept off Health (the owner's own PC, 2026-11-04)
    ("devices", "notes_hidden", "INTEGER"),
]

_ADDED_INDEXES = """
CREATE INDEX IF NOT EXISTS ix_usage_account ON usage_events(account_id, ts);
CREATE INDEX IF NOT EXISTS ix_snap_account  ON limit_snapshots(account_id, kind, captured_at);
"""

# How long each window kind covers, used to derive the window start from its
# reset time.
WINDOW_SPAN = {
    "5h": timedelta(hours=5),
    "weekly": timedelta(days=7),
    "weekly_model": timedelta(days=7),
}


def norm_label(label: str) -> str:
    """Collapse a window label to a grouping key.

    The app renders "Weekly · all models" with a middle dot; a hand-typed
    snapshot may use a hyphen or a period. Keep letters and digits, turn
    everything else into single spaces.
    """
    out = []
    prev_sep = False
    for ch in (label or "").lower():
        if ch.isalnum():
            out.append(ch)
            prev_sep = False
        elif not prev_sep:
            out.append(" ")
            prev_sep = True
    return "".join(out).strip()


def norm_reset(ts):
    """Round a reset time to whole minutes so sub-second drift cannot fork a window."""
    if not ts:
        return None
    try:
        dt = parse(ts)
    except Exception:
        return ts
    if dt.second >= 30:
        dt = dt + timedelta(minutes=1)
    return dt.replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:00Z")


def classify(label: str) -> str:
    low = label.lower()
    if "5-hour" in low or "5 hour" in low or low.startswith("5h"):
        return "5h"
    if "weekly" in low and ("all models" in low or low.strip() == "weekly"):
        return "weekly"
    if "weekly" in low:
        return "weekly_model"
    return "other"


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init():
    conn = connect()
    with conn:
        conn.executescript(SCHEMA)
    migrate(conn)
    conn.close()


def migrate(conn):
    """Bring an older database up to the current schema. Idempotent."""
    with conn:
        for table, col, typ in _ADDED_COLUMNS:
            have = {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}
            if col not in have:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, typ))
        conn.executescript(_ADDED_INDEXES)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(ts: str) -> datetime:
    if not ts:
        return None
    if ts[-1] == "Z":
        try:
            # (v4.71) the usual form, directly: the same datetime as below, a few times faster
            return datetime.fromisoformat(ts[:-1]).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


# --------------------------------------------------------------------------
# writes
# --------------------------------------------------------------------------

def upsert_account(conn, account, current=True):
    """Record the account a device reports. Returns its id, or None.

    `account` is {id, email, name, plan} as the agent sends it; older agents
    send nothing, and their devices stay unassigned until they update.
    `current` is False for the accounts a laptop only used before (its account
    log): the plan there is what the laptop saw back then, so it fills in an
    unknown plan but never replaces one (2026-11-10: a laptop that once used
    cobalt kept sending its old "Pro" and the plan flipped Pro / Ultra every
    minute, which moved the Pro budget $2,666 <-> $12,839 for every account).
    """
    if not isinstance(account, dict) or not account.get("id"):
        return None
    if blocked(conn, "account", account["id"]):
        return None                         # permanently deleted by the admin
    ts = now_iso()
    with conn:
        old = conn.execute("SELECT plan FROM accounts WHERE account_id=?", (account["id"],)).fetchone()
        if not current and old and old[0]:
            account = dict(account, plan=None)
        if old and old[0] and account.get("plan") and account["plan"] != old[0]:
            conn.execute("INSERT INTO plan_changes(account_id, at, old_plan, new_plan) VALUES(?,?,?,?)",
                         (account["id"], ts, old[0], account["plan"]))
        conn.execute(
            """INSERT INTO accounts(account_id,email,name,plan,first_seen,last_seen)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(account_id) DO UPDATE SET
                 last_seen=excluded.last_seen,
                 email=COALESCE(excluded.email, accounts.email),
                 name=COALESCE(excluded.name, accounts.name),
                 plan=COALESCE(excluded.plan, accounts.plan)""",
            (account["id"], account.get("email"), account.get("name"), account.get("plan"), ts, ts),
        )
    return account["id"]


def upsert_device(conn, device_id, label=None, platform=None, account_id=None, capture=None, agent=None, desktop=None):
    """`account_id` is the account the device is signed in to NOW."""
    ts = now_iso()
    with conn:
        # A NEW name from the laptop is a name the person entered in the setup
        # window: it replaces the admin's earlier rename (which otherwise wins,
        # since agents send their name on every report). 2026-10-28.
        if label:
            old = conn.execute("SELECT label FROM devices WHERE device_id=?", (device_id,)).fetchone()
            if old and old[0] and old[0] != label:
                conn.execute("UPDATE devices SET display_name=NULL WHERE device_id=?", (device_id,))
        conn.execute(
            """INSERT INTO devices(device_id,label,platform,first_seen,last_seen,account_id)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(device_id) DO UPDATE SET
                 last_seen=excluded.last_seen,
                 label=COALESCE(excluded.label, devices.label),
                 platform=COALESCE(excluded.platform, devices.platform),
                 account_id=COALESCE(excluded.account_id, devices.account_id)""",
            (device_id, label, platform, ts, ts, account_id),
        )
        if isinstance(capture, dict) and capture.get("at"):
            conn.execute(
                "UPDATE devices SET capture_at=?, capture_limits=? WHERE device_id=?",
                (capture["at"], 1 if capture.get("has_rate_limits") else 0, device_id),
            )
        if isinstance(desktop, dict):
            conn.execute("UPDATE devices SET desktop_diag=? WHERE device_id=?",
                         (json.dumps({k: desktop[k] for k in list(desktop)[:20]})[:2000], device_id))
        if isinstance(agent, dict) and agent.get("version"):
            conn.execute(
                "UPDATE devices SET agent_version=?, agent_os=?, agent_python=?, agent_error=? WHERE device_id=?",
                (str(agent.get("version"))[:20], str(agent.get("os") or "")[:80],
                 str(agent.get("python") or "")[:20], (agent.get("last_update_error") or None), device_id),
            )
            if isinstance(agent.get("health"), dict):
                conn.execute("UPDATE devices SET agent_health=? WHERE device_id=?",
                             (json.dumps(agent["health"])[:2000], device_id))
        if account_id:
            # History shipped before this device reported an account (older
            # agent) belongs to the account it is signed in to now.
            conn.execute(
                "UPDATE usage_events SET account_id=? WHERE device_id=? AND account_id IS NULL",
                (account_id, device_id),
            )


def insert_events(conn, device_id, events, account_id=None):
    """Idempotent bulk insert. Returns how many rows were actually new.

    Each event may carry its own `account_id` - the account signed in when
    that message was sent, which the agent works out from its account log.
    `account_id` here is only the fallback for events that don't.

    The new-row count comes from `total_changes` rather than COUNT(*) before
    and after: COUNT(*) is a full scan of the table, which is unnoticeable at
    ten thousand rows and a real cost per ingest batch at ten million.
    """
    before = conn.total_changes
    rows = []
    for e in events:
        rows.append((
            e["msg_id"], device_id, e.get("session_id"), e.get("project"),
            e.get("cwd"), e["ts"], e.get("model"),
            e.get("input_tokens", 0), e.get("cache_write", 0),
            e.get("cache_read", 0), e.get("output_tokens", 0),
            e.get("thinking_tokens", 0), e.get("service_tier"),
            e.get("raw_total", 0), e.get("weighted", 0.0), e.get("usd", 0.0),
            e.get("account_id") or account_id,
            (str(e.get("entrypoint"))[:40] if e.get("entrypoint") else None),
            (e.get("acct_src") if e.get("acct_src") in ("session", "log", "guess") else None),
            (str(e.get("notice"))[:200] if e.get("notice") else None),
        ))
    with conn:
        conn.executemany(
            """INSERT OR IGNORE INTO usage_events
               (msg_id,device_id,session_id,project,cwd,ts,model,
                input_tokens,cache_write,cache_read,output_tokens,
                thinking_tokens,service_tier,raw_total,weighted,usd,account_id,entrypoint,acct_src,notice)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
    new = conn.total_changes - before
    # The sending device knows best which account each of ITS messages
    # belongs to; a newer agent re-sending history fixes older attributions.
    apps = [(str(e["entrypoint"])[:40], e["msg_id"], device_id) for e in events if e.get("entrypoint")]
    if apps:                            # messages sent again by a newer agent learn their program
        with conn:
            conn.executemany("UPDATE usage_events SET entrypoint=? WHERE msg_id=? AND device_id=? AND entrypoint IS NULL", apps)
    notes = [(str(e["notice"])[:200], e["msg_id"], device_id) for e in events if e.get("notice")]
    if notes:                           # notices sent again by a 3.3.16 agent for messages already here
        with conn:
            conn.executemany("UPDATE usage_events SET notice=? WHERE msg_id=? AND device_id=? AND notice IS NULL", notes)
        notice_readings(conn, device_id, events, account_id)
    srcs = [(e["acct_src"], e["msg_id"], device_id) for e in events if e.get("acct_src") in ("session", "log", "guess")]
    if srcs:                            # ...and how their account is known
        with conn:
            conn.executemany("UPDATE usage_events SET acct_src=? WHERE msg_id=? AND device_id=? AND acct_src IS NOT ?",
                             [(a, m, d, a) for a, m, d in srcs])
    fixes = [(e["account_id"], e["msg_id"], device_id, e["account_id"])
             for e in events if e.get("account_id")]
    if fixes:
        with conn:
            conn.executemany(
                "UPDATE usage_events SET account_id=? WHERE msg_id=? AND device_id=? AND account_id IS NOT ?",
                fixes,
            )
    with conn:
        conn.execute(
            "INSERT INTO ingest_log(device_id,at,events_sent,events_new) VALUES(?,?,?,?)",
            (device_id, now_iso(), len(rows), new),
        )
    return new


def notice_readings(conn, device_id, events, account_id=None):
    """Each "limit reached" notice -> a reading at 100% with its exact reset
    (server/notices.py). Idempotent: one row per laptop, time and limit."""
    import notices
    for e in events:
        if not e.get("notice"):
            continue
        try:
            at = parse(e["ts"])
        except (KeyError, ValueError, TypeError):
            continue
        r = notices.reading(e["notice"], at)
        if not r:
            continue
        insert_snapshot(conn, device_id, iso(at), None,
                        [{"label": r["label"], "percentUsed": 100, "resetsAt": iso(r["resets_at"])}],
                        account_id=e.get("account_id") or account_id)


def insert_plan_usage(conn, device_id, samples):
    """Store desktop-app plan-usage samples ({t, account_id, five_hour,
    seven_day}); repeats are ignored. Returns how many were new."""
    rows = []
    for s in samples:
        aid = s.get("account_id")
        if not aid or not s.get("t"):
            continue
        vals = []
        for k in ("five_hour", "seven_day"):
            v = s.get(k)
            vals.append(float(v) if isinstance(v, (int, float)) and 0 <= v <= 1000 else None)
        if vals == [None, None]:
            continue
        rows.append((aid, device_id, iso(parse(s["t"])), vals[0], vals[1], now_iso()))
    before = conn.total_changes
    with conn:
        conn.executemany("INSERT OR IGNORE INTO plan_usage(account_id, device_id, t, five_hour, seven_day, received_at) "
                         "VALUES(?,?,?,?,?,?)", rows)
    return conn.total_changes - before


def insert_snapshot(conn, device_id, captured_at, plan, windows, account_id=None):
    """windows: [{label, percentUsed, resetsAt}] as get_usage returns them."""
    with conn:
        for w in windows:
            label = w.get("label") or "?"
            conn.execute(
                """INSERT OR IGNORE INTO limit_snapshots
                   (device_id,captured_at,plan,label,label_key,kind,percent_used,resets_at,account_id)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (device_id, captured_at, plan, label, norm_label(label), classify(label),
                 w.get("percentUsed"), norm_reset(w.get("resetsAt")), account_id),
            )


# --------------------------------------------------------------------------
# calibration
# --------------------------------------------------------------------------

def window_start(kind: str, resets_at: str):
    span = WINDOW_SPAN.get(kind)
    r = parse(resets_at)
    if not span or not r:
        return None
    return r - span


def weighted_between(conn, start_iso, end_iso, device_id=None):
    q = "SELECT COALESCE(SUM(weighted),0) w, COUNT(DISTINCT device_id) d FROM usage_events WHERE ts > ? AND ts <= ?"
    args = [start_iso, end_iso]
    if device_id:
        q += " AND device_id = ?"
        args.append(device_id)
    row = conn.execute(q, args).fetchone()
    return row["w"], row["d"]


def calibrate(conn, kind="weekly"):
    """Estimate percent-of-limit per weighted token for a window kind.

    For every window instance we have snapshots for, fit percent_used against
    cumulative weighted tokens since that window opened, forcing the line
    through the origin (an empty window is 0% used by definition):

        slope = sum(x*y) / sum(x*x)

    Least squares across all snapshots in the window beats dividing one
    interval, because the reported percentages are integers - a single 1%
    tick is far too coarse to divide by.
    """
    rows = conn.execute(
        """SELECT label, label_key, kind, resets_at, captured_at, percent_used, device_id
           FROM limit_snapshots WHERE kind = ? AND resets_at IS NOT NULL
           ORDER BY resets_at, captured_at""",
        (kind,),
    ).fetchall()

    windows = {}
    for r in rows:
        windows.setdefault((r["label_key"], r["resets_at"]), []).append(r)

    fits = []
    for (label_key, resets_at), snaps in windows.items():
        label = snaps[0]["label"]
        start = window_start(kind, resets_at)
        if not start:
            continue
        start_s = iso(start)
        sxy = sxx = 0.0
        points = 0
        max_pct = 0.0
        devices_seen = set()
        for s in snaps:
            x, _ = weighted_between(conn, start_s, s["captured_at"])
            y = s["percent_used"] or 0.0
            if x <= 0:
                continue
            sxy += x * y
            sxx += x * x
            points += 1
            max_pct = max(max_pct, y)
        # which devices actually produced tokens inside this window
        last = max(s["captured_at"] for s in snaps)
        dev_rows = conn.execute(
            "SELECT DISTINCT device_id FROM usage_events WHERE ts > ? AND ts <= ?",
            (start_s, last),
        ).fetchall()
        devices_seen = {d["device_id"] for d in dev_rows}
        if sxx <= 0 or points == 0:
            continue
        fits.append({
            "label": label,
            "resets_at": resets_at,
            "window_start": start_s,
            "slope": sxy / sxx,            # percent per weighted token
            "points": points,
            "max_percent": max_pct,
            "devices_with_usage": len(devices_seen),
            "solo": len(devices_seen) <= 1,
        })

    solo = [f for f in fits if f["solo"] and f["max_percent"] >= 2]
    pool = solo or [f for f in fits if f["max_percent"] >= 2] or fits
    # weight each fit by how far through the window it got: a window observed
    # at 31% constrains the slope far better than one observed at 2%.
    tw = sum(f["max_percent"] for f in pool) or 1.0
    slope = sum(f["slope"] * f["max_percent"] for f in pool) / tw if pool else None

    enrolled = conn.execute("SELECT COUNT(*) c FROM devices").fetchone()["c"]

    return {
        "kind": kind,
        "slope_percent_per_weighted_token": slope,
        "weighted_tokens_per_percent": (1.0 / slope) if slope else None,
        "implied_full_budget_weighted": (100.0 / slope) if slope else None,
        "fits": sorted(fits, key=lambda f: f["resets_at"], reverse=True),
        "basis": "solo-device windows" if solo else ("mixed windows" if pool else "none"),
        "enrolled_devices": enrolled,
        "confidence": _confidence(pool, enrolled),
        "caveat": _caveat(enrolled),
    }


def _confidence(pool, enrolled):
    """How much the slope can be trusted.

    The ceiling while only one device is enrolled is deliberately low. A
    single reporting device makes the fit look perfect - it absorbs 100% of
    the account's usage by construction - but that is an artefact, not a
    measurement: an unenrolled device burning the same limit is
    indistinguishable from this device burning more. Until a second device
    ships data, the slope is an UPPER BOUND on tokens-per-percent and the
    device's share is an upper bound on its own contribution.
    """
    if not pool:
        return "none"
    best = max(f["max_percent"] for f in pool)
    all_solo = all(f["solo"] for f in pool)
    if enrolled <= 1:
        return "unverified"
    if best >= 25 and all_solo:
        return "good"
    if best >= 10:
        return "fair"
    return "weak"


def _caveat(enrolled):
    if enrolled <= 1:
        return ("Only one device is enrolled, so the account total is attributed to it "
                "entirely and the residual is 0 by construction. Enrol the other devices "
                "before reading per-device shares as fact.")
    return None


def current_window(conn, kind="weekly"):
    """The newest snapshot for a window kind, plus per-device attribution.

    Reported percent is account-wide. Local tokens explain some of it; the
    rest is other devices.
    """
    snap = conn.execute(
        """SELECT * FROM limit_snapshots WHERE kind = ?
           ORDER BY captured_at DESC, id DESC LIMIT 1""",
        (kind,),
    ).fetchone()
    if not snap:
        return None
    start = window_start(kind, snap["resets_at"])
    start_s = iso(start) if start else None
    cal = calibrate(conn, kind)
    slope = cal["slope_percent_per_weighted_token"]

    per_device = []
    if start_s:
        rows = conn.execute(
            """SELECT u.device_id, COALESCE(d.label,u.device_id) label,
                      SUM(u.weighted) w, SUM(u.raw_total) raw,
                      SUM(u.usd) usd, COUNT(*) msgs
                 FROM usage_events u LEFT JOIN devices d USING(device_id)
                WHERE u.ts > ? AND u.ts <= ?
             GROUP BY u.device_id ORDER BY w DESC""",
            (start_s, snap["captured_at"]),
        ).fetchall()
        for r in rows:
            per_device.append({
                "device_id": r["device_id"],
                "label": r["label"],
                "weighted": r["w"],
                "raw": r["raw"],
                "usd": r["usd"],
                "messages": r["msgs"],
                "percent_of_limit": (slope * r["w"]) if slope else None,
            })

    explained = sum(d["percent_of_limit"] or 0 for d in per_device) if slope else 0
    reported = snap["percent_used"] or 0
    residual = (reported - explained) if slope else None

    return {
        "kind": kind,
        "label": snap["label"],
        "plan": snap["plan"],
        "captured_at": snap["captured_at"],
        "resets_at": snap["resets_at"],
        "window_start": start_s,
        "reported_percent": reported,
        "explained_percent": explained if slope else None,
        "residual_percent": residual,
        "devices": per_device,
        "calibration": {
            "slope": slope,
            "confidence": cal["confidence"],
            "basis": cal["basis"],
            "enrolled_devices": cal["enrolled_devices"],
            "caveat": cal["caveat"],
            "weighted_tokens_per_percent": cal["weighted_tokens_per_percent"],
        },
    }


# --------------------------------------------------------------------------
# per-account limits
# --------------------------------------------------------------------------

def _fit_rate(intervals):
    """Least-squares fit of  dP = k * dT + b * dH,  k > 0, b >= 0.

    dP: rise of the account's percent between two readings; dT: tracked
    weighted tokens in between; dH: hours in between. b soaks up the
    untracked users (people on the account without the agent), treated as
    a steady background. Gaps in which the tracked device was idle pin b;
    gaps in which it worked hard pin k. Returns k, or None if the gaps
    can't separate the two (e.g. the tracked device worked in every gap at
    a steady rate).
    """
    if len(intervals) < 2:
        return None
    stt = sum(t * t for _, t, _ in intervals)
    shh = sum(h * h for _, _, h in intervals)
    sth = sum(t * h for _, t, h in intervals)
    spt = sum(p * t for p, t, _ in intervals)
    sph = sum(p * h for p, _, h in intervals)
    det = stt * shh - sth * sth
    if stt <= 0:
        return None
    if det > 1e-9 * stt * shh:
        k = (spt * shh - sph * sth) / det
        b = (sph * stt - spt * sth) / det
        if b < 0:                      # no background: all of it is tracked use
            k = spt / stt
        return k if k > 0 else None
    return None


def measure_rate(conn, account_ids, kind, target=None):
    """Percent of the limit per weighted token, measured from readings.

    Between two readings of one window the account's percent rises by dP,
    while the devices running the agent log dT weighted tokens. Computers
    without the agent (and claude.ai chat) also spend from the same limit,
    so dP/dT >= the true rate in every interval, with equality only when
    nobody untracked was active. The lowest ratios therefore come closest
    to the truth: we take the minimum, or the 20th percentile once there
    are enough intervals to have outliers.

    The window start counts as an implicit 0% reading. An interval that
    starts there covers the whole week so far and is the least clean; it is
    used only when no interval between two real readings exists, and the
    result is then flagged as an upper bound on tracked devices' share.

    `account_ids` lists accounts assumed to share one budget (same plan
    tier), so a clean interval on one calibrates all of them.
    """
    span = WINDOW_SPAN.get(kind)
    if not span:
        return None
    real, implicit = [], []
    gaps = []                                       # (dP, dT, dH) for `target`, for _fit_rate
    for aid in account_ids:
        snaps = conn.execute(
            """SELECT captured_at, percent_used, resets_at FROM limit_snapshots
                WHERE account_id = ? AND kind = ? AND resets_at IS NOT NULL
             ORDER BY captured_at""",
            (aid, kind),
        ).fetchall()
        windows = {}
        for s in snaps:
            windows.setdefault(s["resets_at"], []).append(s)
        for resets_at, rows in windows.items():
            start = parse(resets_at) - span
            # prefix sums of this account's tracked weighted tokens in the window
            ev = conn.execute(
                "SELECT ts, weighted FROM usage_events WHERE account_id = ? AND ts > ? AND ts <= ?"
                " ORDER BY ts", (aid, iso(start), rows[-1]["captured_at"]),
            ).fetchall()
            times, cum, acc = [], [], 0.0
            for e in ev:
                acc += e["weighted"] or 0
                times.append(e["ts"])
                cum.append(acc)

            def tokens_to(ts):
                lo, hi = 0, len(times)
                while lo < hi:                      # bisect_right on ISO strings
                    mid = (lo + hi) // 2
                    if times[mid] <= ts:
                        lo = mid + 1
                    else:
                        hi = mid
                return cum[lo - 1] if lo else 0.0

            pts = [(iso(start), 0.0, True)]
            for r in rows:
                p = r["percent_used"]
                if p is None or p < pts[-1][1]:
                    continue                        # a percent never falls inside one window
                pt = (r["captured_at"], float(p), False)
                # Of a run of equal readings only the first and last matter (the
                # tightest interval ends at the first, starts at the last), so
                # drop the middle ones: a busy terminal logs hundreds per day.
                if len(pts) >= 2 and pts[-1][1] == pts[-2][1] == pt[1] and not pts[-2][2]:
                    pts[-1] = pt
                else:
                    pts.append(pt)
            if aid == target and resets_at == windows_latest(windows):
                for (ta, pa, _), (tb, pb, _) in zip(pts, pts[1:]):
                    hours = (parse(tb) - parse(ta)).total_seconds() / 3600.0
                    if hours > 0:
                        gaps.append((pb - pa, tokens_to(tb) - tokens_to(ta), hours))
            for i in range(len(pts)):
                for j in range(i + 1, len(pts)):
                    dp = pts[j][1] - pts[i][1]
                    whole = pts[i][1].is_integer() and pts[j][1].is_integer()
                    # whole-number readings are rounded: need a wider step
                    if dp < (2.0 if whole else 1.0):
                        continue
                    dt = tokens_to(pts[j][0]) - tokens_to(pts[i][0])
                    if dt > 0:
                        (implicit if pts[i][2] else real).append(dp / dt)
                    break
    use = real or implicit
    if not use:
        return None
    use.sort()
    bound = use[0] if len(use) < 5 else use[int(len(use) * 0.2)]
    fit = _fit_rate(gaps)
    if fit and fit < bound:
        # The fit separates tracked use from a steady background of other
        # users. It can never exceed the clean-gap bound.
        return {"rate": fit, "intervals": len(gaps), "upper_bound": False, "fitted": True}
    return {"rate": bound, "intervals": len(real), "upper_bound": not real, "fitted": False}


def windows_latest(windows):
    """The reset time of the newest window in a {resets_at: rows} map."""
    return max(windows) if windows else None


def _window_state(conn, account_id, kind, now, rate=None):
    """Latest reading of one limit window for one account, split by device.

    The reported percent is account-wide. With a measured `rate` (see
    measure_rate) each device's share is rate x its weighted tokens in the
    window, and whatever the reading has left over is usage the agent never
    saw: computers without it, or claude.ai. Without a rate, the percent is
    split in proportion to tracked tokens, which silently assumes every
    computer using the account runs the agent.
    """
    snap = conn.execute(
        """SELECT * FROM limit_snapshots WHERE account_id = ? AND kind = ?
           ORDER BY captured_at DESC, id DESC LIMIT 1""",
        (account_id, kind),
    ).fetchone()
    if not snap:
        return None
    span = WINDOW_SPAN.get(kind)
    resets = parse(snap["resets_at"]) if snap["resets_at"] else None
    captured = parse(snap["captured_at"])
    pct = snap["percent_used"] or 0.0
    out = {
        "kind": kind,
        "label": snap["label"],
        "percent": pct,
        "captured_at": snap["captured_at"],
        "resets_at": snap["resets_at"],
        "expired": bool(resets and now >= resets),
        "devices": [],
    }
    if not (span and resets):
        return out
    start = resets - span
    out["window_start"] = iso(start)
    elapsed = (captured - start).total_seconds() / span.total_seconds()
    elapsed = min(max(elapsed, 0.0), 1.0)
    out["elapsed_fraction"] = elapsed
    # Too early in a window, one message swings the projection wildly.
    if elapsed >= 0.05:
        out["projected_percent"] = pct / elapsed
        out["pace_ratio"] = (pct / 100.0) / elapsed

    rows = conn.execute(
        """SELECT u.device_id, COALESCE(d.label, u.device_id) label,
                  SUM(u.weighted) w, COUNT(*) msgs
             FROM usage_events u LEFT JOIN devices d USING(device_id)
            WHERE u.account_id = ? AND u.ts > ? AND u.ts <= ?
         GROUP BY u.device_id ORDER BY w DESC""",
        (account_id, iso(start), snap["captured_at"]),
    ).fetchall()
    total = sum(r["w"] or 0 for r in rows)
    tracked = 0.0
    if rate and rate.get("rate"):
        # rate x tokens can overshoot the reading (rounding, or a rate from an
        # interval where someone untracked was briefly idle): cap at the reading.
        tracked = min(rate["rate"] * total, pct)
        out["method"] = ("estimated" if rate.get("fitted") else
                         "upper_bound" if rate["upper_bound"] else "measured")
        out["intervals"] = rate["intervals"]
        out["rate"] = rate["rate"]
    else:
        tracked = pct
        out["method"] = "proportional"
    out["untracked_percent"] = max(pct - tracked, 0.0) if out["method"] != "proportional" else None
    for r in rows:
        share = (r["w"] or 0) / total if total else 0.0
        out["devices"].append({
            "device_id": r["device_id"],
            "label": r["label"],
            "messages": r["msgs"],
            "weighted": r["w"] or 0,
            "share": share,
            "percent": tracked * share,
        })
    return out


def account_limits(conn, now=None):
    """Every account with its devices and current limit windows.

    Devices whose agent predates account reporting are grouped under a
    pseudo-account with id None, so they stay visible.
    """
    now = now or datetime.now(timezone.utc)
    week_ago = iso(now - timedelta(days=7))
    accounts = [dict(r) for r in conn.execute(
        "SELECT account_id, email, name, plan, first_seen, last_seen FROM accounts"
    ).fetchall()]
    if conn.execute("SELECT 1 FROM devices WHERE account_id IS NULL LIMIT 1").fetchone():
        accounts.append({"account_id": None, "email": None, "name": None, "plan": None,
                         "first_seen": None, "last_seen": None})

    # Accounts on the same plan tier share one budget size, so readings on
    # any of them measure the rate for all. Unknown tier: the account alone.
    rates = {}

    def rate_for(a, kind):
        key = (a["account_id"], kind)
        if key not in rates:
            ids = ([x["account_id"] for x in accounts if x["account_id"] and x["plan"] == a["plan"]]
                   if a["plan"] else [a["account_id"]])
            rates[key] = measure_rate(conn, ids, kind, target=a["account_id"])
        return rates[key]

    for a in accounts:
        aid = a["account_id"]
        a["windows"] = {}
        if aid:
            for kind in ("weekly", "5h"):
                w = _window_state(conn, aid, kind, now, rate_for(a, kind))
                if w:
                    a["windows"][kind] = w
        # A device belongs on an account's card if it used the account this
        # week OR is signed in to it now. Devices switch accounts, so one
        # device can appear on several cards; `current` says where it is now.
        if aid:
            rows = conn.execute(
                """SELECT d.device_id, COALESCE(d.label, d.device_id) label, d.platform,
                          d.last_seen, d.account_id = ? current,
                          COALESCE(SUM(u.weighted),0) week_weighted, COUNT(u.msg_id) week_msgs
                     FROM devices d
                LEFT JOIN usage_events u
                       ON u.device_id = d.device_id AND u.account_id = ? AND u.ts > ?
                    WHERE d.account_id = ?
                       OR d.device_id IN (SELECT DISTINCT device_id FROM usage_events
                                           WHERE account_id = ? AND ts > ?)
                 GROUP BY d.device_id ORDER BY week_weighted DESC""",
                (aid, aid, week_ago, aid, aid, week_ago),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT d.device_id, COALESCE(d.label, d.device_id) label, d.platform,
                          d.last_seen, 1 current,
                          COALESCE(SUM(u.weighted),0) week_weighted, COUNT(u.msg_id) week_msgs
                     FROM devices d
                LEFT JOIN usage_events u ON u.device_id = d.device_id AND u.ts > ?
                    WHERE d.account_id IS NULL
                 GROUP BY d.device_id ORDER BY week_weighted DESC""",
                (week_ago,),
            ).fetchall()
        a["devices"] = []
        for r in rows:
            dev = dict(r)
            dev["current"] = bool(dev["current"])
            for kind, key in (("weekly", "weekly_percent"), ("5h", "five_hour_percent")):
                w = a["windows"].get(kind)
                hit = next((x for x in (w or {}).get("devices", []) if x["device_id"] == dev["device_id"]), None)
                live = w and not w.get("expired")
                # In a live window, a device with no usage in it used 0%.
                dev[key] = (hit["percent"] if hit else 0.0) if live else None
            a["devices"].append(dev)

    def order(a):
        wk = a["windows"].get("weekly")
        return (a["account_id"] is None, -(wk["percent"] if wk else -1), a["email"] or "")
    accounts.sort(key=order)
    return accounts


# --------------------------------------------------------------------------
# weekly page: how the percent built up over the current window
# --------------------------------------------------------------------------

def weekly_curve(conn, account_id, window, step_hours=3):
    """Estimated weekly % over time, from window start to the latest reading.

    Readings are exact points. Between two of them (the window start counts
    as 0%) the percent is spread in proportion to the account's tracked
    tokens, so the line climbs when someone was working and stays flat
    overnight. Where no tokens were logged between two readings, it is
    spread evenly over the time instead. Nothing is drawn past the latest
    reading: that would be invention.
    """
    if not window or not window.get("window_start") or window.get("expired"):
        return {"readings": [], "curve": []}
    start = parse(window["window_start"])
    end = parse(window["captured_at"])
    snaps = conn.execute(
        """SELECT captured_at, percent_used FROM limit_snapshots
            WHERE account_id = ? AND kind = 'weekly' AND resets_at = ?
         ORDER BY captured_at""",
        (account_id, window["resets_at"]),
    ).fetchall()
    anchors = [(start, 0.0)]
    for s in snaps:
        p = s["percent_used"]
        if p is None or p < anchors[-1][1]:
            continue
        anchors.append((parse(s["captured_at"]), float(p)))

    ev = conn.execute(
        "SELECT ts, weighted, device_id FROM usage_events WHERE account_id = ? AND ts > ? AND ts <= ? ORDER BY ts",
        (account_id, iso(start), iso(end)),
    ).fetchall()
    times, cum, acc = [], [], 0.0
    for e in ev:
        acc += e["weighted"] or 0
        times.append(parse(e["ts"]))
        cum.append(acc)
    dev_events = {}
    for e in ev:
        dev_events.setdefault(e["device_id"], []).append((parse(e["ts"]), e["weighted"] or 0))

    def tok(t):
        lo, hi = 0, len(times)
        while lo < hi:
            mid = (lo + hi) // 2
            if times[mid] <= t:
                lo = mid + 1
            else:
                hi = mid
        return cum[lo - 1] if lo else 0.0

    def pct_at(t):
        for (ta, pa), (tb, pb) in zip(anchors, anchors[1:]):
            if ta <= t <= tb:
                span_tok = tok(tb) - tok(ta)
                if span_tok > 0:
                    f = (tok(t) - tok(ta)) / span_tok
                else:
                    f = (t - ta).total_seconds() / max((tb - ta).total_seconds(), 1)
                return pa + (pb - pa) * f
        return anchors[-1][1]

    samples, t = [], start
    step = timedelta(hours=step_hours)
    while t < end:
        samples.append(t)
        t += step
    samples += [a[0] for a in anchors]
    samples = sorted(set(samples))
    kept = [t for t in samples if t <= end]
    # each device's running total of weighted tokens at the same times, so
    # the page can draw "your" line as rate x your tokens
    device_cum = {}
    for dev, items in dev_events.items():
        run, i, acc2 = [], 0, 0.0
        for t in kept:
            while i < len(items) and items[i][0] <= t:
                acc2 += items[i][1]
                i += 1
            run.append(round(acc2, 1))
        device_cum[dev] = run
    return {
        "readings": [[iso(t), p] for t, p in anchors[1:]],
        "curve": [[iso(t), round(pct_at(t), 2)] for t in kept],
        "device_cum": device_cum,
    }


def device_removed(conn, device_id):
    """Removed (hidden) or permanently deleted: its agent is refused."""
    if blocked(conn, "device", device_id):
        return True
    r = conn.execute("SELECT hidden_at FROM devices WHERE device_id=?", (device_id,)).fetchone()
    return bool(r and r["hidden_at"])


def device_comeback(conn, device_id):
    """The setup was run again on a laptop the admin removed or deleted
    permanently (the admin, 2026-10-29: Alan's laptop, deleted on 20 Oct, was
    reinstalled - "if he is coming back with installing my agent, it should
    work"): it is accepted again. Its ordinary reports alone never bring it
    back. -> ("removed" | "deleted", when that was done), or None."""
    b = conn.execute("SELECT blocked_at FROM blocked WHERE kind='device' AND id=?", (device_id,)).fetchone()
    h = conn.execute("SELECT hidden_at FROM devices WHERE device_id=?", (device_id,)).fetchone()
    if not b and not (h and h["hidden_at"]):
        return None
    with conn:
        if b:
            conn.execute("DELETE FROM blocked WHERE kind='device' AND id=?", (device_id,))
        if h:
            conn.execute("UPDATE devices SET hidden_at=NULL WHERE device_id=?", (device_id,))
    return ("deleted", b[0]) if b else ("removed", h["hidden_at"])


def note_device_back(conn, device_id, back):
    """After device_comeback and the laptop's first report: note it for Health,
    and ask it once for its whole history (a deleted laptop's was erased; a
    removed one's reports were refused meanwhile - repeats are ignored)."""
    ts = now_iso()
    with conn:
        conn.execute("UPDATE devices SET restored_at=?, restored_from=?, restored_after=?, resend_token=? WHERE device_id=?",
                     (ts, back[0], back[1], ts, device_id))


def blocked(conn, kind, ident):
    return bool(ident) and conn.execute("SELECT 1 FROM blocked WHERE kind=? AND id=?", (kind, ident)).fetchone() is not None


def note_deleted_use(conn, device_id, account_id, events=0, samples=0, signed_in=False):
    """A laptop sent something for an account that was deleted permanently:
    it is thrown away, but the laptop keeps a note of it, so Health can say
    so (otherwise a laptop working on a deleted account just looks idle)."""
    if not device_id or not account_id:
        return
    row = conn.execute("SELECT deleted_use FROM devices WHERE device_id=?", (device_id,)).fetchone()
    if not row:
        return
    try:
        d = json.loads(row[0] or "{}")
    except ValueError:
        d = {}
    e = d.get(account_id) or {"events": 0, "samples": 0, "first": now_iso()}
    e["events"] = int(e.get("events") or 0) + int(events)
    e["samples"] = int(e.get("samples") or 0) + int(samples)
    e["last"] = now_iso()
    if signed_in:
        e["signed_in_at"] = now_iso()
    d[account_id] = e
    with conn:
        conn.execute("UPDATE devices SET deleted_use=? WHERE device_id=?", (json.dumps(d)[:4000], device_id))


def blocked_at(conn, kind):
    """{id: when it was deleted permanently}."""
    return {r["id"]: r["blocked_at"] for r in conn.execute("SELECT id, blocked_at FROM blocked WHERE kind=?", (kind,))}


def account_comeback(conn, account_id, device_id):
    """A permanently deleted account is in use again (the admin, 2026-10-28:
    "if a user comes with that Claude account, add it again automatically"):
    it is no longer blocked, and comes back with what's sent from now on. The
    laptops whose messages for it were thrown away are asked to send their
    history again once (all of it, from before the delete too), so nothing they
    still have is lost. `device_id` "admin": restored by hand (account_comeback(conn, id, "admin"))."""
    row = conn.execute("SELECT blocked_at FROM blocked WHERE kind='account' AND id=?", (account_id,)).fetchone()
    if not row:
        return False
    ts = now_iso()
    with conn:
        conn.execute("DELETE FROM blocked WHERE kind='account' AND id=?", (account_id,))
        conn.execute("INSERT OR IGNORE INTO accounts(account_id,first_seen,last_seen) VALUES(?,?,?)", (account_id, ts, ts))
        conn.execute("UPDATE accounts SET restored_at=?, restored_by=?, deleted_at=?, hidden_at=NULL WHERE account_id=?",
                     (ts, device_id, row[0], account_id))
        for did, du in conn.execute("SELECT device_id, deleted_use FROM devices WHERE deleted_use IS NOT NULL").fetchall():
            try:
                d = json.loads(du or "{}")
            except ValueError:
                continue
            if account_id in d:
                if (d[account_id].get("events") or 0) > 0:
                    conn.execute("UPDATE devices SET resend_token=? WHERE device_id=?", (ts, did))
                d.pop(account_id)
                conn.execute("UPDATE devices SET deleted_use=? WHERE device_id=?", (json.dumps(d) if d else None, did))
    return True


def blocked_ids(conn, kind):
    return {r["id"] for r in conn.execute("SELECT id FROM blocked WHERE kind=?", (kind,))}


def purge_device(conn, device_id, label=None):
    """Delete everything a laptop sent, and block it. Returns rows deleted."""
    with conn:
        n = conn.execute("DELETE FROM usage_events WHERE device_id=?", (device_id,)).rowcount
        n += conn.execute("DELETE FROM limit_snapshots WHERE device_id=?", (device_id,)).rowcount
        n += conn.execute("DELETE FROM plan_usage WHERE device_id=?", (device_id,)).rowcount
        conn.execute("DELETE FROM share_links WHERE device_id=?", (device_id,))
        conn.execute("DELETE FROM ingest_log WHERE device_id=?", (device_id,))
        conn.execute("DELETE FROM devices WHERE device_id=?", (device_id,))
        conn.execute("INSERT OR REPLACE INTO blocked(kind,id,label,blocked_at) VALUES('device',?,?,?)",
                     (device_id, label, now_iso()))
    return n


def purge_account(conn, account_id, label=None):
    """Delete an account and every message and reading credited to it (on
    every laptop), and drop its data from now on. Returns rows deleted."""
    with conn:
        n = conn.execute("DELETE FROM usage_events WHERE account_id=?", (account_id,)).rowcount
        n += conn.execute("DELETE FROM limit_snapshots WHERE account_id=?", (account_id,)).rowcount
        n += conn.execute("DELETE FROM plan_usage WHERE account_id=?", (account_id,)).rowcount
        conn.execute("UPDATE devices SET account_id=NULL WHERE account_id=?", (account_id,))
        conn.execute("DELETE FROM accounts WHERE account_id=?", (account_id,))
        conn.execute("INSERT OR REPLACE INTO blocked(kind,id,label,blocked_at) VALUES('account',?,?,?)",
                     (account_id, label, now_iso()))
    return n
