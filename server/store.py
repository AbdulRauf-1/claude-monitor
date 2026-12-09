"""Feeds engine v3 from SQLite and shapes the app's API payload.

    state(conn, now)   -> everything the admin app shows (JSON-ready dict)
    me(conn, token)    -> one laptop's own numbers, for its private link

The engine is pure; this module owns the database reads, the plain-word
fields the pages need (names, statuses), chart series, and a short cache so
several open tabs don't recompute the whole fleet every refresh.
"""

import bisect
import itertools
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import db
import doctor
import engine
import planusage
import planchange
import untracked
import fable
import weights

CACHE_SECONDS = 20
_cache = {"at": 0.0, "value": None, "gen": 0, "asked": 0.0}
_lock = threading.Lock()
_build_lock = threading.Lock()      # one build at a time; others wait for it (2026-11-05)
WARM_AHEAD = 6                      # the server rebuilds this many seconds before the cache runs out
WARM_WHILE_VIEWED = 180             # ...while someone looked at the app in the last 3 minutes

# laptop status from its last check-in (heartbeat every 15 minutes)
REPORTING = timedelta(minutes=20)   # agents check in every 5 minutes (3.3.6+)
# history this long before a laptop first reported still counts as known
# (the installer's first upload follows the person's last messages closely)
INSTALL_MARGIN = timedelta(hours=1)
# history the desktop app filed under one account ("session") teaches the
# budget only this long before the install (2026-11-06)
SESSION_MARGIN = timedelta(hours=24)
LATE = timedelta(hours=1)
CATCHUP_RECENT = timedelta(minutes=30)     # (v4.72) a delivery this recent ...
CATCHUP_OLD = timedelta(hours=1)           # ... of messages this much older than it = catching up


def invalidate():
    with _lock:
        _cache["at"] = 0.0
        _cache["gen"] += 1


def patch(kind, item_id, **fields):
    """(v4.70) A rename shows at once: the cached numbers get the new name in place (no 17-20 s rebuild on the live data
    before the page can show it), and a rebuild is started in the background for everything else that names it."""
    with _lock:
        v = _cache["value"]
        if v is None:
            return False
        key, rows = ("account_id", v.get("accounts")) if kind == "account" else ("device_id", v.get("devices"))
        hit = False
        for r in rows or []:
            if r.get(key) == item_id:
                r.update(fields)
                hit = True
        _cache["gen"] += 1                     # a build already going started before the rename: its result is stale
        if _cache["at"]:
            _cache["at"] = min(_cache["at"], time.time() - CACHE_SECONDS + WARM_AHEAD)   # the builder rebuilds soon
        return hit


def needs_warming():
    """True when the background builder should rebuild now: someone looked
    recently and the numbers are about to run out (or were invalidated by a
    new report), so the next page load finds them ready instead of waiting."""
    with _lock:
        viewed = time.time() - _cache["asked"] < WARM_WHILE_VIEWED
        return viewed and (_cache["value"] is None or time.time() - _cache["at"] > CACHE_SECONDS - WARM_AHEAD)


def warm(conn):
    """Rebuild in the background (app.py's builder thread)."""
    with _build_lock:
        with _lock:
            gen = _cache["gen"]
        value = build(conn, datetime.now(timezone.utc))
        with _lock:
            _cache["value"] = value
            _cache["at"] = time.time() if _cache["gen"] == gen else 0.0


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def _parse(ts):
    return db.parse(ts) if ts else None


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------

