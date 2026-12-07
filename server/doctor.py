"""The doctor: checks the monitor, corrects what it safely can, reports the rest.

Two halves:

* data_checks(state) - pure, run by store.build on every refresh, so the
  app's Health card is always current: a laptop above its account, readings
  that don't fit, old readings, silent or outdated laptops, unnamed accounts,
  plans not known, an estimated 5-hour budget, a budget set below what the
  readings prove.
* system_checks() - the server side, run every 10 minutes by a systemd timer
  (`python3 server/doctor.py --fix`, see DEPLOYMENT.md): database integrity,
  disk space, nightly backup (made when missing, tested, 30 kept), expired
  sign-in sessions purged, the HTTPS certificate, service restarts, the agent
  release's fingerprint. Its report is saved in the settings table and shown
  next to the data checks.

    python3 server/doctor.py            # check and print
    python3 server/doctor.py --fix      # also correct (backup, purge), save the report

Environment: CUM_DB, CUM_BACKUP_DIR (default: <db folder>/backups),
CUM_RELEASE_DIR, CUM_PUBLIC_HOST (e.g. monitor.example.com; certificate
check skipped when unset), CUM_SERVICE (default claude-usage-monitor).
"""

import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db  # noqa: E402

UTC = timezone.utc
REPORT_KEY = "doctor"
BACKUP_EVERY = timedelta(hours=24)
BACKUP_LATE = timedelta(hours=26)
BACKUPS_KEPT = 30
STALE_READING_H = 12
SILENT_FOR = timedelta(hours=1)    # agents check in every 5 minutes, even when idle
DOCTOR_LATE = timedelta(minutes=30)
CERT_WARN_DAYS = 14
DISK_MIN_FREE = 1 << 30            # 1 GB
ACTIVE = timedelta(hours=1)         # a laptop with a message this recent is working now
RECORD_STALE = timedelta(hours=2)   # the desktop app's usage record is written every ~15 min while it polls
TRAY_WINDOW = timedelta(hours=24)   # ...and it polls only this long after someone opened its tray icon
NO_READING = timedelta(hours=2)     # an account in use whose % is older than this isn't being read
PLAN_CHANGE_NEWS = timedelta(days=7)  # a plan change Claude's readings show is reported this long
CHAT_SAMPLE = timedelta(hours=6)    # desktop app seen open this recently...
CHAT_QUIET = timedelta(hours=12)    # ...with no Claude Code message for this long


def _parse(ts):
    try:
        return db.parse(ts) if ts else None
    except Exception:
        return None


