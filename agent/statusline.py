r"""Claude Code status line that records the plan-limit percentages.

Claude Code pipes a JSON blob to the configured statusLine command on every
refresh. For Pro and Max subscribers it carries `rate_limits.five_hour` and
`rate_limits.seven_day` ({used_percentage, resets_at}) once the session has
had its first reply. This is the only place those numbers are exposed, so
this script saves the latest reading to state/limits_latest.json, and the
shipper sends it upstream on its next pass.

It must be fast and must never break the status bar: any failure is
swallowed. If the user already had a status line, setup_statusline.py stored
that command as `chain_statusline` in config.json and it runs here, so their
own bar keeps working.

Installed by setup_statusline.py; not meant to be run by hand.
"""

import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE_DIR = os.path.join(ROOT, "state")
LATEST = os.path.join(STATE_DIR, "limits_latest.json")
# Every reading, in order. The server measures how many tokens one percent
# costs from the gaps between readings, so all of them matter, not just the
# latest; the shipper sends this file incrementally.
LIMITS_LOG = os.path.join(STATE_DIR, "limits_log.jsonl")
REFRESH_SECONDS = 120   # rewrite an unchanged reading at most this often


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_from_epoch(v):
    try:
        return datetime.fromtimestamp(float(v), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None


def read_account():
    """The Claude account this machine is signed in to, from ~/.claude.json."""
    try:
        with open(os.path.expanduser("~/.claude.json"), encoding="utf-8") as fh:
            oa = (json.load(fh) or {}).get("oauthAccount") or {}
    except Exception:
        return None
    if not oa.get("accountUuid"):
        return None
    return {
        "id": oa.get("accountUuid"),
        "email": oa.get("emailAddress"),
        "name": oa.get("displayName") or oa.get("fullName"),
        "plan": oa.get("userRateLimitTier") or oa.get("organizationRateLimitTier")
                or oa.get("billingType"),
    }


ACCOUNT_LOG = os.path.join(STATE_DIR, "account_log.jsonl")


def account_history():
    """Every account this device has been seen signed in to, oldest first."""
    out = []
    try:
        with open(ACCOUNT_LOG, encoding="utf-8") as fh:
            for line in fh:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    # account_at() needs time order; entries can be added out of order
    # (e.g. a switch time recorded by hand after the fact)
    out.sort(key=lambda h: h.get("at") or "")
    return out


def _is_app_data(p):
    """A folder holding the desktop app's own files (not just any config.json)."""
    return os.path.isfile(os.path.join(p, "config.json")) and (
        os.path.isdir(os.path.join(p, "claude-code-sessions")) or os.path.isfile(os.path.join(p, "plan-usage-history.json")))


def desktop_candidates():
    """Every folder the Claude desktop app may keep its data in (deduplicated).

    It depends on how the app was installed, and app updates move it:
      * AppData/Roaming/Claude - the classic installer;
      * AppData/Local/Packages/Claude_*/LocalCache/Roaming/Claude - the
        Microsoft Store (MSIX) build; Windows shows it as AppData/Roaming/Claude
        only to processes started from the app, a scheduled task sees this path;
      * AppData/Local/Claude-Data/claude_* - where an update moved it on
        2026-10-20 (leaving ".user-data-left.*" in the old folder);
      * Library/Application Support/Claude (Mac), .config/Claude (Linux).
    If none of them has the app's files, folders whose name mentions Claude
    (two levels under AppData / Application Support) are searched, so a
    future move is found by itself too.
    """
    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    roaming = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    out = [os.path.join(roaming, "Claude"), os.path.join(home, "AppData", "Roaming", "Claude")]
    out += glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude"))
    out += glob.glob(os.path.join(local, "Claude-Data", "*"))
    mac = os.path.join(home, "Library", "Application Support")
    out += [os.path.join(mac, "Claude"), os.path.join(home, ".config", "Claude")]
    if not any(_is_app_data(p) for p in out):
        for base in (local, roaming, mac):
            for pat in ("*laude*", os.path.join("*laude*", "*"), os.path.join("*laude*", "*", "*")):
                out += [p for p in glob.glob(os.path.join(base, pat)) if _is_app_data(p)]
    seen, uniq = set(), []
    for p in out:
        k = os.path.normcase(os.path.abspath(p))
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def desktop_dir():
    """The Claude desktop app's data folder, if the app is installed (the
    most recently updated one when several exist)."""
    found = [p for p in desktop_candidates() if os.path.isfile(os.path.join(p, "config.json"))]
    if not found:
        return None
    return max(found, key=lambda p: os.path.getmtime(os.path.join(p, "config.json")))


def desktop_account_id():
    """The account the Claude desktop app is signed in to now.

    The desktop app does NOT update ~/.claude.json when you sign in with
    another account; it records the account in its own config.json. Only the
    id is there (the email sits in its login token cache, which we never
    read), so names come from ~/.claude.json when the ids match, or from
    `account_names` in config.json.
    """
    d = desktop_dir()
    if not d:
        return None
    try:
        with open(os.path.join(d, "config.json"), encoding="utf-8") as fh:
            return (json.load(fh) or {}).get("lastKnownAccountUuid") or None
    except Exception:
        return None


def desktop_session_accounts():
    """{transcript session id: set of desktop account ids it is listed under}.

    The desktop app keeps one folder of session records per account
    (claude-code-sessions/<account id>/<org id>/local_*.json), each naming
    its transcript (cliSessionId). That is the most precise attribution
    available for desktop sessions. A session listed under several accounts
    was copied between them by hand; account_for() falls back to time.
    """
    d = desktop_dir()
    out = {}
    if not d:
        return out
    root = os.path.join(d, "claude-code-sessions")
    try:
        accts = os.listdir(root)
    except OSError:
        return out
    for acct in accts:
        apath = os.path.join(root, acct)
        if not os.path.isdir(apath):
            continue
        for org in os.listdir(apath):
            opath = os.path.join(apath, org)
            if not os.path.isdir(opath):
                continue
            for f in os.listdir(opath):
                if not (f.startswith("local_") and f.endswith(".json")):
                    continue
                try:
                    with open(os.path.join(opath, f), encoding="utf-8") as fh:
                        sid = json.load(fh).get("cliSessionId")
                except Exception:
                    continue
                if sid:
                    out.setdefault(sid, set()).add(acct)
    return out


def _named(acct_id, cli):
    """An account dict for a desktop account id, with whatever name we know."""
    if cli and cli.get("id") == acct_id:
        return dict(cli)
    names = {}
    try:
        with open(os.path.join(ROOT, "config.json"), encoding="utf-8-sig") as fh:
            names = (json.load(fh) or {}).get("account_names") or {}
    except Exception:
        pass
    return {"id": acct_id, "email": names.get(acct_id), "name": None, "plan": None}


def current_account():
    """The account this device is using now: the desktop app's if installed,
    else the one Claude Code (terminal) is signed in to."""
    cli = read_account()
    did = desktop_account_id()
    return _named(did, cli) if did else cli


def note_account(account=None):
    """Append to the account log when a signed-in account changes.

    A device can switch Claude accounts at any time. Usage must be credited
    to the account that was signed in when each message was sent, not the
    one signed in when the agent next runs, so every switch is timestamped
    here - by the Stop hook (after every reply), the status line and the
    shipper (every run), whichever notices first.

    Two sources are logged separately: "desktop" (the desktop app's
    account) and "cli" (~/.claude.json, used by terminal Claude Code). They
    can differ on one machine.
    """
    cli = read_account()
    hist = account_history()
    entries = []
    did = desktop_account_id()
    if did:
        entries.append(("desktop", _named(did, cli)))
    if cli:
        entries.append(("cli", cli))
    for src, acct in entries:
        last = [h for h in hist if (h.get("src") or "cli") == src]
        if not last or last[-1].get("id") != acct["id"]:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(ACCOUNT_LOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(dict(acct, at=_now_iso(), src=src)) + "\n")
    return account or current_account()


def account_for(session_id, ts, hist, sessions):
    """The account id a message belongs to.

    1. A desktop session, while the account log covers the message's time:
       the desktop account signed in then (an old session kept open after a
       switch runs on the account signed in now - Upton, 2026-10-30).
    2. A desktop session listed under exactly one account: that account.
    3. Listed under several (copied by hand): the desktop account signed in
       at the message's time, among those.
    4. Not a desktop session (terminal Claude Code): the ~/.claude.json
       account at that time.
    """
    desk = [h for h in hist if h.get("src") == "desktop"]
    cli = [h for h in hist if (h.get("src") or "cli") == "cli"]
    parts = sessions.get(session_id)
    if parts:
        if any((h.get("at") or "") <= (ts or "") for h in desk):
            return account_at(desk, ts)["id"]
        if len(parts) == 1:
            return next(iter(parts))
        for pool in (desk, cli):
            hit = account_at([h for h in pool if h.get("id") in parts], ts)
            if hit:
                return hit["id"]
        return sorted(parts)[0]
    hit = account_at(cli, ts) or account_at(desk, ts)
    return hit["id"] if hit else None


def account_source(session_id, ts, hist, sessions):
    """(account id, how it is known) for a message:

    "log"      the account log (kept since the agent was installed) covers the
               message's time - certain; for a desktop session the desktop
               account signed in then wins over the account the session is
               filed under (a session kept open after an account switch)
    "session"  older than the log: the desktop app files the session under
               that one account - certain
    "guess"    older than the account log: credited to the first account seen
    """
    desk = [h for h in hist if h.get("src") == "desktop"]
    cli = [h for h in hist if (h.get("src") or "cli") == "cli"]
    covers = lambda pool: any((h.get("at") or "") <= (ts or "") for h in pool)
    parts = sessions.get(session_id)
    if parts:
        if covers(desk):
            return account_at(desk, ts)["id"], "log"
        if len(parts) == 1:
            return next(iter(parts)), "session"
        for pool in (desk, cli):
            pool = [h for h in pool if h.get("id") in parts]
            hit = account_at(pool, ts)
            if hit:
                return hit["id"], ("log" if covers(pool) else "guess")
        return sorted(parts)[0], "guess"
    for pool in (cli, desk):
        if covers(pool):
            return account_at(pool, ts)["id"], "log"
    hit = account_at(cli, ts) or account_at(desk, ts)
    return (hit["id"], "guess") if hit else (None, "guess")


def account_at(hist, ts):
    """The account signed in at ISO time `ts`, from the account log.

    Usage older than the first log entry (history backfilled on install, or
    from before this agent version) is credited to the first account seen;
    nothing on disk records anything earlier.
    """
    if not hist:
        return None
    pick = hist[0]
    for h in hist:
        if (h.get("at") or "") <= (ts or ""):
            pick = h
        else:
            break
    return pick


def record(data):
    rl = data.get("rate_limits") or {}
    windows = []
    for key, label in (("five_hour", "5-hour limit"), ("seven_day", "Weekly - all models")):
        w = rl.get(key)
        if not isinstance(w, dict) or w.get("used_percentage") is None:
            continue
        windows.append({
            "label": label,
            "percentUsed": float(w["used_percentage"]),
            "resetsAt": _iso_from_epoch(w.get("resets_at")),
        })
    if not windows:
        return windows

    # Skip the write when nothing moved and the file is recent: the status
    # line refreshes far more often than the percentages change.
    try:
        with open(LATEST, encoding="utf-8") as fh:
            prev = json.load(fh)
        fresh = time.time() - os.path.getmtime(LATEST) < REFRESH_SECONDS
        if fresh and prev.get("windows") == windows:
            return windows
    except Exception:
        pass

    os.makedirs(STATE_DIR, exist_ok=True)
    reading = {"captured_at": _now_iso(), "account": read_account(), "windows": windows}
    tmp = LATEST + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(reading, fh)
    os.replace(tmp, LATEST)
    with open(LIMITS_LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(reading) + "\n")
    return windows


def own_text(data, windows):
    parts = []
    for w in windows:
        name = "5h" if w["label"].startswith("5") else "week"
        parts.append("%s %d%%" % (name, round(w["percentUsed"])))
    model = ((data.get("model") or {}).get("display_name")) or ""
    return " · ".join(p for p in [model] + parts if p)


def chained(raw):
    """Run the user's previous status line command, if there was one."""
    try:
        with open(os.path.join(ROOT, "config.json"), encoding="utf-8-sig") as fh:
            cmd = (json.load(fh) or {}).get("chain_statusline")
    except Exception:
        return None
    if not cmd:
        return None
    try:
        res = subprocess.run(cmd, shell=True, input=raw.encode("utf-8"),
                             capture_output=True, timeout=5)
        return res.stdout.decode("utf-8", errors="replace").rstrip("\n")
    except Exception:
        return None


def note_run(data):
    """Leave a trace that the status line ran, and whether limits came with it.

    Lets the shipper report "capture works but this account sends no limits
    (not Pro/Max)" apart from "this Claude app never runs the status line".
    """
    path = os.path.join(STATE_DIR, "statusline_status.json")
    has = bool((data.get("rate_limits") or {}).get("seven_day") or (data.get("rate_limits") or {}).get("five_hour"))
    try:
        if time.time() - os.path.getmtime(path) < REFRESH_SECONDS:
            with open(path, encoding="utf-8") as fh:
                if json.load(fh).get("has_rate_limits") == has:
                    return
    except Exception:
        pass
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"at": _now_iso(), "has_rate_limits": has,
                   "version": data.get("version")}, fh)


def hook_main():
    """Run as a Claude Code Stop hook: note the account, print nothing.

    Hooks run in every Claude Code client, including the desktop app, which
    never runs the status line. Hook input carries no rate limits, but
    firing after every reply makes it the most precise account-switch
    timestamp available there.
    """
    try:
        sys.stdin.read()
        note_account()
    except Exception:
        pass
    # agent 3.3.9: if the agent hasn't run lately (its scheduled task broken,
    # deleted or stuck), repair the task and start a run - Claude is in use
    try:
        import health
        health.revive()
    except Exception:
        pass


def main():
    if "--hook" in sys.argv:
        return hook_main()
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = {}
    windows = []
    try:
        note_account()
        note_run(data)
        windows = record(data)
    except Exception:
        pass
    out = chained(raw)
    text = out if out is not None else own_text(data, windows)
    # Piped stdout on Windows defaults to the ANSI code page; Claude Code
    # reads UTF-8.
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