def load(conn):
    """Engine inputs plus the raw rows the payload needs."""
    accounts, info = {}, {}
    for r in conn.execute("SELECT account_id, email, name, plan, tier_override, hidden_at, restored_at, restored_by, org_id, "
                          "deleted_at, weekly_reset, weekly_reset_by FROM accounts"):
        accounts[r["account_id"]] = engine.Account(
            r["account_id"],
            reported_tier=engine.tier_from_text(r["plan"]),
            override_tier=r["tier_override"] if r["tier_override"] in engine.TIERS else None)
        info[r["account_id"]] = dict(r)
    # a plan change Claude's own readings show (2026-11-10, indigo Ultra -> Max
    # while every laptop still reported Ultra)
    for aid, ch in planchange.detect(conn, accounts).items():
        a = accounts[aid]
        a.changed_at, a.ultra_now, a.tier_before = (ch["last_old"], ch["first_new"]), ch["ultra_now"], ch["tier_before"]
        info[aid]["plan_change"] = {"from": ch["tier_before"], "after": _iso(ch["last_old"]), "at": _iso(ch["first_new"]),
                                    "ultra_now": ch["ultra_now"]}
    # how much each model version counts toward Claude's limits (weights.py,
    # 2026-11-09): every % below is of weighted use; the $ shown stay API-equivalent
    W = weights.current(conn)["weights"]
    load.weights = W
    events, certain = [], []
    for r in conn.execute("SELECT device_id, account_id, ts, usd, acct_src, model FROM usage_events "
                          "WHERE account_id IS NOT NULL AND COALESCE(model,'') != '<synthetic>'"):
        events.append(engine.Event(r["device_id"], r["account_id"], _parse(r["ts"]), (r["usd"] or 0.0) * weights.weight(r["model"], W)))
        certain.append(r["acct_src"])
    readings, raw_readings = [], []
    for r in conn.execute("SELECT id, account_id, kind, captured_at, percent_used, resets_at, device_id "
                          "FROM limit_snapshots WHERE account_id IS NOT NULL AND kind IN ('weekly','5h')"):
        typed = r["device_id"] == "dashboard-entry"
        readings.append(engine.Reading(r["account_id"], r["kind"], _parse(r["captured_at"]), r["percent_used"],
                                       _parse(r["resets_at"]), whole=typed, auto=not typed))
        raw_readings.append(dict(r, source="typed" if typed else "terminal"))
    devices = {r["device_id"]: dict(r) for r in conn.execute(
        "SELECT device_id, label, display_name, platform, first_seen, last_seen, account_id, "
        "agent_version, agent_os, agent_python, agent_error, capture_at, capture_limits, hidden_at, link_off, desktop_diag, "
        "agent_health, deleted_use, restored_at, restored_from, restored_after, notes_hidden FROM devices")}
    since = db.iso(datetime.now(timezone.utc) - timedelta(days=8))
    # (..., API-equivalent $, weighted use): the last item is what counts toward the limit
    model_rows = [(r["device_id"], r["account_id"], _parse(r["ts"]), r["model"] or "unknown", r["input_tokens"] or 0,
                   r["output_tokens"] or 0, r["cache_write"] or 0, r["cache_read"] or 0, r["usd"] or 0.0,
                   (r["usd"] or 0.0) * weights.weight(r["model"], W))
                  for r in conn.execute(
                      "SELECT device_id, account_id, ts, model, input_tokens, output_tokens, cache_write, cache_read, usd "
                      "FROM usage_events WHERE account_id IS NOT NULL AND ts >= ? "
                      "AND COALESCE(model,'') != '<synthetic>'", (since,))]
    # the desktop app's samples (agent 3.3+): automatic readings, their
    # windows worked out from the known resets and the samples themselves
    known_w, known_5 = {}, {}
    for r in raw_readings:
        if r["resets_at"]:
            (known_w if r["kind"] == "weekly" else known_5).setdefault(r["account_id"], []).append(_parse(r["resets_at"]))
    # a weekly reset the owner / an admin set (claude-denim, 2026-11-04: "it
    # resets Wednesday 8 am PKT"), checked against the readings when it was set
    for aid, x in info.items():
        if x.get("weekly_reset") and _parse(x["weekly_reset"]):
            known_w.setdefault(aid, []).append(_parse(x["weekly_reset"]))
    ev_times = {}
    for r in model_rows:
        ev_times.setdefault(r[1], []).append(r[2])
    # (samples a laptop filed under the wrong account while switching are left out, 2026-11-12)
    pu = [(aid, t, fh, sd) for aid, t, _dev, fh, sd in
          planusage.load(conn, datetime.now(timezone.utc) - timedelta(days=36))]
    # each account's messages, to narrow a reset seen only loosely: half a point
    # of the week, set high (a Pro week as $3,000) so it never narrows too far
    since36 = datetime.now(timezone.utc) - timedelta(days=36)
    units = {}
    for e in events:
        if e.ts >= since36:
            units.setdefault(e.account_id, []).append((e.ts, e.units))
    for v in units.values():
        v.sort()
    thresholds = {aid: 0.005 * 3000.0 * engine.mult("weekly", a.reported_tier or "max20") for aid, a in accounts.items()}
    spans = {}
    for aid, kind, t, pct, resets, approx in planusage.readings(pu, known_w, known_5, ev_times, units, thresholds, spans):
        readings.append(engine.Reading(aid, kind, t, pct, resets, whole=True, approx=approx, auto=True))
        raw_readings.append({"id": None, "account_id": aid, "kind": kind, "captured_at": db.iso(t), "percent_used": pct,
                             "resets_at": db.iso(resets), "device_id": "desktop-app", "source": "desktop", "approx": approx})
    for aid, span in spans.items():
        if aid in info:
            info[aid]["reset_span"] = span          # a weekly reset seen only to within hours
    # per laptop: its latest desktop-app sample and latest Claude Code message
    # (an app that is open while no Code messages come = Claude chat, which
    # no laptop logs)
    for r in conn.execute("SELECT device_id, MAX(t) AS t FROM plan_usage GROUP BY device_id"):
        if r["device_id"] in devices:
            devices[r["device_id"]]["last_sample"] = r["t"]
    for r in conn.execute("SELECT device_id, MAX(ts) AS ts FROM usage_events GROUP BY device_id"):
        if r["device_id"] in devices:
            devices[r["device_id"]]["last_message"] = r["ts"]
    # (v4.72, the admin: "sometimes it takes too long, and we don't know even if the data shown is correct") a laptop
    # CATCHING UP: in the last CATCHUP_RECENT it delivered messages, but the newest message it has is more than
    # CATCHUP_OLD older than that delivery - it is sending use from earlier (it was off or offline); its figures may
    # still rise. Live 2026-12-09: Farley's agent sent nothing for 5 h one morning and then caught up.
    _now = datetime.now(timezone.utc)
    for r in conn.execute("SELECT device_id, MAX(at) AS at FROM ingest_log WHERE events_new > 0 AND at >= ? GROUP BY device_id",
                          (db.iso(_now - CATCHUP_RECENT),)):
        d_ = devices.get(r["device_id"])
        last = _parse(d_.get("last_message")) if d_ else None
        at = _parse(r["at"])
        if d_ is not None and last and at and at - last > CATCHUP_OLD:
            d_["catching_up"] = {"delivered_at": r["at"], "newest_message": d_.get("last_message")}
    # which Claude program each laptop uses (agent 3.3.1+ sends it per message)
    for r in conn.execute("SELECT device_id, entrypoint, COUNT(*) AS n, MAX(ts) AS last FROM usage_events "
                          "WHERE entrypoint IS NOT NULL AND ts >= ? GROUP BY device_id, entrypoint",
                          (db.iso(datetime.now(timezone.utc) - timedelta(days=7)),)):
        if r["device_id"] in devices:
            devices[r["device_id"]].setdefault("apps", []).append(
                {"app": app_label(r["entrypoint"]), "entrypoint": r["entrypoint"], "messages": r["n"], "last": r["last"]})
    settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
    links = {r["device_id"]: dict(r) for r in conn.execute(
        "SELECT token, device_id, created_at, last_used FROM share_links WHERE revoked_at IS NULL "
        "ORDER BY created_at")}
    load.certain = certain               # per event: session | log | guess | None (agent before 3.3.4)
    return accounts, info, events, readings, raw_readings, devices, links, model_rows, settings


APPS = {"claude-desktop": "Claude desktop app", "cli": "terminal", "claude-vscode": "VS Code",
        "claude-jetbrains": "JetBrains", "sdk-ts": "Agent SDK", "sdk-py": "Agent SDK", "sdk-cli": "Agent SDK"}


def app_build():
    """A fingerprint of the pages' code: an open tab that loaded an older one
    reloads itself (the code itself is never cached, but a tab left open keeps
    running what it loaded until it reloads)."""
    import hashlib
    h = hashlib.sha256()
    for name in ("app.js", "app.css", "index.html"):
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", name), "rb") as fh:
                h.update(fh.read())
        except OSError:
            pass
    return h.hexdigest()[:12]


def _deleted_use(conn, text):
    """Use a laptop sent for permanently deleted accounts, with their names."""
    d = _json(text) or {}
    if not d:
        return None
    names = {r[0]: r[1] for r in conn.execute("SELECT id, label FROM blocked WHERE kind='account'")}
    return [dict(v, account_id=k, name=names.get(k) or ("Account " + k[:8])) for k, v in d.items()]


def _json(text):
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def app_label(entrypoint):
    return APPS.get(entrypoint or "", entrypoint or "unknown")


def latest_release():
    path = os.path.join(os.environ.get("CUM_RELEASE_DIR") or
                        os.path.join(os.path.dirname(db.DB_PATH), "agent-release"), "manifest.json")
    try:
        with open(path, encoding="utf-8") as fh:
            m = json.load(fh)
        return {k: m.get(k) for k in ("version", "released_at", "notes")}
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------
# shaping
# --------------------------------------------------------------------------

def account_name(info, aid):
    i = info.get(aid) or {}
    return i.get("email") or i.get("name") or "Account %s" % aid[:8]


def _window_json(w):
    if not w:
        return None
    out = {}
    for k, v in w.items():
        if k == "readings":
            out[k] = [{"at": _iso(t), "percent": p} for t, p in v]
        elif k == "devices":
            out[k] = [{dk: (_iso(dv) if isinstance(dv, datetime) else dv) for dk, dv in d.items()} for d in v]
        elif isinstance(v, datetime):
            out[k] = _iso(v)
        else:
            out[k] = v
    return out


REMOVED = "_removed"      # all removed laptops of an account, as one entry


def _fold_removed(w, hidden):
    """Removed laptops still count toward the account; show them as one
    "Removed laptops" entry instead of by name."""
    if not w or not w.get("devices"):
        return w
    gone = [d for d in w["devices"] if d["device_id"] in hidden]
    if not gone:
        return w
    keep = [d for d in w["devices"] if d["device_id"] not in hidden]
    merged = {"device_id": REMOVED}
    for k in ("units", "percent", "share_of_tracked", "share_of_account", "beyond_units", "beyond_percent", "percent_low"):
        vals = [d.get(k) for d in gone]
        merged[k] = None if any(v is None for v in vals) else sum(vals)
    if merged.get("share_of_account") is not None:
        merged["share_of_account"] = min(merged["share_of_account"], 1.0)
    w = dict(w, devices=sorted(keep + [merged], key=lambda d: -(d.get("units") or 0)))
    return w