def _ago(now, t):
    if not t:
        return "some time ago"
    m = int((now - t).total_seconds() // 60)
    if m < 2:
        return "just now"
    if m < 60:
        return "%d min ago" % m
    h = m // 60
    return "%d h ago" % h if h < 48 else "%d days ago" % (h // 24)


PLAN_NAMES = {"pro": "Pro", "max5": "Max", "max20": "Ultra"}       # = engine.TIER_LABEL
SELF_HEAL = "3.3.9"                   # agents from this version restart themselves through Claude's Stop hook
RESCUE_RECENT = timedelta(hours=24)   # a rescue this recent is reported
# Task Scheduler results that are normal for a task starting every minute:
# 0 ok, 0x41301 running, 0x41303 not yet run, 0x41306 ended by the user,
# 0x800710E0 one start skipped because the previous run was still going
# (seen on soren at start-up, 2026-10-27, while it reported every minute)
TASK_OK = {0, 0x41301, 0x41303, 0x41306, 0x800710E0}


def _task_failed(code):
    return code is not None and (code & 0xFFFFFFFF) not in TASK_OK


def _version_at_least(v, want):
    try:
        return [int(x) for x in str(v).split(".")[:3]] >= [int(x) for x in want.split(".")]
    except ValueError:
        return False


def _task_text(t):
    if not t:
        return ""
    if t.get("state") == "missing":
        return "; its task was missing"
    bits = ["task %s" % str(t.get("state") or "?").lower()]
    if _task_failed(t.get("last_result")):
        bits.append("last result 0x%08X" % (t["last_result"] & 0xFFFFFFFF))
    return "; " + ", ".join(bits)


_COUNTS = re.compile(r"\d+(?:[.,]\d+)?\s*(?:%|min(?:utes?)?|h(?:ours?)?|days?|weeks?|months?)?\b", re.I)


def note_key(area, text, href=None, group=None):
    """A note's stable key (2026-11-15: the bell's read / hidden marks): the
    same problem keeps its key while its numbers change ("silent for 9 h" ->
    "10 h", "2 days"), a different problem gets another."""
    base = "|".join([area or "", href or "", group or "", _COUNTS.sub("#", text or "")[:120]])
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def _safe_href(href):
    """A note's link is a page of this app: "/accounts/<id>", "/laptops/<id>" or a
    fixed page. The id (a laptop's is text the laptop chose) is URL-quoted, so it
    stays one path segment whatever it contains (2026-11-20)."""
    from urllib.parse import quote
    if not href:
        return href
    for prefix in ("/laptops/", "/accounts/"):
        if href.startswith(prefix):
            return prefix + quote(href[len(prefix):], safe="")
    return href if re.match(r"^/[A-Za-z0-9/_-]*$", href) else None


def _item(level, area, text, href=None, action=None, group=None):
    """group: items of one kind share it, so the Health page can show them as
    one row ("7 laptops used a deleted account") that opens to the list."""
    out = {"level": level, "area": area, "text": text, "key": note_key(area, text, href, group)}
    href = _safe_href(href)
    if group:
        out["group"] = group
    if href:
        out["href"] = href
    if action:
        out["action"] = action
    return out


# --------------------------------------------------------------------------
# data checks (pure, on the app's state)
# --------------------------------------------------------------------------

def data_checks(state, now):
    items = _data_checks(state, now) + _twin_checks(state, now)
    # a laptop whose notes the owner hid (its own PC): none of its agent /
    # desktop-app notes; a number that is wrong still shows
    hidden = {"/laptops/" + d["device_id"] for d in state.get("devices") or [] if d.get("notes_hidden")}
    return [x for x in items if not (x.get("href") in hidden and x.get("area") == "laptops")]


def _twin_checks(state, now):
    """Two laptops with the same name (2026-11-25, Alina Amory): one still
    switched on and reporting but with no Claude Code message for a week while
    the other is in use - most likely an old computer. Info only: removing it is
    the admin's choice."""
    items = []
    devs = [d for d in state.get("devices") or [] if d.get("twin")]
    by = {}
    for d in devs:
        by.setdefault(" ".join(str(d.get("name") or "").split()).lower(), []).append(d)
    for group in by.values():
        last = {d["device_id"]: _parse(d.get("last_message")) for d in group}
        busy = [d for d in group if last[d["device_id"]] and now - last[d["device_id"]] <= timedelta(days=7)]
        for d in group:
            t = last[d["device_id"]]
            if d in busy or not busy or d.get("status") not in ("reporting", "late"):
                continue
            items.append(_item("info", "laptops",
                               "%s has sent no Claude Code message %s, while %s is in use - most likely an older computer that is "
                               "still switched on. If nobody uses it any more, remove it on its page (its history stays)."
                               % (d["label"], ("for " + _ago(now, t).replace(" ago", "")) if t else "yet",
                                  " and ".join(x["label"] for x in busy)),
                               "/laptops/" + d["device_id"], group="old-twin"))
    return items


def _data_checks(state, now):
    items = []
    accs = {a["account_id"]: a for a in state.get("accounts", [])}
    devs = {d["device_id"]: d for d in state.get("devices", [])}
    name = lambda aid: (accs.get(aid) or {}).get("name") or aid
    dname = lambda did: (devs.get(did) or {}).get("label") or did

    # 1. a laptop above its whole account (corrected by the engine; if one
    #    shows up here it is a bug, so it is reported loudly)
    for a in accs.values():
        w = a.get("weekly") or {}
        acct = w.get("account_now_at_least")
        for d in w.get("devices") or []:
            if acct is not None and d.get("percent") is not None and d["percent"] > acct + 0.05:
                items.append(_item("bad", "numbers", "%s shows %.1f%% of %s's weekly limit, above the account's own %.1f%%."
                                   % (dname(d["device_id"]), d["percent"], a["name"], acct),
                                   "/accounts/" + a["account_id"]))
        f = a.get("five_now") or {}
        for did, p in (f.get("devices") or {}).items():
            if f.get("account_now") is not None and p is not None and p > f["account_now"] + 0.05:
                items.append(_item("bad", "numbers", "%s shows %.1f%% of %s's 5-hour limit, above the account's own %.1f%%."
                                   % (dname(did), p, a["name"], f["account_now"]), "/accounts/" + a["account_id"]))

    # 2. readings that don't fit: left out of the maths until deleted or confirmed
    for x in state.get("doubtful") or []:
        if x.get("source") == "desktop":
            continue            # the app's own samples: left out quietly, nothing for anyone to do
        items.append(_item("warn", "readings", "%s: the %s %s%% %s %s doesn't fit (%s). It is left out of the numbers%s."
                           % (x["account"], "weekly" if x["kind"] == "weekly" else "5-hour",
                              ("%g" % x["percent"]) if x.get("percent") is not None else "?",
                              "recorded by the desktop app" if x.get("source") == "desktop" else "entered",
                              _ago(now, _parse(x["at"])), x["reason"],
                              "" if x.get("source") == "desktop" else " - delete it if it was a typo"),
                           "/accounts/" + x["account_id"],
                           {"act": "delete-reading", "id": x["id"]} if x.get("id") else None))

    # 3. old % on an account in use; accounts in use with no % this week
    for a in accs.values():
        w = a.get("weekly") or {}
        used = any((d.get("units") or 0) > 0 for d in w.get("devices") or [])
        at = _parse(w.get("reported_at"))
        # a deleted account that came back by itself (used again)
        rb = a.get("restored") or {}
        if rb.get("restored_at") and _parse(rb["restored_at"]) and now - _parse(rb["restored_at"]) < timedelta(days=7):
            who = devs.get(rb.get("restored_by")) or {}
            how = ("was restored by the admin %s" if rb.get("restored_by") == "admin" else
                   "came back by itself: %s used it again %%s" % (who.get("label") or "a laptop"))
            items.append(_item("info", "accounts", ("%s " + how + ", after it had been deleted permanently %s. What's sent "
                               "from now on counts again, and laptops whose messages for it were thrown away send their "
                               "history for it again by themselves; the rest of what was deleted stays deleted.")
                               % (a["name"], _ago(now, _parse(rb["restored_at"])),
                                  _ago(now, _parse(rb.get("deleted_at"))) if rb.get("deleted_at") else "earlier"),
                               "/accounts/" + a["account_id"], group="account-back"))
        # first, what the admin must tell us (asked whatever else is said below)
        ask = {"act": "ask-plan", "account_id": a["account_id"]}
        pc = a.get("plan_change")
        if pc and _parse(pc.get("at")) and now - _parse(pc["at"]) <= PLAN_CHANGE_NEWS:
            # Claude's own readings show a plan change (2026-11-10, indigo Ultra -> Max)
            how = ("Claude stopped reporting a 5-hour limit for it - only Ultra has none"
                   if pc.get("ultra_now") else "Claude reports a 5-hour limit for it again - Ultra has none")
            when = _ago(now, _parse(pc["at"]))
            if a.get("tier_source") == "changed" and a.get("tier_confidence") == "low":
                items.append(_item("warn", "accounts", "%s changed its plan %s: %s. It was %s; which plan is it now? Until you "
                                   "pick, it counts as %s." % (a["name"], when, how, PLAN_NAMES.get(pc.get("from"), pc.get("from")),
                                                               PLAN_NAMES.get(a.get("tier"), a.get("tier"))),
                                   "/accounts/" + a["account_id"], dict(ask, detected=a.get("tier"))))
            else:
                items.append(_item("info", "accounts", "%s changed its plan %s: %s -> %s (%s)." % (
                    a["name"], when, PLAN_NAMES.get(pc.get("from"), pc.get("from")), PLAN_NAMES.get(a.get("tier"), a.get("tier")), how),
                    "/accounts/" + a["account_id"], group="plan-change"))
        if used and (not a.get("tier") or a.get("tier_source") == "assumed"):
            # the plan couldn't be told from the readings: ask the admin, one click (v4.69: meanwhile it counts as the
            # smallest plan still possible, marked "assumed")
            least = {"max5": " (its readings say at least Max)", "pro": ""}.get(a.get("tier_at_least") or "", "")
            items.append(_item("warn", "accounts", "Which plan is %s? Claude doesn't report it and its readings don't show it "
                               "yet%s, so it counts as %s for now (assumed)." % (a["name"], least,
                                                                               PLAN_NAMES.get(a.get("tier"), a.get("tier") or "Pro")),
                               "/accounts/" + a["account_id"], ask))
        elif used and a.get("tier_source") == "detected":
            items.append(_item("info", "accounts", "%s looks like %s (detected from its readings). Confirm it, or pick its "
                               "plan:" % (a["name"], PLAN_NAMES.get(a["tier"], a["tier"])), "/accounts/" + a["account_id"],
                               dict(ask, detected=a["tier"])))
        if not a.get("named") and used:          # an old account nobody uses now: nothing to do
            items.append(_item("info", "accounts", "%s is known only by its id (desktop app). Rename it to its email."
                               % a["name"], "/accounts/" + a["account_id"]))
        if w.get("over_limit"):
            continue
        # laptops working on it right now while its own % isn't being read:
        # say which programs they use and what fixes it
        busy = [d for d in devs.values() if d.get("account_now") == a["account_id"]
                and _parse(d.get("last_message")) and now - _parse(d["last_message"]) < ACTIVE]
        if busy and (not at or now - at > NO_READING):
            apps = sorted({x["app"] for d in busy for x in (d.get("apps") or [])})
            # (no reading yet this week, e.g. just after the reset: say so - not "last read never")
            items.append(_item("info", "readings",
                               "%s: %s it is estimated from every message of %s%s, "
                               "updated every minute. Exact readings come from the Claude desktop app's own check and from "
                               "Claude Code in a terminal."
                               % (a["name"], ("its exact %% was last read %s; since then" % _ago(now, at)) if at
                                  else "no exact reading this week yet;",
                                  " and ".join(d["label"] for d in busy),
                                  (" (with %s)" % ", ".join(apps)) if apps else ""),
                               "/accounts/" + a["account_id"], group="estimated"))
            continue
        if at:
            age_h = (now - at).total_seconds() / 3600
            grew = (w.get("account_now_at_least") or w.get("reported") or 0) - (w.get("reported") or 0)
            if age_h > STALE_READING_H and grew >= 0.5:
                items.append(_item("info", "readings", "%s: the last exact weekly %% is %d h old; since then its %% is estimated from every message. "
                                   "Exact readings come from the Claude desktop app's own check and from Claude Code in a terminal."
                                   % (a["name"], age_h), "/accounts/" + a["account_id"], group="estimated"))
        elif used and a.get("tier"):
            items.append(_item("info", "readings", "%s: no exact weekly %% this week yet; it is estimated from every message until "
                               "the Claude desktop app on one of its laptops records one." % a["name"], "/accounts/" + a["account_id"], group="estimated"))

    # 4. laptops
    for d in devs.values():
        seen = _parse(d.get("last_seen"))
        ag = d.get("agent") or {}
        sample, message = _parse(d.get("last_sample")), _parse(d.get("last_message"))
        if sample and now - sample < CHAT_SAMPLE and (not message or now - message > CHAT_QUIET):
            acc = accs.get(d.get("account_now"))
            # (a laptop that never sent one: "has sent no ... yet", not "for ever")
            quiet = (("for %d days" % ((now - message).days)) if message and now - message >= timedelta(days=2)
                     else ("for %d hours" % ((now - message).total_seconds() // 3600)) if message else "yet")
            items.append(_item("info", "laptops", "%s has the Claude desktop app open%s but %s no Claude Code messages %s: "
                               "that is Claude chat, which isn't logged on the laptop, so its use shows as \"not tracked\" on the "
                               "account (the account's own %% is still read automatically)."
                               % (d["label"], (" on " + acc["name"]) if acc else "", "sent" if message else "has sent", quiet),
                               "/laptops/" + d["device_id"], group="chat-only"))
        if d.get("status") == "silent" and seen and now - seen > SILENT_FOR:
            gone = now - seen
            heals = _version_at_least(ag.get("version"), SELF_HEAL)
            items.append(_item("warn", "laptops", "%s hasn't reported for %s. It checks in every 5 minutes while it is on, "
                               "even when nobody uses Claude, so it is off or asleep - or, if it is on, its agent isn't "
                               "running. %s"
                               % (d["label"], "%d days" % gone.days if gone >= timedelta(days=2)
                                  else "%d h" % (gone.total_seconds() // 3600),
                                  "It restarts itself (and repairs its task) the next time Claude replies on that laptop; "
                                  "if it stays silent while Claude is used there, run the agent's installer on it once."
                                  if heals else
                                  "Its agent (%s) is too old to restart itself: run the agent's installer "
                                  "on it once (it keeps the laptop's name and history); from then on it restarts itself."
                                  % (ag.get("version") or "old")), "/laptops/" + d["device_id"]))
        # the setup was run again on it after the admin removed / deleted it
        rb = ag.get("restored") or {}
        if rb.get("at") and _parse(rb["at"]) and now - _parse(rb["at"]) < timedelta(days=7):
            items.append(_item("info", "laptops", "%s came back by itself: the setup was run on it again %s, after it had "
                               "been %s %s. %s" % (d["label"], _ago(now, _parse(rb["at"])),
                                                    "deleted permanently" if rb.get("from") == "deleted" else "removed",
                                                    _ago(now, _parse(rb.get("after"))) if rb.get("after") else "earlier",
                                                    "Its history is being sent again." if rb.get("from") == "deleted"
                                                    else "Its history was kept."), "/laptops/" + d["device_id"], group="laptop-back"))
        # it works on an account that was deleted permanently: everything it
        # sends for it is thrown away (2026-10-28: Upton's laptop looked idle)
        for x in ag.get("deleted_use") or []:
            last = _parse(x.get("last"))
            if not last or now - last > timedelta(days=7):
                continue
            signed = x.get("signed_in_at") and _parse(x["signed_in_at"]) and now - _parse(x["signed_in_at"]) < timedelta(hours=1)
            items.append(_item("info", "laptops",
                               "%s %s %s, which was deleted permanently - its old history for it (from before the delete) "
                               "is thrown away (%d message%s and %d %% reading%s since %s, last %s). Nothing to do: if anyone "
                               "works on that account again, it comes back by itself and this laptop sends that history again."
                               % (d["label"], "is signed in to" if signed else "has been using", x.get("name"),
                                  x.get("events") or 0, "" if (x.get("events") or 0) == 1 else "s",
                                  x.get("samples") or 0, "" if (x.get("samples") or 0) == 1 else "s",
                                  _ago(now, _parse(x.get("first"))), _ago(now, last)), "/laptops/" + d["device_id"], group="deleted-use:" + str(x.get("name"))))
        # agent 3.3.9: how the agent is running, and why it wasn't
        h = ag.get("health") or {}
        t = h.get("task") or {}
        res = (h.get("rescue") or {})
        # Only a rescue that had to repair the task is a fault: a run started
        # after the computer slept (the task hadn't run, it is fine) is
        # normal (Rafe, 2026-11-04: this note came back every day for nothing).
        rescued = res.get("at") and seen and _parse(res["at"]) and now - _parse(res["at"]) < RESCUE_RECENT
        if rescued and (res.get("task_fix") or t.get("state") in ("missing", "Disabled")):
            items.append(_item("warn", "laptops", "%s: its scheduled task was %s, so Claude repaired it and restarted the agent "
                               "(%s)%s. It keeps working; if this repeats, run the agent's installer on it once."
                               % (d["label"], "switched off or missing", res.get("did") or "run started", _task_text(t)),
                               "/laptops/" + d["device_id"]))
        elif t.get("state") in ("missing", "Disabled"):
            items.append(_item("warn", "laptops", "%s: its scheduled task is %s%s. The agent repairs it the next time Claude "
                               "replies there; or run the agent's installer on it once."
                               % (d["label"], "missing" if t["state"] == "missing" else "switched off", ""),
                               "/laptops/" + d["device_id"]))
        elif _task_failed(t.get("last_result")) and d.get("status") != "reporting":
            # only worth saying when the laptop has stopped reporting: then it's the cause
            items.append(_item("warn", "laptops", "%s: Windows says the agent's last scheduled run failed (code 0x%08X)."
                               % (d["label"], t["last_result"] & 0xFFFFFFFF), "/laptops/" + d["device_id"]))
        if ag.get("needs_reinstall"):
            items.append(_item("warn", "laptops", "%s runs an agent older than 3.0: reinstall it once." % d["label"],
                               "/laptops/" + d["device_id"]))
        elif ag.get("update_available") and not _auto_updates(ag.get("version")):
            items.append(_item("info", "laptops", "%s runs agent %s, which can't update itself: run Update once on it."
                               % (d["label"], ag.get("version")), "/laptops/" + d["device_id"]))
        if ag.get("error"):
            items.append(_item("warn", "laptops", "%s: last agent update failed (%s)." % (d["label"], ag["error"]),
                               "/laptops/" + d["device_id"]))
    # 4b. the desktop app's usage record (agent 3.3.2+ reports what it sees)
    for d in devs.values():
        dg = d.get("desktop") or {}
        if not dg or dg.get("error"):
            continue
        uses_app = any(x.get("entrypoint") == "claude-desktop" and _parse(x.get("last")) and now - _parse(x["last"]) < ACTIVE
                       for x in d.get("apps") or [])
        changed, latest, sent = _parse(dg.get("changed")), _parse(dg.get("latest")), _parse(dg.get("sent_upto"))
        tray = _parse(dg.get("tray_open"))
        href = "/laptops/" + d["device_id"]
        if dg.get("app") is False and uses_app:
            # messages from the desktop app, but the agent finds none of its data:
            # an app update moved its folder (it did on 2026-10-20)
            items.append(_item("warn", "laptops", "%s works in the Claude desktop app, but its agent can't find the app's "
                               "data folder (an app update may have moved it), so the account's exact %% and the desktop "
                               "app's account can't be read there. Update the monitor's agent." % d["label"], href, group="desktop-folder"))
        elif dg.get("app") and not dg.get("file") and uses_app:
            items.append(_item("warn", "laptops", "%s uses the Claude desktop app, but the app keeps no usage record there, so the "
                               "account's %% can't be read from it. Update the Claude desktop app on that laptop." % d["label"], href, group="desktop-norecord"))
        elif dg.get("file") and uses_app and tray and now - tray > TRAY_WINDOW and (not changed or now - changed > RECORD_STALE):
            # the app's own rule: it polls the % only for a day after its tray icon was opened
            items.append(_item("info", "laptops", "%s: the Claude desktop app paused its own exact check of the account's %% "
                               "%s (it pauses when its tray icon wasn't opened for a day; last opened %s). Nothing is lost: the "
                               "%% keeps updating from every message, every minute. Clicking the Claude icon next to the clock "
                               "resumes the exact check."
                               % (d["label"], _ago(now, changed) if changed else "", _ago(now, tray)), href, group="desktop-paused"))
        elif dg.get("file") and uses_app and changed and now - changed > RECORD_STALE:
            items.append(_item("warn" if tray else "info", "laptops",
                               "%s works in the Claude desktop app, but the app's own exact check of the account's %% hasn't run "
                               "since %s%s. Nothing is lost: the %% keeps updating from every message, every minute."
                               % (d["label"], _ago(now, changed),
                                  " although its tray icon was opened %s - check that laptop's internet connection" % _ago(now, tray)
                                  if tray else " (the app pauses it when its tray icon wasn't opened for a day)"),
                               href, group="desktop-paused"))
        elif latest and now - latest < RECORD_STALE and dg.get("latest_org_known") is False:
            items.append(_item("warn", "laptops", "%s: the desktop app's latest usage entry is for an organization the agent can't "
                               "match to an account, so it isn't counted. Open one Claude Code session in the desktop app on "
                               "that account once." % d["label"], href, group="desktop-org"))
        elif latest and sent and latest - sent > RECORD_STALE:
            sk = dg.get("skipped") or {}
            if sk.get("shared_org") or sk.get("unknown_org"):
                # nothing is broken: the agent can't tell whose those entries are
                n = (sk.get("shared_org") or 0) + (sk.get("unknown_org") or 0)
                items.append(_item("info", "laptops", "%s: %d of the desktop app's usage entries since %s can't be matched to "
                                   "an account (%s), so they aren't counted. New entries are, as long as the agent runs."
                                   % (d["label"], n, _ago(now, sent),
                                      "their organization is used by more than one account on that laptop, from before the "
                                      "agent was installed" if sk.get("shared_org") else
                                      "their organization isn't filed under any account on that laptop"), href, group="desktop-unmatched"))
            else:
                items.append(_item("warn", "laptops", "%s: the desktop app's usage entries since %s haven't reached the server (%s)."
                                   % (d["label"], _ago(now, sent), dg.get("last_result") or "no result yet"), href, group="desktop-sending"))

    for did in state.get("unlinked") or []:
        items.append(_item("warn", "laptops", "%s reports usage but no account (old agent?) - its usage isn't counted for any account."
                           % dname(did), "/laptops/" + did))

    # 5. the budget
    fits = state.get("fits") or {}
    for k, label in (("weekly", "weekly"), ("5h", "5-hour")):
        f = fits.get(k) or {}
        if f.get("source") == "set" and f.get("floor") and f.get("budget") and f["budget"] < f["floor"] * 0.98:
            items.append(_item("warn", "budget", "Your %s Pro budget ($%.2f) is below what the readings prove ($%.2f): some laptops may show more than their account. Raise it or use the learned one."
                               % (label, f["budget"], f["floor"]), "/setup"))
    if (fits.get("5h") or {}).get("source") == "estimate":
        items.append(_item("info", "budget", "5-hour figures are estimated from the weekly budget until someone types a 5-hour % from /usage once.",
                           "/accounts"))

    # 6. the weekly Fable limit reached (2026-11-24): Fable and Mythos stop on the
    #    account until its reset; other models still work. Gone by itself at the reset.
    for a in accs.values():
        f = a.get("fable") or {}
        end = _parse(f.get("end"))
        if not f.get("limit") or not end or end <= now:
            continue
        mins = int((end - now).total_seconds() // 60)
        left = "%d min" % mins if mins < 60 else "%d h" % (mins // 60) if mins < 48 * 60 else "%d days" % (mins // 1440)
        who = [dname(d) for d in f.get("hit_by") or []]
        items.append(_item("warn", "accounts",
                           "%s reached its weekly Fable limit %s%s. Fable and Mythos stop on it until the reset in %s; "
                           "other models still work." % (a["name"], _ago(now, _parse(f.get("limit_at"))),
                                                         (" (Claude told %s)" % " and ".join(who)) if who else "", left),
                           "/accounts/" + a["account_id"], group="fable-limit"))
    return items


def _auto_updates(version):
    try:
        return tuple(int(x) for x in str(version).split(".")[:2]) >= (3, 2)
    except ValueError:
        return False


def health(state, conn, now):
    """The Health card's data: data checks + the latest system report."""
    items = data_checks(state, now)
    sysrep = None
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (REPORT_KEY,)).fetchone()
        sysrep = json.loads(row["value"]) if row else None
    except Exception:
        sysrep = None
    if sysrep:
        at = _parse(sysrep.get("at"))
        if at and now - at > DOCTOR_LATE:
            items.append(_item("warn", "server", "The server checks last ran %d minutes ago (they run every 10)."
                               % ((now - at).total_seconds() // 60)))
        items.extend(x for x in sysrep.get("items", []) if x.get("level") != "ok")
    order = {"bad": 0, "warn": 1, "info": 2}
    items.sort(key=lambda x: order.get(x["level"], 3))
    return {"checked_at": db.iso(now), "items": items,
            "system": {"at": sysrep.get("at"), "ok": [x["text"] for x in sysrep.get("items", []) if x.get("level") == "ok"],
                       "fixed": sysrep.get("fixed", [])} if sysrep else None}


# --------------------------------------------------------------------------
# system checks (server side, by the timer)
# --------------------------------------------------------------------------

def _backup(src_path, dest_dir, now):
    os.makedirs(dest_dir, mode=0o700, exist_ok=True)
    dest = os.path.join(dest_dir, "auto-%s.db" % now.strftime("%Y%m%d-%H%M"))
    src = sqlite3.connect(src_path)
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    os.chmod(dest, 0o600)
    # restore test: the copy opens, is intact and has the data
    chk = sqlite3.connect(dest)
    try:
        ok = chk.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        n = chk.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0]
    finally:
        chk.close()
    return dest, ok, n


def _backups(dest_dir):
    try:
        names = sorted(n for n in os.listdir(dest_dir) if n.startswith("auto-") and n.endswith(".db"))
    except OSError:
        return []
    return [os.path.join(dest_dir, n) for n in names]


def _cert_days(host, port=443, timeout=8):
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as s:
            cert = s.getpeercert()
    end = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    return (end - datetime.now(UTC)).total_seconds() / 86400


def system_checks(fix=False, now=None):
    now = now or datetime.now(UTC)
    items, fixed = [], []
    path = db.DB_PATH
    conn = db.connect()
    try:
        prev = None
        try:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (REPORT_KEY,)).fetchone()
            prev = json.loads(row["value"]) if row else None
        except Exception:
            prev = None

        # database
        qc = conn.execute("PRAGMA quick_check").fetchone()[0]
        items.append(_item("ok" if qc == "ok" else "bad", "server",
                           "Database intact." if qc == "ok" else "Database check failed: %s" % qc))
        size = os.path.getsize(path) if os.path.exists(path) else 0
        free = shutil.disk_usage(os.path.dirname(path) or ".").free
        items.append(_item("ok" if free > DISK_MIN_FREE else "bad", "server",
                           "Disk: %.1f GB free, database %.1f MB." % (free / 2**30, size / 2**20)))

        # expired sign-in sessions
        if fix:
            with conn:
                n = conn.execute("DELETE FROM sessions WHERE expires_at < ?", (db.iso(now),)).rowcount
            if n:
                fixed.append("Removed %d expired sign-in session%s." % (n, "" if n == 1 else "s"))

        # backups
        bdir = os.environ.get("CUM_BACKUP_DIR") or os.path.join(os.path.dirname(path), "backups")
        have = _backups(bdir)
        newest = None
        if have:
            newest = datetime.fromtimestamp(os.path.getmtime(have[-1]), UTC)
        if fix and (newest is None or now - newest >= BACKUP_EVERY):
            try:
                dest, ok, n = _backup(path, bdir, now)
                if ok:
                    fixed.append("Backup made and tested (%d messages)." % n)
                    newest = now
                else:
                    items.append(_item("bad", "server", "The new backup %s failed its check." % os.path.basename(dest)))
            except Exception as exc:
                items.append(_item("bad", "server", "Backup failed: %s" % exc))
            have = _backups(bdir)
            for old in have[:-BACKUPS_KEPT]:
                try:
                    os.remove(old)
                except OSError:
                    pass
            have = _backups(bdir)
        if newest is None:
            items.append(_item("warn" if not fix else "bad", "server", "No automatic backup yet."))
        elif now - newest > BACKUP_LATE:
            items.append(_item("bad", "server", "The newest backup is %d hours old." % ((now - newest).total_seconds() // 3600)))
        else:
            items.append(_item("ok", "server", "Backups: %d kept, newest %d hours old." % (len(have), (now - newest).total_seconds() // 3600)))

        # certificate
        host = os.environ.get("CUM_PUBLIC_HOST")
        if host:
            try:
                days = _cert_days(host)
                items.append(_item("ok" if days >= CERT_WARN_DAYS else "bad", "server",
                                   "HTTPS certificate valid for %d more days." % days))
            except Exception as exc:
                items.append(_item("warn", "server", "Couldn't check the HTTPS certificate: %s" % exc))

        # service restarts (systemd)
        svc = os.environ.get("CUM_SERVICE", "claude-usage-monitor")
        restarts = None
        try:
            out = subprocess.run(["systemctl", "show", "-p", "NRestarts", "--value", svc], capture_output=True,
                                 text=True, timeout=10)
            restarts = int(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip().isdigit() else None
        except Exception:
            restarts = None
        if restarts is not None:
            before = (prev or {}).get("restarts")
            if before is not None and restarts > before:
                items.append(_item("warn", "server", "The app restarted by itself %d time%s since the last check (crash?)."
                                   % (restarts - before, "" if restarts - before == 1 else "s")))
            else:
                items.append(_item("ok", "server", "App running, no unexpected restarts."))

        # agent release
        rel = os.environ.get("CUM_RELEASE_DIR") or os.path.join(os.path.dirname(path), "agent-release")
        mpath, zpath = os.path.join(rel, "manifest.json"), os.path.join(rel, "claude-usage-agent.zip")
        if os.path.exists(mpath):
            try:
                with open(mpath, encoding="utf-8") as fh:
                    m = json.load(fh)
                with open(zpath, "rb") as fh:
                    sha = hashlib.sha256(fh.read()).hexdigest()
                good = sha == m.get("sha256")
                items.append(_item("ok" if good else "bad", "server",
                                   "Agent release %s: package matches its fingerprint." % m.get("version") if good else
                                   "Agent release %s: the package doesn't match its fingerprint - laptops will refuse it. Publish it again with release.py." % m.get("version")))
            except (OSError, ValueError) as exc:
                items.append(_item("bad", "server", "Agent release unreadable: %s" % exc))

        report = {"at": db.iso(now), "items": items, "fixed": fixed, "restarts": restarts}
        if fix:
            with conn:
                conn.execute("INSERT INTO settings(key, value) VALUES(?,?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (REPORT_KEY, json.dumps(report)))
        return report
    finally:
        conn.close()


def main(argv):
    fix = "--fix" in argv
    rep = system_checks(fix=fix)
    for x in rep["items"]:
        print("%-4s %s" % (x["level"].upper(), x["text"]))
    for f in rep["fixed"]:
        print("FIX  " + f)
    return 1 if any(x["level"] == "bad" for x in rep["items"]) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
