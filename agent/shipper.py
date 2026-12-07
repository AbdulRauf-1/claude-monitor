r"""Per-device shipper: tails Claude Code transcripts and posts usage upstream.

Claude Code writes one JSONL transcript per session under
~/.claude/projects/<project>/<session-id>.jsonl. Every assistant message
carries a `message.usage` block with exact token counts. This script reads
those files from a remembered byte offset, extracts the usage rows, and POSTs
them to the central server.

    python agent\shipper.py --once            # catch up and exit (cron/Task Scheduler)
    python agent\shipper.py --watch           # stay running, poll every 60s
    python agent\shipper.py --once --reset    # full backfill of all history
    python agent\shipper.py --once --dry-run  # parse and summarise, send nothing

Safe to run repeatedly: the server keys on the Anthropic message id, so
re-shipping a file cannot double count. Standard library only.
"""

import argparse
import glob
import json
import os
import platform
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pricing  # noqa: E402
import updater  # noqa: E402
import mylink  # noqa: E402
import planusage  # noqa: E402
import schedule  # noqa: E402
import health  # noqa: E402
import tls  # noqa: E402
from version import VERSION  # noqa: E402
from statusline import (LATEST as LIMITS_FILE, LIMITS_LOG, STATE_DIR as SL_STATE,  # noqa: E402
                        _named, account_for, account_source, account_history, desktop_session_accounts,
                        note_account, read_account)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_DIR = os.path.join(ROOT, "state")
STATE_DB = os.path.join(STATE_DIR, "shipper_state.db")
PROJECTS = os.path.expanduser("~/.claude/projects")
BATCH = 500

STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path     TEXT PRIMARY KEY,
    offset   INTEGER NOT NULL DEFAULT 0,
    size     INTEGER NOT NULL DEFAULT 0,
    mtime    REAL,
    updated  TEXT
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


# ---------------------------------------------------------------- state

def _private_state():
    """(3.3.18) Mac / Linux: state/ (account log with emails, the laptop's key) readable by its owner only."""
    if os.name != "posix":
        return
    os.umask(0o077)
    for d in (STATE_DIR, SL_STATE):
        try:
            os.makedirs(d, exist_ok=True)
            os.chmod(d, 0o700)
        except OSError:
            pass


def state_conn():
    os.makedirs(STATE_DIR, exist_ok=True)
    conn = sqlite3.connect(STATE_DB, timeout=30)
    conn.row_factory = sqlite3.Row
    with conn:
        conn.executescript(STATE_SCHEMA)
    return conn


def meta_get(conn, k, default=None):
    r = conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def meta_set(conn, k, v):
    with conn:
        conn.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (k, v))


def device_identity(conn, cfg):
    """A stable id for this machine, so attribution survives reinstalls."""
    dev = cfg.get("device_id") or meta_get(conn, "device_id")
    if not dev:
        dev = "%s-%s" % (socket.gethostname().lower(), uuid.uuid4().hex[:8])
        meta_set(conn, "device_id", dev)
    label = cfg.get("label") or socket.gethostname()
    return dev, label, "%s %s" % (platform.system(), platform.release())


# ---------------------------------------------------------------- parsing