def _series(usage, aid, w, now, step_hours=3, hidden_ids=()):
    """Chart data for an account's current window: per-laptop % over time
    (rate x cumulative usage) and the account's readings."""
    start = w["window_start"]
    budget = w.get("budget")
    times, t = [], start
    while t < now:
        times.append(t)
        t += timedelta(hours=step_hours)
    times.append(now)
    devs = {}
    for d in w["devices"]:
        ids = hidden_ids if d["device_id"] == REMOVED else [d["device_id"]]
        vals = [sum(usage.device(aid, i, start, x) for i in ids) for x in times]
        devs[d["device_id"]] = [round(100.0 * v / budget, 3) if budget else None for v in vals]
    return {"t": [_iso(x) for x in times], "devices": devs,
            "readings": [{"at": _iso(at), "percent": p} for at, p in (w.get("readings") or [])]}


def model_label(model):
    """claude-opus-4-1-20250805 -> Opus 4.1; claude-3-5-sonnet-... -> Sonnet 3.5;
    claude-fable-5-2 -> Fable 5.2, claude-mythos-5-2 -> Mythos 5.2 - any family
    and version, read like the weights read them (2026-11-11)."""
    v = weights.version(model)
    if v is None or v == "claude":
        return model or "unknown"
    fam, *ver = v.split("-")
    return (fam.capitalize() + " " + ".".join(ver)).strip()


def _models(rows, start, end, budget):
    """Per model: messages, tokens, API-equivalent $, % of the limit (weighted
    use), share of the limit used."""
    agg = {}
    for (_, _, ts, model, inp, out, cw, cr, usd, units) in rows:
        if not (start <= ts <= end):
            continue
        k = model_label(model)
        a = agg.setdefault(k, {"model": k, "messages": 0, "input": 0, "output": 0, "cache_write": 0,
                               "cache_read": 0, "usd": 0.0, "units": 0.0})
        a["messages"] += 1
        a["input"] += inp
        a["output"] += out
        a["cache_write"] += cw
        a["cache_read"] += cr
        a["usd"] += usd
        a["units"] += units
    total = sum(a["units"] for a in agg.values())
    out = []
    for a in agg.values():
        a["tokens"] = a["input"] + a["output"] + a["cache_write"]
        a["percent"] = 100.0 * a["units"] / budget if budget else None
        a["share"] = a["units"] / total if total else 0.0
        out.append(a)
    return sorted(out, key=lambda a: -a["units"])


def _model_series(rows, start, now, budget, step_hours=3):
    """Cumulative use per model over the window, as % of the limit (or $
    while the budget isn't known)."""
    times, t = [], start
    while t < now:
        times.append(t)
        t += timedelta(hours=step_hours)
    times.append(now)
    by = {}
    for (_, _, ts, model, *_rest) in rows:
        if start <= ts <= now:
            by.setdefault(model_label(model), []).append((ts, _rest[-1]))
    series = {}
    for k, pts in by.items():
        pts.sort()
        vals, acc, i = [], 0.0, 0
        for x in times:
            while i < len(pts) and pts[i][0] <= x:
                acc += pts[i][1]
                i += 1
            vals.append(round(100.0 * acc / budget, 3) if budget else round(acc, 4))
        series[k] = vals
    return {"t": [_iso(x) for x in times], "models": series, "unit": "percent" if budget else "usd"}


FIVE = timedelta(hours=5)
# Until a 5-hour % has been seen anywhere, the 5-hour budget is estimated as
# this share of the weekly one (marked "estimate" on every page).
FIVE_PER_WEEK = 0.075   # a Pro 5-hour window ~ 7.5% of a Pro week (161 / 2018, 2026-10-26)
OWN5_MIN_RISE, OWN5_MIN_USD, OWN5_STEPS, OWN5_SPREAD, OWN5_BIG_RISE = 5.0, 10.0, 8, 1.6, 30.0   # an account's own 5-hour budget: rises of 5+ points with $10+ used, the last 8 agreeing within 1.6x
SAME_RESET = timedelta(minutes=30)      # typed reset times are copied by hand


def _known_windows(resets):
    """Windows /usage told us about: [(start, end)], one per reset time
    (typed copies within 30 minutes are one window), never overlapping.
    Where two overlap the newer one wins: it was seen later, so the window
    before it had ended by its start (claude-cyan, 2026-10-30: its % fell
    34 -> 2 at 10:25, a window guessed to run 09:22-14:22 had kept 34% on
    the page and pushed the real one to 14:22-15:10)."""
    out = []
    for r in sorted(resets):
        if out and r - out[-1][1] <= SAME_RESET:
            continue
        start = r - FIVE
        while out and start < out[-1][1]:
            if start <= out[-1][0]:
                out.pop()
            else:
                out[-1] = (out[-1][0], start)
        out.append((start, r))
    return out


FIVE_DAYS = timedelta(days=35)          # 5-hour windows kept for History and the lists (2026-11-13)


def _five_limit(w):
    """Did the account reach its 5-hour limit in this window? Claude said so
    (a reading at 100%), or the estimate reached it."""
    return bool(not w.get("no_limit") and ((w.get("reported") or 0) >= engine.CAPPED
                                          or (w.get("account_now") or 0) >= engine.CAPPED or w.get("near_limit")))


def _five_json(w, hidden, now):
    devs, beyond = {}, {}
    for did, v in w["dev_pct"].items():
        k = REMOVED if did in hidden else did
        devs[k] = devs.get(k, 0.0) + v
    for did, v in w["dev_beyond"].items():
        k = REMOVED if did in hidden else did
        beyond[k] = beyond.get(k, 0.0) + v
    acct = w.get("account_now")
    return {"start": _iso(w["start"]), "end": _iso(w["end"]), "current": w["start"] <= now < w["end"],
            "exact": not w["about"], "estimate": w["estimate"], "no_limit": w.get("no_limit", False),
            "account": acct, "reported": w["reported"], "account_exact": w["account_exact"],
            "limit": _five_limit(w), "near_limit": w.get("near_limit", False),
            "devices": {k: round(v, 3) for k, v in devs.items()}, "beyond": {k: round(v, 3) for k, v in beyond.items()},
            "not_tracked": round(max((acct or 0.0) - sum(devs.values()), 0.0), 3) if acct is not None else None,
            # (2026-11-25) measured only where Claude's own reading is the figure; otherwise
            # the window's % is estimated (its own pace from another window), and so is this
            "not_tracked_est": not w["account_exact"]}