def extract(line, project):
    """Turn one transcript line into a usage event, or None."""
    if '"usage"' not in line:
        return None
    try:
        rec = json.loads(line)
    except Exception:
        return None
    msg = rec.get("message") or {}
    u = msg.get("usage")
    ts = rec.get("timestamp")
    if not isinstance(u, dict) or not ts:
        return None
    msg_id = msg.get("id") or rec.get("requestId")
    if not msg_id:
        return None

    inp = u.get("input_tokens", 0) or 0
    cw = u.get("cache_creation_input_tokens", 0) or 0
    cr = u.get("cache_read_input_tokens", 0) or 0
    outp = u.get("output_tokens", 0) or 0
    think = ((u.get("output_tokens_details") or {}).get("thinking_tokens", 0)) or 0
    model = msg.get("model") or "unknown"

    # Note: usage.iterations[] repeats these same numbers for multi-iteration
    # requests. Only the top-level block is counted, or everything doubles.
    ev = {
        "msg_id": msg_id,
        "session_id": rec.get("sessionId"),
        "entrypoint": rec.get("entrypoint"),
        # (3.3.18) only the folder's NAME leaves the laptop, never its path (user name, client folders)
        "project": folder_name(rec.get("cwd")) or folder_name(project, encoded=True),
        "cwd": folder_name(rec.get("cwd")),
        "ts": ts,
        "model": model,
        "input_tokens": inp,
        "cache_write": cw,
        "cache_read": cr,
        "output_tokens": outp,
        "thinking_tokens": think,
        "service_tier": u.get("service_tier"),
        "raw_total": inp + cw + cr + outp,
        "weighted": round(pricing.weighted(inp, cw, cr, outp), 3),
        "usd": round(pricing.usd(model, inp, cw, cr, outp), 6),
    }
    # Claude Code's own "You've hit your weekly limit · resets Jul 27, 12pm
    # (Asia/Karachi)" (agent 3.3.16): the limit is at 100% and when it resets,
    # exactly. Only these notices' text is sent - never anything else's.
    txt = notice_text(rec, msg)
    if txt:
        ev["notice"] = txt
    return ev


def notice_text(rec, msg):
    """The text of a "limit reached" notice Claude Code wrote instead of a reply, or None."""
    if msg.get("model") != "<synthetic>" or not (rec.get("error") == "rate_limit" or rec.get("isApiErrorMessage")):
        return None
    txt = " ".join(x.get("text", "") for x in (msg.get("content") or []) if isinstance(x, dict)).strip()
    low = txt.lower()
    if rec.get("error") == "rate_limit" or "usage limit reached" in low or ("hit your" in low and "limit" in low):
        return txt[:200]
    return None


def past_notices(files, history, sessions):
    """Every "limit reached" notice already in the transcripts (sent once, agent
    3.3.16): each one pins its account's reset time to the hour."""
    out = []
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"<synthetic>"' not in line or ('"rate_limit"' not in line and "limit" not in line):
                        continue
                    ev = extract(line, os.path.basename(os.path.dirname(path)))
                    if ev and ev.get("notice"):
                        ev["account_id"], ev["acct_src"] = account_source(ev["session_id"], ev["ts"], history, sessions)
                        out.append(ev)
        except OSError:
            continue
    return out


def folder_name(path, encoded=False):
    """The last part of a folder path ("C:\\Users\\alan\\Clients\\Acme" -> "Acme"). Claude Code's own
    transcript folders are the whole path with "-" for separators: then the part after the last "-"."""
    if not path or not isinstance(path, str):
        return None
    name = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if encoded:
        name = name.rsplit("-", 1)[-1]
    return name[:120] or None


READ_MAX = 32 * 1024 * 1024        # (3.3.18) at most this much of one transcript per pass


def read_new(path, start_offset):
    """Read complete lines from start_offset. Returns (lines, new_offset).

    Stops at the last newline so a half-written final line is left for the
    next pass rather than parsed as truncated JSON.
    """
    with open(path, "rb") as fh:
        fh.seek(start_offset)
        chunk = fh.read(READ_MAX)
    if not chunk:
        return [], start_offset
    cut = chunk.rfind(b"\n")
    if cut == -1:
        # one line longer than READ_MAX can't be a usage record: step over it instead of stalling here
        return [], start_offset + (len(chunk) if len(chunk) >= READ_MAX else 0)
    usable = chunk[: cut + 1]
    text = usable.decode("utf-8", errors="replace")
    return [l for l in text.split("\n") if l.strip()], start_offset + len(usable)


# ---------------------------------------------------------------- transport

def post(url, payload, token, timeout=60):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Api-Key", token)
        # (3.3.18) this laptop's own key: the server learns it on first sight and from then on refuses
        # reports for this laptop without it, so the shared token alone can't report as another laptop
        req.add_header("X-Device-Secret", mylink.secret())
    with tls.urlopen(req, timeout=timeout) as resp:       # Let's Encrypt's roots carried along (tls.py)
        return json.loads(resp.read(RESPONSE_MAX).decode("utf-8"))


RESPONSE_MAX = 4 * 1024 * 1024


def post_with_retry(url, payload, token):
    for attempt in range(4):
        try:
            return post(url, payload, token)
        except (urllib.error.URLError, urllib.error.HTTPError, socket.timeout) as exc:
            wait = 2 ** attempt
            print("  post failed (%s), retry in %ds" % (exc, wait), file=sys.stderr)
            time.sleep(wait)
    raise SystemExit("giving up after repeated POST failures; offsets not advanced")


def capture_status():
    """What statusline.py last saw: proves the status line runs at all."""
    try:
        with open(os.path.join(SL_STATE, "statusline_status.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def send_batches(url, token, device_id, label, pf, events, dry_run=False, account=None,
                 accounts=None):
    sent = new = 0
    for i in range(0, len(events), BATCH):
        batch = events[i: i + BATCH]
        if dry_run:
            sent += len(batch)
            continue
        # `account` = signed in now; `accounts` = every account the batch's
        # events are credited to (a device may have switched in between).
        payload = {"device_id": device_id, "label": label, "platform": pf, "agent": agent_info(),
                   "desktop": planusage.status(),
                   "account": account, "accounts": accounts or [], "capture": capture_status(),
                   "events": batch}
        for attempt in range(4):
            try:
                res = post(url.rstrip("/") + "/ingest/usage", payload, token)
                sent += res.get("received", len(batch))
                new += res.get("new", 0)
                break
            except (urllib.error.URLError, urllib.error.HTTPError, socket.timeout) as exc:
                wait = 2 ** attempt
                print("  post failed (%s), retry in %ds" % (exc, wait), file=sys.stderr)
                time.sleep(wait)
        else:
            raise SystemExit("giving up after repeated POST failures; offsets not advanced")
    return sent, new


# ---------------------------------------------------------------- main pass

# heartbeats, update checks and the page link: every 5 minutes (tests: CUM_CHECK_EVERY),
# so even an idle laptop shows it is on and working within 5 minutes
EVERY = float(os.environ.get("CUM_CHECK_EVERY", 4.5 * 60))
# a run that hangs (network, a locked file) is cut off: Windows starts no new
# run while one is going. The next run continues where this one stopped.
RUN_LIMIT = float(os.environ.get("CUM_RUN_LIMIT", 9 * 60))


def start_watchdog(seconds=None):
    import threading
    t = threading.Timer(RUN_LIMIT if seconds is None else seconds, lambda: os._exit(3))
    t.daemon = True
    t.start()
    return t


def agent_info():
    """The agent's version etc. plus how it is running (agent 3.3.9): how the
    previous run ended, who started this one, its scheduled task's state."""
    info = updater.agent_info()
    try:
        info["health"] = health.report()
    except Exception as exc:
        info["health"] = {"error": str(exc)[:200]}
    return info


def alive(conn, url, token, device_id, label, pf, account):
    """A short report before the heavy work (at most every EVERY seconds): the
    server knows the agent runs even if something later in the run fails."""
    now = time.time()
    if now - float(meta_get(conn, "last_alive", "0") or 0) <= EVERY:
        return None
    meta_set(conn, "last_alive", str(now))
    try:
        return post(url.rstrip("/") + "/ingest/usage", {"device_id": device_id, "label": label, "platform": pf,
                                                        "account": account, "agent": agent_info(), "events": []},
                    token, timeout=20)
    except Exception as exc:
        print("alive   : not sent (%s)" % str(exc)[:80])
        return None


def hello(cfg):
    """One short report with this computer's name, for the setup to confirm
    the server got it (agent 3.3.12). Prints one line; exit code 0 = the
    server has it, 2 = it refused (e.g. this laptop was removed), 3 = it
    couldn't be reached (network, proxy, the computer's clock, ...)."""
    conn = state_conn()
    device_id, label, pf = device_identity(conn, cfg)
    url = cfg.get("server", "http://127.0.0.1:8787")
    try:
        # "setup": a laptop the admin removed or deleted comes back when the setup is run on it again
        post(url.rstrip("/") + "/ingest/usage", {"device_id": device_id, "label": label, "platform": pf, "setup": True,
                                                 "account": note_account(), "agent": agent_info(), "events": []},
             cfg.get("token"), timeout=30)
    except urllib.error.HTTPError as exc:
        try:
            why = json.loads(exc.read().decode("utf-8", "replace")).get("error") or ""
        except Exception:
            why = ""
        print("hello: refused %d %s" % (exc.code, why[:200]))
        return 2
    except Exception as exc:
        reason = getattr(exc, "reason", exc)
        print("hello: unreachable %s" % str(reason)[:200])
        return 3
    meta_set(conn, "last_alive", str(time.time()))
    print("hello: ok %s as %s" % (device_id, label))
    return 0


def run_once(cfg, args):
    if updater.update_running():
        print("update in progress - skipping this run")
        return 0
    conn = state_conn()
    device_id, label, pf = device_identity(conn, cfg)
    url = cfg.get("server", "http://127.0.0.1:8787")
    token = cfg.get("token")
    account = note_account()
    resend = None
    if not args.dry_run:
        resend = (alive(conn, url, token, device_id, label, pf, account) or {}).get("resend_history")
    history = account_history()
    sessions = desktop_session_accounts()
    cli = read_account()
    known = {}
    for h in history:
        prev = known.get(h["id"], {})
        # keep the most informative name seen for each account
        known[h["id"]] = {k: h.get(k) or prev.get(k) for k in ("id", "email", "name", "plan")}

    if args.reset:
        with conn:
            conn.execute("DELETE FROM files")
        print("state cleared - full backfill")
    elif not args.dry_run:
        # The whole history is sent again once when: the server asks for it
        # (agent 3.3.10: messages it threw away, an account deleted and used
        # again); agent 3.3.4 marks how each message's account is known; agent
        # 3.3.15 credits a desktop session's messages to the account signed in
        # when each was sent. One re-send covers every reason (2026-10-30: they
        # used to take one run each). The server keeps what it already has.
        why = []
        if resend and resend != meta_get(conn, "resend_token"):
            why.append("the server asked")
        if not meta_get(conn, "acct_src_sent"):
            why.append("how each message's account is known")
        if not meta_get(conn, "desktop_attr_sent"):
            why.append("desktop sessions: the account signed in then")
        if why:
            for k, v in (("acct_src_sent", "1"), ("desktop_attr_sent", "1")) + ((("resend_token", resend),) if resend else ()):
                meta_set(conn, k, v)
            with conn:
                conn.execute("DELETE FROM files")
                if "the server asked" in why:
                    conn.execute("DELETE FROM meta WHERE k='plan_usage_ms'")
            print("re-sending history once (%s)" % "; ".join(why))

    files = sorted(glob.glob(os.path.join(PROJECTS, "**", "*.jsonl"), recursive=True))
    print("device  : %s (%s)" % (device_id, label))
    print("account : %s" % ((account or {}).get("email") or (account or {}).get("id") or "unknown (not signed in?)"))
    print("server  : %s" % url)
    print("files   : %d under %s" % (len(files), PROJECTS))

    total_events = total_new = 0
    scanned = 0
    for path in files:
        try:
            st = os.stat(path)
        except OSError:
            continue
        row = conn.execute("SELECT offset,size FROM files WHERE path=?", (path,)).fetchone()
        offset = row["offset"] if row else 0
        if row and st.st_size < row["size"]:
            # file shrank: rotated or rewritten, start over
            offset = 0
        if row and st.st_size == row["size"] and offset >= st.st_size:
            continue

        project = os.path.basename(os.path.dirname(path))
        lines, new_offset = read_new(path, offset)
        if not lines:
            continue
        scanned += 1

        events, seen = [], set()
        for line in lines:
            ev = extract(line, project)
            if ev and ev["msg_id"] not in seen:
                seen.add(ev["msg_id"])
                ev["account_id"], ev["acct_src"] = account_source(ev["session_id"], ev["ts"], history, sessions)
                events.append(ev)

        if events:
            used = [known.get(i) or _named(i, cli) for i in {e["account_id"] for e in events} if i]
            sent, new = send_batches(url, token, device_id, label, pf, events, args.dry_run,
                                     account, used)
            total_events += sent
            total_new += new
            print("  %-60s +%d events (%d new)" % (os.path.basename(path), sent, new))

        if not args.dry_run:
            with conn:
                conn.execute(
                    """INSERT INTO files(path,offset,size,mtime,updated) VALUES(?,?,?,?,?)
                       ON CONFLICT(path) DO UPDATE SET offset=excluded.offset,
                         size=excluded.size, mtime=excluded.mtime, updated=excluded.updated""",
                    (path, new_offset, st.st_size, st.st_mtime,
                     datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
                )

    if not args.dry_run and not meta_get(conn, "notices_sent"):
        past = past_notices(files, history, sessions)
        if past:
            used = [known.get(i) or _named(i, cli) for i in {e["account_id"] for e in past} if i]
            sent, _new = send_batches(url, token, device_id, label, pf, past, False, account, used)
            print("limit notices already in the history: %d sent" % sent)
        meta_set(conn, "notices_sent", "1")

    if not args.dry_run:
        now = time.time()
        if not total_events and (now - float(meta_get(conn, "last_heartbeat", "0") or 0) > EVERY
                                 or meta_get(conn, "last_version") != VERSION):
            # Heartbeat: an idle machine still reports in (every 5 minutes,
            # and right after an update), so the dashboard can tell "nobody
            # used Claude" apart from "the agent stopped".
            post_with_retry(url.rstrip("/") + "/ingest/usage",
                            {"device_id": device_id, "label": label, "platform": pf,
                             "account": account, "capture": capture_status(), "agent": agent_info(),
                             "desktop": planusage.status(conn, meta_get),
                             "events": []}, token)
        if total_events or not meta_get(conn, "last_heartbeat") or now - float(meta_get(conn, "last_heartbeat")) > EVERY                 or meta_get(conn, "last_version") != VERSION:
            meta_set(conn, "last_heartbeat", str(now))
            meta_set(conn, "last_version", VERSION)
        ship_limits(conn, url, token, device_id, label, pf, account)
        # the desktop app's own record of the weekly / 5-hour %: automatic
        # readings for accounts used only in the desktop app
        res = planusage.ship(conn, url, token, device_id, label, pf, post, meta_get, meta_set, history)
        if res:
            print(res)
        # every 5 minutes: new agent version (installed by itself) and the
        # person's own page; the usage above goes every run (every minute)
        if now - float(meta_get(conn, "last_checks", "0") or 0) > EVERY:
            meta_set(conn, "last_checks", str(now))
            auto = cfg.get("auto_update", True) is not False and os.environ.get("CUM_NO_AUTO_UPDATE") != "1"
            updater.check(url, token, quiet=False, auto=auto)
            print(mylink.refresh(url, token, device_id, notify=updater.notify))
            if auto:
                res = updater.auto_update()
                if res:
                    print(res)
        res = schedule.ensure_every_minute()
        if res:
            print(res)

    print("shipped : %d events from %d files (%d new upstream)%s"
          % (total_events, scanned, total_new, " [dry run]" if args.dry_run else ""))
    _log_run(account, sessions, total_events, total_new)
    conn.close()
    return total_events


def _log_run(account, sessions, sent, new):
    """One line per run in state/runs.log (last 200 kept): background runs
    have no console, and this is how to see what they detected."""
    try:
        from statusline import desktop_dir
        line = "%s account=%s desktop_dir=%s desktop_sessions=%d sent=%d new=%d\n" % (
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            (account or {}).get("email") or (account or {}).get("id") or "-",
            "yes" if desktop_dir() else "no", len(sessions), sent, new)
        path = os.path.join(STATE_DIR, "runs.log")
        lines = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                lines = fh.readlines()[-199:]
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines + [line])
    except Exception:
        pass


def ship_limits(conn, url, token, device_id, label, pf, account):
    """Send every plan-limit reading statusline.py logged since the last run.

    Readings are sent in order and the byte offset advances after each one,
    so an outage resumes where it stopped. Agents from before the log existed
    left only limits_latest.json; that is sent once as a fallback.
    """
    readings, offset = [], int(meta_get(conn, "limits_log_offset", "0") or 0)
    try:
        size = os.path.getsize(LIMITS_LOG)
        if size < offset:
            offset = 0                              # log was truncated or replaced
        with open(LIMITS_LOG, "rb") as fh:
            fh.seek(offset)
            chunk = fh.read()
        cut = chunk.rfind(b"\n")
        if cut >= 0:
            pos = offset
            for line in chunk[: cut + 1].split(b"\n")[:-1]:
                pos += len(line) + 1
                try:
                    readings.append((json.loads(line.decode("utf-8")), pos))
                except ValueError:
                    readings.append((None, pos))
    except OSError:
        try:
            with open(LIMITS_FILE, encoding="utf-8") as fh:
                latest = json.load(fh)
            if latest.get("captured_at") != meta_get(conn, "limits_sent"):
                readings.append((latest, None))
        except (OSError, ValueError):
            return

    sent = 0
    for reading, pos in readings:
        if reading and reading.get("windows") and reading.get("captured_at"):
            post_with_retry(url.rstrip("/") + "/ingest/limits", {
                "device_id": device_id, "label": label, "platform": pf,
                # the account signed in when the reading was taken
                "account": reading.get("account") or account,
                "captured_at": reading["captured_at"],
                "windows": reading["windows"],
            }, token)
            sent += 1
            last = reading
        if pos is not None:
            meta_set(conn, "limits_log_offset", str(pos))
        elif reading:
            meta_set(conn, "limits_sent", reading["captured_at"])
    if sent:
        print("limits  : %d reading(s), latest %s" % (sent, ", ".join(
            "%s %.0f%%" % (w["label"], w["percentUsed"]) for w in last["windows"])))


def load_cfg(path):
    # utf-8-sig, because a config saved by PowerShell or Notepad carries a BOM
    # and plain utf-8 chokes on it.
    for candidate in (path, os.path.join(ROOT, "config.json")):
        if candidate and os.path.exists(candidate):
            with open(candidate, "r", encoding="utf-8-sig") as fh:
                return json.load(fh)
    return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--label")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--reset", action="store_true", help="forget offsets and re-read everything")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--version", action="store_true", help="print the agent version and exit")
    ap.add_argument("--my-usage", action="store_true", help="open this laptop's own usage page in the browser")
    ap.add_argument("--hello", action="store_true", help="one short report with this computer's name (the setup's check)")
    args = ap.parse_args()
    _private_state()
    if args.version:
        print("claude-usage-agent %s" % VERSION)
        return
    if args.my_usage:
        link = mylink.url()
        if not link:
            print("No page yet: it appears after the next report (within 5 minutes), unless the admin turned it off.")
            return
        import webbrowser
        webbrowser.open(link)
        print(link)
        return

    if not args.watch:
        start_watchdog()
    cfg = load_cfg(args.config)
    for k in ("server", "token", "label"):
        if getattr(args, k):
            cfg[k] = getattr(args, k)
    if args.hello:
        sys.exit(hello(cfg))

    if args.watch:
        while True:
            try:
                run_once(cfg, args)
            except SystemExit as exc:
                print(exc, file=sys.stderr)
            except Exception as exc:  # keep the daemon alive
                print("pass failed: %s" % exc, file=sys.stderr)
            args.reset = False
            time.sleep(args.interval)
    else:
        # how this run ends goes with the next report (crashed, cut off, ok)
        health.begin()
        err = None
        try:
            run_once(cfg, args)
        except BaseException as exc:
            err = "%s: %s" % (type(exc).__name__, exc)
            raise
        finally:
            health.end(err)


if __name__ == "__main__":
    main()