def _five_hour_windows(rows, resets, since, now=None):
    """An account's 5-hour windows. A window /usage told us about (its reset
    time) always wins. Messages outside those open a window of their own that
    resets 5 hours later - or earlier, where a known window starts (the real
    one must have ended by then). Known windows open now are listed even
    before this account's monitored laptops used them.
    -> [{start, end, exact, devices: {id: $}, total, events: [(ts, $, device)]}]"""
    known = _known_windows(resets)
    evs = sorted((r[2], r[0], r[-1]) for r in rows if r[2] >= since)
    out, i = [], 0
    while i < len(evs):
        ts = evs[i][0]
        k = next(((a, b) for a, b in known if a <= ts < b), None)
        if k:
            start, end, exact = k[0], k[1], True
        else:
            start, end, exact = ts, ts + FIVE, False
            nxt = next((a for a, b in known if a > ts), None)
            if nxt is not None and nxt < end:
                end = nxt
            if out and start < out[-1]["end"]:
                start = out[-1]["end"]
        w = {"start": start, "end": end, "exact": exact, "devices": {}, "total": 0.0, "events": []}
        while i < len(evs) and evs[i][0] < end:
            t, did, usd = evs[i]
            w["devices"][did] = w["devices"].get(did, 0.0) + usd
            w["total"] += usd
            w["events"].append((t, usd, did))
            i += 1
        out.append(w)
    if now is not None:
        for a, b in known:
            if a <= now < b and not any(w["exact"] and w["end"] == b for w in out):
                out.append({"start": a, "end": b, "exact": True, "devices": {}, "total": 0.0, "events": []})
        out.sort(key=lambda w: w["start"])
    return out


def _status(last_seen, now):
    if not last_seen:
        return "never"
    age = now - last_seen
    if age <= REPORTING:
        return "reporting"
    if age <= LATE:
        return "late"
    return "silent"


def device_name(d):
    return d.get("display_name") or d.get("label") or d["device_id"]


def computer(device_id):
    """The computer's own name, from the laptop's id (the agent makes it as
    <hostname>-<8 hex>): desktop-01testa-0d0d0d04 -> DESKTOP-01TESTA."""
    m = re.match(r"^(.+)-[0-9a-f]{8}$", device_id or "")
    return (m.group(1) if m else (device_id or "")).upper()


def _norm_name(n):
    return " ".join(str(n or "").split()).lower()


def shown_names(devices):
    """{device_id: the name pages show} (2026-11-25, two computers both set up as
    "Alina Amory"): a laptop's name (renamed in the app, else the one typed in
    the setup), and when another laptop in the monitor has the same name, the
    computer's name after it ("Alina Amory · DESKTOP-01TESTA"; the same computer
    name too -> its id's last 4 characters). Worked out from the current names
    every time, so a rename on the laptop or in the app adds or drops it by
    itself. Removed laptops don't count. devices: {id: row with label /
    display_name / hidden_at}."""
    groups = {}
    for did, d in devices.items():
        if not d.get("hidden_at"):
            groups.setdefault(_norm_name(device_name(dict(d, device_id=did))), []).append(did)
    out = {}
    for did, d in devices.items():
        name = device_name(dict(d, device_id=did))
        twins = [] if d.get("hidden_at") else groups.get(_norm_name(name), [])
        if len(twins) > 1:
            comp = computer(did)
            if sum(1 for t in twins if computer(t) == comp) > 1:
                comp += " #" + did[-4:]
            name = "%s · %s" % (name, comp)
        out[did] = name
    return out


def build(conn, now):
    accounts, info, events, readings, raw_readings, devices, links, model_rows, settings = load(conn)
    hidden_devs = {did for did, d in devices.items() if d.get("hidden_at")}
    hidden_accts = {aid for aid, i in info.items() if i.get("hidden_at")}
    override = {}
    for k, key in (("weekly", "budget_weekly"), ("5h", "budget_5h")):
        try:
            if settings.get(key):
                override[k] = float(settings[key])
        except ValueError:
            pass
    # the budget learns only from messages whose account is known for sure:
    # those sent since the laptop's agent was installed (its account log
    # starts then; older history is credited to the account signed in at
    # install, a guess)
    # Agent 3.3.4+ says how each message's account is known: "session" (the
    # desktop app files it under one account) and "log" (the account log
    # covers it) are certain; "guess" (older than the log) is not. Messages
    # from older agents (no mark): certain once the laptop was installed.
    # The budget's FLOORS (its guaranteed lower bounds) rest only on use the
    # agents saw happen ("sure", 2026-11-06): since each laptop's install, and
    # session-filed history only from the day before it (SESSION_MARGIN). The
    # desktop app's session folders can be wrong for old history (a session
    # started on one account and used after a switch - Upton, 2026-10-31):
    # Abbot Ravi's laptop, installed on 2026-11-06, uploaded 3,568 such
    # messages from 5-8 days before and raised the Pro week from $2,167 to
    # $2,683 within hours - every laptop's % fell and "not tracked" grew.
    # Steps between readings and plan detection still learn from all certain
    # messages (2026-10-19, Alan: leaving the same morning's use out made
    # indigo's laptops show 15% while Claude said 11%). All history still counts
    # toward the laptop and the account.
    installed = {did: _parse(d["first_seen"]) for did, d in devices.items() if d.get("first_seen")}
    src = getattr(load, "certain", None) or [None] * len(events)

    learn = [e for e, how in zip(events, src)
             if how in ("session", "log") or (how is None and e.device_id in installed
                                              and e.ts >= installed[e.device_id] - INSTALL_MARGIN)]

    def _seen(e, how):
        """Use an agent saw happen: since its install (session-filed history
        only from the day before)."""
        if how == "guess" or e.device_id not in installed:
            return False
        margin = SESSION_MARGIN if how == "session" else INSTALL_MARGIN
        return how == "log" or e.ts >= installed[e.device_id] - margin
    sure = [e for e, how in zip(events, src) if _seen(e, how)]
    report = engine.compute(now, accounts, events, readings, budget_override=override, learn_events=learn,
                            installed=installed, floor_events=sure)
    doubtful_keys = {(x["account_id"], x["kind"], x["at"]): x["reason"] for x in report.get("doubtful") or []}
    # Claude's own weekly readings (not doubtful), for the History page's past weeks
    build.week_readings = [{"account_id": x["account_id"], "at": _parse(x["captured_at"]), "percent": x["percent_used"],
                            "resets_at": _parse(x["resets_at"]), "source": x["source"]}
                           for x in raw_readings if x["kind"] == "weekly" and x["percent_used"] is not None
                           and _parse(x["captured_at"])
                           and (x["account_id"], "weekly", _parse(x["captured_at"])) not in doubtful_keys]
    usage = getattr(engine.compute, "usage", None) or engine.Usage(events)   # (v4.71) the engine's own, from just now
    release = latest_release()
    week_ago = now - timedelta(days=7)

    acc_out, removed_accounts = [], []
    for aid in accounts:
        if aid in hidden_accts:
            removed_accounts.append({"account_id": aid, "name": account_name(info, aid),
                                     "removed_at": info[aid]["hidden_at"], "org_id": info[aid].get("org_id")})
            continue
        r = report["accounts"][aid]
        t = report["tiers"][aid]
        wk, h5 = _fold_removed(r["weekly"], hidden_devs), _fold_removed(r["5h"], hidden_devs)
        # where the account's last % came from: typed, terminal, or the desktop app
        wk = dict(wk, reported_source=next((x["source"] for x in raw_readings if x["account_id"] == aid
                                            and x["kind"] == "weekly" and wk.get("reported_at")
                                            and _parse(x["captured_at"]) == wk["reported_at"]), None))
        cur_resets = wk.get("resets_at")
        # its reset seen only loosely: this week's earliest and latest (2026-11-03,
        # claude-denim: Tuesday 18:05 PKT to Wednesday 10:12 PKT, not "in 17 h")
        span = (info.get(aid) or {}).get("reset_span")
        if span and isinstance(cur_resets, datetime) and span[1] - span[0] > timedelta(minutes=90):
            mid = span[0] + (span[1] - span[0]) / 2
            k = round((cur_resets - mid) / timedelta(days=7))
            wk = dict(wk, resets_range=[_iso(span[0] + k * timedelta(days=7)), _iso(span[1] + k * timedelta(days=7))])
        # the week before this one: Claude's last reading of it (2026-11-09: after
        # a reset the account shows its new week, with where the last one ended)
        last_week = None
        if wk.get("window_known") and isinstance(wk.get("window_start"), datetime):
            ws = wk["window_start"]
            prev = [x for x in raw_readings if x["account_id"] == aid and x["kind"] == "weekly" and x["percent_used"] is not None
                    and x["resets_at"] and _parse(x["resets_at"]) and abs(_parse(x["resets_at"]) - ws) <= timedelta(minutes=90)
                    and (aid, "weekly", _parse(x["captured_at"])) not in doubtful_keys]
            top = max(prev, key=lambda x: _parse(x["captured_at"])) if prev else None
            last_week = {"ended_at": _iso(ws), "percent": top["percent_used"] if top else None,
                         "read_at": top["captured_at"] if top else None}
        hist = [dict(x, captured_at=x["captured_at"], percent=x["percent_used"])
                for x in raw_readings if x["account_id"] == aid
                and (_parse(x["captured_at"]) or now) >= (wk["window_start"] - timedelta(days=1))]
        hist.sort(key=lambda x: x["captured_at"], reverse=True)
        seen_desk = set()
        hist = [x for x in hist if x["source"] != "desktop" or not (x["kind"] in seen_desk or seen_desk.add(x["kind"]))]
        acc_out.append({
            "account_id": aid,
            "name": account_name(info, aid),
            "org_id": (info.get(aid) or {}).get("org_id"),
            "email": (info.get(aid) or {}).get("email"),
            "named": bool((info.get(aid) or {}).get("email") or (info.get(aid) or {}).get("name")),
            "tier": t.tier, "tier_source": t.source, "tier_confidence": t.confidence,
            "tier_at_least": getattr(t, "at_least", None),
            "tier_override": (info.get(aid) or {}).get("tier_override"),
            "plan_change": (dict((info.get(aid) or {})["plan_change"], to=t.tier)
                            if (info.get(aid) or {}).get("plan_change") else None),
            "weekly_reset_set": ({"at": (info.get(aid) or {}).get("weekly_reset"), "by": (info.get(aid) or {}).get("weekly_reset_by")}
                                 if (info.get(aid) or {}).get("weekly_reset") else None),
            "restored": ({k: (info.get(aid) or {}).get(k) for k in ("restored_at", "restored_by", "deleted_at")}
                         if (info.get(aid) or {}).get("restored_at") else None),
            "weekly": dict(_window_json(wk), last_week=last_week),
            "five_hour": _window_json(h5),
            "series": _series(usage, aid, wk, now, hidden_ids=sorted(hidden_devs)),
            "models": _models([r for r in model_rows if r[1] == aid], wk["window_start"], now, wk.get("budget")),
            "model_series": _model_series([r for r in model_rows if r[1] == aid], wk["window_start"], now,
                                          wk.get("budget")),
            "readings": [{"id": x["id"], "kind": x["kind"], "at": x["captured_at"], "percent": x["percent_used"],
                          "resets_at": x["resets_at"], "source": x["source"],
                          "doubtful": doubtful_keys.get((aid, x["kind"], _parse(x["captured_at"])))} for x in hist[:60]],
            "current_resets_at": _iso(cur_resets) if isinstance(cur_resets, datetime) else cur_resets,
        })

    # 5-hour windows of every account over the last week
    five = {}
    b5, five_estimate = report["fits"]["5h"].budget, False
    if not b5 and report["fits"]["weekly"].budget:
        b5, five_estimate = report["fits"]["weekly"].budget * FIVE_PER_WEEK, True
    own_from = {}                 # the steps each account's own 5-hour budget was measured from
    no5 = set()                   # Ultra accounts with no 5-hour limit
    five_own = {}
    five_all = {}                 # 35 days of windows, for History and each account's list (2026-11-13)
    # when an account had no 5-hour limit: Claude's samples then carried no 5-hour %
    # (Ultra since 2026-11-02; cobalt and indigo had one before, as Max 20x)
    regime = {}
    for aid_, t_, _d, fh_, sd_ in planusage.load(conn, now - FIVE_DAYS - timedelta(days=1)):
        if sd_ is not None:
            regime.setdefault(aid_, []).append((t_, fh_ is None))
    rows35 = {}
    for e in events:
        if e.ts >= now - FIVE_DAYS:
            rows35.setdefault(e.account_id, []).append((e.device_id, e.account_id, e.ts, e.units))
    for aid in accounts:
        rows = rows35.get(aid, [])
        rd = [x for x in raw_readings if x["account_id"] == aid and x["kind"] == "5h" and x["resets_at"]
              and (x["account_id"], "5h", _parse(x["captured_at"])) not in doubtful_keys]
        # a reset time from terminal Claude Code is exact; a typed one (copied
        # by hand) only counts where no exact one is within half an hour
        exact = {_parse(x["resets_at"]) for x in rd if x["source"] == "terminal"}
        resets = sorted(exact | {r for r in (_parse(x["resets_at"]) for x in rd if x["source"] != "terminal")
                                 if not any(abs(r - e) <= SAME_RESET for e in exact)})
        t = report["tiers"][aid]
        budget = b5 * engine.mult("5h", t.tier) if (b5 and t.tier) else None
        # Ultra has no 5-hour limit for verified accounts (claude.com/pricing,
        # 2026-11): shown only while Claude still reports a 5-hour % for it
        # (the admin, 2026-11-02) - none above 0 in the last 7 days, or the
        # desktop app's latest entry has a weekly % but no 5-hour one (cobalt and
        # indigo since 2026-11-02) = no limit
        latest = conn.execute("SELECT seven_day, five_hour FROM plan_usage WHERE account_id=? ORDER BY t DESC LIMIT 1",
                              (aid,)).fetchone()
        budget_lim = budget                   # its 5-hour limit while it had one
        if t.tier == "max20" and ((latest is not None and latest[0] is not None and latest[1] is None)
                                  or not any((x["percent_used"] or 0) > 0 and now - _parse(x["captured_at"]) <= timedelta(days=7)
                                             for x in rd)):
            no5.add(aid)
            budget = None
        wins_all = _five_hour_windows(rows, resets, now - FIVE_DAYS, now)
        # the current figures use the last 7 days' windows exactly as before (the
        # 35-day ones are only for History and nothing current moves)
        wins = _five_hour_windows(rows, resets, now - timedelta(days=7), now)
        firm = {_parse(x["resets_at"]) for x in rd if not x.get("approx")}
        # The account's own 5-hour budget, measured between two of its readings
        # in the same 5-hour window: the rise is exact and what its laptops
        # used in between is known, whatever the window's start (the windows
        # built from messages don't always line up with Claude's). Plans don't
        # scale the 5-hour limit like the weekly one (a Max 5x account measured
        # ~2x, not 5x, the Pro unit), so measured beats the multiple.
        evs = sorted((ts, u) for w in wins for ts, u, _d in w["events"])
        # (v4.71) sums over a time span from running totals - the same sums, without walking every message each time
        ev_t = [ts for ts, _u in evs]
        ev_c = [0.0] + list(itertools.accumulate(u for _ts, u in evs))

        def used_in(t0, t1):
            """units of messages with t0 < ts <= t1"""
            return ev_c[bisect.bisect_right(ev_t, t1)] - ev_c[bisect.bisect_right(ev_t, t0)]
        pts = sorted((_parse(x["captured_at"]), x["percent_used"], _parse(x["resets_at"])) for x in rd
                     if x["percent_used"] is not None and x["percent_used"] < engine.CAPPED)
        own = []
        own_from.pop(aid, None)
        i = 0
        for j in range(1, len(pts)):
            (t0, p0, r0), (t1, p1, r1) = pts[i], pts[j]
            if abs(r1 - r0) > SAME_RESET or p1 < p0:      # another window: start again from here
                i = j
                continue
            if p1 - p0 < OWN5_MIN_RISE:                    # join readings until the rise is big enough
                continue
            used = used_in(t0, t1)
            if used >= OWN5_MIN_USD:
                own.append(100.0 * used / (p1 - p0))
                own_from.setdefault(aid, []).append({"from": _iso(t0), "to": _iso(t1), "rise": p1 - p0,
                                                     "usd": round(used, 2), "budget": round(100.0 * used / (p1 - p0), 1)})
            i = j
        # used only when the steps agree (the account's laptops are all it is
        # used from); other people's use comes and goes and spreads them apart
        last = sorted(own[-OWN5_STEPS:])
        mid = last[1:-1] if len(last) >= 5 else last
        own5 = (mid[len(mid) // 2] if len(mid) % 2 else (mid[len(mid) // 2 - 1] + mid[len(mid) // 2]) / 2) \
            if len(last) >= 2 and mid[-1] / mid[0] <= OWN5_SPREAD else None
        if own5 is None and len(last) == 1 and own_from[aid][-1]["rise"] >= OWN5_BIG_RISE:
            own5 = last[0]                       # one big step is precise enough on its own
        # An account its monitored laptops alone use (its plan was detected from
        # steps that agree) that hit 100%: a 5-hour window is at most 5 hours
        # long, so its budget is at most what they used in the 5 hours before.
        capped_at = [_parse(x["captured_at"]) for x in rd if x["percent_used"] is not None
                     and x["percent_used"] >= engine.CAPPED]
        bounds = [b for b in (used_in(c - timedelta(hours=5), c) for c in capped_at) if b >= OWN5_MIN_USD]
        if own5 is None and bounds and t.source == "detected" and (budget is None or min(bounds) < budget):
            own5 = min(bounds)
        five_own[aid] = {"budget": own5, "limit_hits": len(bounds), "steps": own_from.get(aid, [])[-OWN5_STEPS:]}
        if own5:
            budget = own5
        # the account's own pace in its latest 5-hour window with a reading:
        # % per unit its laptops used (other people / chat included in
        # proportion); used after a reading when it is faster than the budget
        rate5 = None
        for w in sorted(wins, key=lambda z: z["start"]):
            got = [(_parse(x["captured_at"]), x["percent_used"]) for x in rd
                   if w["exact"] and abs(_parse(x["resets_at"]) - w["end"]) <= SAME_RESET]
            if got:
                at, pc = max(got, key=lambda z: z[1])
                used = sum(u for ts, u, _d in w["events"] if ts <= at)
                if pc >= 3.0 and used >= 20.0:
                    rate5 = pc / used
        # each window: limitless only where Claude's samples around it had no
        # 5-hour % (the open one also when the account is limitless now)
        reg = regime.get(aid) or []
        reg_t = [x[0] for x in reg]
        for w in wins + wins_all:
            j = bisect.bisect_left(reg_t, w["start"])
            near = [reg[k] for k in (j - 1, j) if 0 <= k < len(reg)]
            none_then = min(near, key=lambda x: abs(x[0] - w["start"]))[1] if near else (aid in no5)
            w["no_limit"] = none_then or (aid in no5 and w["end"] > now)
            w["budget"] = None if w["no_limit"] else (budget if budget else budget_lim)
            w["estimate"] = five_estimate and not own5
            w["budget_own"] = bool(own5)
            # a window whose reset only the desktop samples suggest is "about"
            w["about"] = not w["exact"] or not any(abs(f - w["end"]) <= SAME_RESET for f in firm)
            seen = sorted(((_parse(x["captured_at"]), x["percent_used"]) for x in rd
                           if w["exact"] and abs(_parse(x["resets_at"]) - w["end"]) <= SAME_RESET),
                          key=lambda z: z[1])
            w["reported"], w["reported_at"] = (seen[-1][1], seen[-1][0]) if seen else (None, None)
            wb = w["budget"]
            tracked = 100.0 * w["total"] / wb if wb else None
            # its own pace when faster - not capped like the week's: every
            # account's 5-hour % rises 1.4-3.6x faster than the pooled budget
            # says (2026-10-30), so a cap would understate it
            per_unit = max(100.0 / wb, rate5 or 0.0) if wb else None
            since_read = (per_unit * sum(u for ts, u, _d in w["events"] if ts > w["reported_at"])
                          if (wb and w["reported_at"]) else 0.0)
            # the window's own limit is never below what Claude's readings in it
            # prove (2026-11-13: indigo's laptops showed 25% where Claude said 21%,
            # and 114% in a window Claude closed at 100%) - laptops never above
            # their account; use after the limit was reached is "beyond" it
            bud = wb
            if bud:
                for tr, pr in seen:
                    used_t = sum(u for ts, u, _d in w["events"] if ts <= tr)
                    if pr is not None and pr >= engine.CAPPED:
                        bud = max(bud, used_t)
                    elif pr:
                        bud = max(bud, 100.0 * used_t / (pr + 0.5))
            w["budget_w"] = bud
            inside, beyond, cum = {}, {}, 0.0
            for ts, u, did in sorted(w["events"]):
                part = max(min(u, (bud or 0.0) - cum), 0.0) if bud else 0.0
                inside[did] = inside.get(did, 0.0) + part
                beyond[did] = beyond.get(did, 0.0) + (u - part)
                cum += u
            w["dev_pct"] = {did: 100.0 * v / bud for did, v in inside.items()} if bud else {}
            w["dev_beyond"] = {did: 100.0 * v / bud for did, v in beyond.items() if v > 1e-9} if bud else {}
            tracked = min(100.0 * w["total"] / bud, 100.0) if bud else None
            w["tracked"] = tracked
            w["account_now"] = (max(w["reported"] + since_read, tracked or 0.0) if w["reported"] is not None
                                else (max(tracked, per_unit * w["total"]) if tracked is not None else None))
            w["account_exact"] = w["reported"] is not None and since_read < 0.5
            # as for the week: an estimate past 100% without a reading at 100% is
            # "near the limit", not over it (claude-lime, 2026-10-30: its own pace
            # from an earlier window, other people's use included, gave 140%) -
            # never below what its laptops alone used
            w["near_limit"] = False
            if any(p is not None and p >= engine.CAPPED for _, p in seen):
                # Claude says the limit is reached: exactly 100%
                w["account_now"], w["account_exact"] = 100.0, True
            elif (w["account_now"] is not None and w["account_now"] > engine.NEAR_CAP
                    and (tracked or 0.0) <= engine.NEAR_CAP):
                w["account_now"], w["near_limit"], w["account_exact"] = engine.NEAR_CAP, True, False
            elif w["account_now"] is not None:
                w["account_now"] = min(w["account_now"], 100.0)
        five[aid] = wins
        five_all[aid] = wins_all
    # every account's 5-hour windows of 35 days, for History (history.py)
    build.five_all = {aid: [_five_json(w, hidden_devs, now) for w in ws] for aid, ws in five_all.items()}
    # when and how much no monitored laptop explains (untracked.py, 2026-11-10)
    nt = untracked.compute(conn, acc_out, events, now)
    # the weekly Fable limit while an account uses Fable (fable.py, 2026-11-13)
    # and about a month of Fable weeks (2026-11-25): accounts that used it in earlier weeks too
    fw = fable.weeks(conn, acc_out, fable.rows(conn, now - fable.WEEKS * fable.WEEK - timedelta(days=1)),
                     hidden_devs, REMOVED, now)
    for a in acc_out:
        a["untracked"] = nt.get(a["account_id"])
        ws = fw.get(a["account_id"])
        a["fable"] = ws[-1] if ws and ws[-1]["used"] else None
        a["fable_weeks"] = ws
    for a in acc_out:
        cur = next((w for w in five.get(a["account_id"], []) if w["start"] <= now < w["end"]), None)
        a["five_own"] = five_own.get(a["account_id"])
        a["five_no_limit"] = a["account_id"] in no5
        a["five_now"] = None if cur is None else {
            "start": _iso(cur["start"]), "end": _iso(cur["end"]), "exact": not cur["about"], "estimate": cur["estimate"],
            "reported": cur["reported"], "reported_at": _iso(cur["reported_at"]), "account_now": cur["account_now"],
            "account_exact": cur["account_exact"], "budget": cur["budget"], "budget_own": cur.get("budget_own"),
            "near_limit": cur.get("near_limit", False), "no_limit": a["account_id"] in no5,
            "own_from": own_from.get(a["account_id"], [])[-5:],
            "devices": {did: (cur["dev_pct"].get(did, 0.0) if cur["budget_w"] else None)
                        for did, u in cur["devices"].items() if did not in hidden_devs},
            "beyond": {did: v for did, v in cur["dev_beyond"].items() if did not in hidden_devs}}
        # its 5-hour windows of the last 7 days, newest first (account page, lists)
        a["five_recent"] = [_five_json(w, hidden_devs, now) for w in reversed(five.get(a["account_id"], []))][:40]

    def five_for(did, account_now):
        out = []
        for aid, wins in five.items():
            if aid in hidden_accts:
                continue
            for w in wins:
                usd = w["devices"].get(did, 0.0)
                current = w["end"] > now
                if usd <= 0 and not (current and aid == account_now):
                    continue
                bud = w["budget_w"]
                out.append({"account_id": aid, "start": _iso(w["start"]), "end": _iso(w["end"]), "current": current,
                            "exact": not w["about"], "estimate": w["estimate"], "usd": usd,
                            "percent": w["dev_pct"].get(did, 0.0) if bud else None,
                            "beyond": w["dev_beyond"].get(did, 0.0) if bud else None,
                            "limit": _five_limit(w),
                            "account_reported": w["reported"], "account_now": w["account_now"], "no_limit": w.get("no_limit", aid in no5),
                            "account_exact": w["account_exact"], "account_tracked": w["tracked"]})
        out.sort(key=lambda x: x["start"], reverse=True)
        return out[:40]

    # each laptop's use per hour, last 7 days: [hour, account, API-equivalent $, messages]
    # (the browser groups the hours into its own days for the My usage chart)
    hourly = {}
    for (did_, aid_, ts, *_rest, usd) in model_rows:
        if ts < week_ago or aid_ in hidden_accts:
            continue
        k = (ts.replace(minute=0, second=0, microsecond=0), aid_)
        h = hourly.setdefault(did_, {}).setdefault(k, [0.0, 0])
        h[0] += usd
        h[1] += 1

    dev_out, unlinked, removed_devices = [], [], []
    names = shown_names(devices)
    for did, d in devices.items():
        if did in hidden_devs:
            removed_devices.append({"device_id": did, "label": device_name(d), "removed_at": d["hidden_at"],
                                    "last_seen": d["last_seen"]})
            continue
        rep = report["devices"].get(did, {"accounts": {}, "switches": []})
        last_seen = _parse(d["last_seen"])
        used = {}
        for aid, kinds in rep["accounts"].items():
            if aid in hidden_accts:
                continue
            wk = kinds.get("weekly")
            if wk:
                used[aid] = {"weekly": dict(wk), "five_hour": dict(kinds["5h"]) if kinds.get("5h") else None}
        ver = d.get("agent_version")
        dev_out.append({
            "device_id": did,
            "label": names[did],
            "name": device_name(d),                       # without the computer's name
            "computer": computer(did),
            "twin": names[did] != device_name(d),          # another laptop has the same name
            "reported_label": d["label"],
            "platform": d["platform"],
            "last_seen": d["last_seen"],
            "status": _status(last_seen, now),
            "account_now": d["account_id"],
            "agent": {"version": ver, "os": d.get("agent_os"), "python": d.get("agent_python"),
                      "error": d.get("agent_error"), "health": _json(d.get("agent_health")),
                      "deleted_use": _deleted_use(conn, d.get("deleted_use")),
                      "restored": ({"at": d.get("restored_at"), "from": d.get("restored_from"), "after": d.get("restored_after")}
                                   if d.get("restored_at") else None),
                      "update_available": bool(release and ver and _newer(release["version"], ver)),
                      "needs_reinstall": not ver},
            "limit_capture": ("captured" if d.get("capture_limits") else
                              ("no_limits" if d.get("capture_at") else "not_captured")),
            "accounts": used,
            "switches": [{"account_id": a, "from": _iso(f), "to": _iso(t)} for a, f, t in rep["switches"]
                         if t >= week_ago and a not in hidden_accts],
            "models": [dict(m, account_id=aid) for aid in used
                       for m in _models([r for r in model_rows if r[0] == did and r[1] == aid],
                                        report["accounts"][aid]["weekly"]["window_start"], now,
                                        report["accounts"][aid]["weekly"].get("budget"))],
            "five_hour": five_for(did, d["account_id"]),
            "hourly": [[_iso(t), a, round(v[0], 4), v[1]] for (t, a), v in sorted((hourly.get(did) or {}).items())],
            "link_off": bool(d.get("link_off")),
            "notes_hidden": bool(d.get("notes_hidden")),
            "last_sample": d.get("last_sample"), "last_message": d.get("last_message"),
            "catching_up": d.get("catching_up"),
            "apps": sorted(d.get("apps") or [], key=lambda x: -x["messages"]),
            "desktop": _json(d.get("desktop_diag")),
            "link": ({"token": links[did]["token"], "created_at": links[did]["created_at"],
                      "last_used": links[did]["last_used"]} if did in links else None),
        })
        if not d["account_id"] and not used:
            unlinked.append(did)
    dev_out.sort(key=lambda x: (x["status"] != "reporting", x["label"].lower()))
    acc_out.sort(key=lambda a: a["name"].lower())

    fits = {k: {"budget": f.budget, "confidence": f.confidence, "gaps_used": f.gaps_used, "source": f.source,
                "mult": engine.MULT["5h" if k == "5h" else "weekly"],
                "learned": f.learned if f.source == "set" else f.budget, "floor": f.floor,
                "raised_by": account_name(info, f.raised_by) if f.raised_by else None}
            for k, f in report["fits"].items()}
    if five_estimate:
        fits["5h"].update(budget=b5, confidence="estimate", source="estimate")
    # the measurements behind the budget: rises between two readings of an
    # account, with the usage the monitor saw in between (newest first)
    measurements = []
    for g in report.get("gaps") or []:
        if not g.step or g.d_percent <= 0 or g.account_id in hidden_accts or g.end < now - engine.MEASUREMENT_AGE:
            continue
        t = report["tiers"].get(g.account_id)
        mult = engine.mult(g.kind, t.tier) if t and t.tier else None
        measurements.append({"account_id": g.account_id, "account": account_name(info, g.account_id), "kind": g.kind,
                             "from": _iso(g.start), "to": _iso(g.end), "rise": g.d_percent, "usd": g.units,
                             "precise": g.precise,
                             "pro_budget": (g.budget_floor / mult) if mult else None})
    measurements.sort(key=lambda m: m["to"], reverse=True)
    doubtful = [{"account_id": x["account_id"], "account": account_name(info, x["account_id"]), "kind": x["kind"],
                 "at": _iso(x["at"]), "percent": x["percent"], "reason": x["reason"],
                 "id": next((r["id"] for r in raw_readings if r["account_id"] == x["account_id"] and r["kind"] == x["kind"]
                             and _parse(r["captured_at"]) == x["at"]), None),
                 "source": next((r["source"] for r in raw_readings if r["account_id"] == x["account_id"] and r["kind"] == x["kind"]
                                 and _parse(r["captured_at"]) == x["at"]), None)}
                for x in report.get("doubtful") or [] if x["account_id"] not in hidden_accts
                and x["at"] >= now - timedelta(days=8)]
    out = {"generated_at": _iso(now), "fits": fits, "measurements": measurements[:40], "doubtful": doubtful,
            "release": release, "tiers": engine.TIER_LABEL,
            "accounts": acc_out, "devices": dev_out, "unlinked": unlinked,
            "removed_accounts": removed_accounts, "removed_devices": removed_devices,
            "writes_enabled": os.environ.get("CUM_DASHBOARD_WRITES") == "1",
            "user_pages": os.environ.get("CUM_USER_PAGES", "off") == "on",
            "app_build": app_build()}
    out["health"] = doctor.health(out, conn, now)
    return out


def _newer(a, b):
    def t(v):
        try:
            return tuple(int(x) for x in str(v).split("."))
        except ValueError:
            return (0,)
    return t(a) > t(b)


def state(conn, now=None):
    """Cached app payload (recomputed at most every CACHE_SECONDS). One build
    at a time: a request that finds a build going waits for it and uses it."""
    if now is not None:
        with _build_lock:
            value = build(conn, now)
            with _lock:
                _cache["value"], _cache["at"] = value, time.time()
        return value
    with _lock:
        _cache["asked"] = time.time()
        if _cache["value"] is not None and time.time() - _cache["at"] < CACHE_SECONDS:
            return _cache["value"]
    with _build_lock:
        with _lock:
            if _cache["value"] is not None and time.time() - _cache["at"] < CACHE_SECONDS:
                return _cache["value"]          # built while this one waited
            gen = _cache["gen"]
        value = build(conn, datetime.now(timezone.utc))
        with _lock:
            _cache["value"] = value
            # a report that arrived during the build makes it stale at once
            _cache["at"] = time.time() if _cache["gen"] == gen else 0.0
    return value


# --------------------------------------------------------------------------
# private links
# --------------------------------------------------------------------------

def link_device(conn, token):
    """The laptop a private link belongs to, or None (unknown, revoked, or
    the laptop was removed)."""
    if not token or len(token) < 20:
        return None
    r = conn.execute(
        "SELECT l.device_id FROM share_links l JOIN devices d ON d.device_id = l.device_id "
        "WHERE l.token=? AND l.revoked_at IS NULL AND d.hidden_at IS NULL", (token,)).fetchone()
    return r["device_id"] if r else None


_ME_WEEK = ("status", "confidence", "tier", "tier_source", "window_known", "window_start", "resets_at", "reported", "reported_at",
            "reported_source",
            "account_now_at_least", "over_limit", "limit_hit_at", "early_reset", "early_from", "near_limit", "budget_own", "range_low")


def me(conn, token):
    """What one person sees: their laptop and, per account it used this week,
    their own % plus the account's own figure. No other laptop is named."""
    did = link_device(conn, token)
    if not did:
        return None
    with conn:
        conn.execute("UPDATE share_links SET last_used=? WHERE token=?", (db.now_iso(), token))
    full = state(conn)
    d = next((x for x in full["devices"] if x["device_id"] == did), None)
    if d is None:
        return None
    accts = {a["account_id"]: a for a in full["accounts"]}
    ids = list(d["accounts"])
    if d["account_now"] in accts and d["account_now"] not in ids:
        ids.insert(0, d["account_now"])
    ids.sort(key=lambda x: x != d["account_now"])          # the account signed in now first
    out = []
    for aid in ids:
        a = accts.get(aid)
        if not a:
            continue
        mine = d["accounts"].get(aid) or {}
        w, h = a["weekly"], a["five_hour"]
        mw, mh = mine.get("weekly") or {}, mine.get("five_hour") or {}
        out.append({
            "account_id": aid, "name": a["name"], "signed_in_now": aid == d["account_now"],
            "tier": a["tier"], "tier_source": a["tier_source"], "tier_at_least": a["tier_at_least"],
            "weekly": dict({k: w.get(k) for k in _ME_WEEK},
                           percent=mw.get("percent") if mw else (None if w.get("status") == "not_measured" else 0.0),
                           share_of_account=mw.get("share_of_account"), beyond_percent=mw.get("beyond_percent"),
                           percent_low=mw.get("percent_low")),
            "five_hour": {"percent": mh.get("percent") if mh else None, "reported": h.get("reported"),
                          "resets_at": h.get("resets_at"), "status": h.get("status"),
                          "over_limit": h.get("over_limit")},
            "series": {"t": a["series"]["t"], "mine": a["series"]["devices"].get(did),
                       "readings": a["series"]["readings"]},
            "models": [m for m in d.get("models", []) if m["account_id"] == aid],
        })
    rel = full["release"]
    names = {a["account_id"]: a["name"] for a in full["accounts"]}
    five = [dict(w, account=names.get(w["account_id"], w["account_id"])) for w in d.get("five_hour", [])]
    return {"generated_at": full["generated_at"], "label": d["label"], "platform": d["platform"], "five_hour": five,
            "status": d["status"], "last_seen": d["last_seen"], "agent": d["agent"],
            "release": rel["version"] if rel else None, "tiers": full["tiers"],
            "accounts": out, "writes_enabled": full["writes_enabled"]}
