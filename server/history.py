"""Usage history (2026-11-05): each account's last four weeks - cut at its own
weekly reset - with every laptop's part of each week, and the last 30 days day
by day.

The current week comes from the live numbers (store.state), so the History
page and the other pages always agree. Past weeks are worked out here from
the messages and from Claude's own readings of those weeks:

- a laptop's part of a week = what it used / that week's limit (the plan's
  budget, for the plan the account had then - `plan_changes`);
- the account's figure = Claude's own last reading of that week when there is
  one, never below what the laptops used (no laptop above its account), at
  most 100% (a limit reached is 100%, never more);
- "not tracked" = Claude's reading minus the laptops (chat, laptops without
  the monitor);
- weeks whose start is not seen exactly are marked `approx`, and a laptop's
  part filed before its agent was installed (the account it was signed in to
  at install, a guess) is marked `estimated`. No false precision.
"""
import threading
import time
from datetime import datetime, timedelta, timezone

import db
import engine
import store
import weights

WEEKS = 4                          # this week and the three before it
DAYS = 30
WEEK = timedelta(days=7)
MATCH = timedelta(minutes=90)      # a reading's reset this close to a week's end is that week's
CACHE_MAX = 8
CACHE_SECONDS = 60
_cache = {}
_lock = threading.Lock()


def _p(ts):
    if isinstance(ts, datetime):
        return ts
    return db.parse(ts) if ts else None


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def history(conn, tz_minutes=0, now=None):
    """The whole history (every account), cached a minute per time zone."""
    try:
        tz = max(-14 * 60, min(14 * 60, int(tz_minutes)))
        tz = int(round(tz / 15.0)) * 15                 # (v4.67) every real zone is on a quarter hour
    except (TypeError, ValueError):
        tz = 0
    if now is None:
        with _lock:
            hit = _cache.get(tz)
            if hit and time.time() - hit[0] < CACHE_SECONDS:
                return hit[1]
    st = store.state(conn) if now is None else store.state(conn, now)
    value = compute(conn, st, now or datetime.now(timezone.utc), tz)
    if now is None:
        with _lock:
            _cache[tz] = (time.time(), value)
            while len(_cache) > CACHE_MAX:                  # (v4.67) not one full build per zone kept for ever
                del _cache[min(_cache, key=lambda k: _cache[k][0])]
    return value


def invalidate():
    with _lock:
        _cache.clear()


PLAN_TEXT = {"pro": "default_claude_ai", "max5": "default_claude_max_5x", "max20": "default_claude_max_20x"}


def plan_at(changes, aid, when, now_tier):
    """The plan an account had at `when`: the one before its first change
    after then, else the plan it has now."""
    for at, old, _new in changes.get(aid, []):          # oldest first
        if at > when:
            return engine.tier_from_text(old) or now_tier
    return now_tier


def compute(conn, st, now, tz=0):
    local = timezone(timedelta(minutes=tz))
    accts = {a["account_id"]: a for a in st.get("accounts") or []}
    devs = {r["device_id"]: dict(r) for r in conn.execute(
        "SELECT device_id, label, display_name, first_seen, hidden_at FROM devices")}
    hidden = {d for d, x in devs.items() if x.get("hidden_at")}
    installed = {d: _p(x["first_seen"]) for d, x in devs.items() if x.get("first_seen")}
    changes = {}
    for r in conn.execute("SELECT account_id, at, old_plan, new_plan FROM plan_changes ORDER BY at"):
        changes.setdefault(r["account_id"], []).append((_p(r["at"]), r["old_plan"], r["new_plan"]))
    # a change only Claude's own readings show (planchange.py, 2026-11-10)
    for aid, a in accts.items():
        pc = a.get("plan_change")
        if pc and _p(pc.get("at")) and pc.get("from") in PLAN_TEXT:
            changes.setdefault(aid, []).append((_p(pc["at"]), PLAN_TEXT[pc["from"]], None))
            changes[aid].sort(key=lambda x: x[0])

    # each account's weeks, oldest first; the last one is the current week
    wins = {}
    day0 = datetime.now(local).replace(hour=0, minute=0, second=0, microsecond=0) if now is None else \
        now.astimezone(local).replace(hour=0, minute=0, second=0, microsecond=0)
    first_day = day0 - timedelta(days=DAYS - 1)
    earliest = first_day.astimezone(timezone.utc)
    for aid, a in accts.items():
        s = _p((a.get("weekly") or {}).get("window_start"))
        if not s:
            continue
        wins[aid] = [(s - k * WEEK, s - (k - 1) * WEEK) for k in range(WEEKS - 1, 0, -1)] + [(s, now)]
        earliest = min(earliest, wins[aid][0][0])

    W = weights.current(conn)["weights"]
    week_use, cur_msgs, day_use, month = {}, {}, {}, {}
    week_ts = {}                            # each past week's use with its time, for "not tracked" at a reading
    for r in conn.execute(
            "SELECT device_id, account_id, ts, usd, input_tokens, output_tokens, cache_write, acct_src, model FROM usage_events "
            "WHERE account_id IS NOT NULL AND ts >= ? AND COALESCE(model,'') != '<synthetic>'", (db.iso(earliest),)):
        aid = r["account_id"]
        if aid not in accts:
            continue
        t = _p(r["ts"])
        if t is None or t > now:
            continue
        did = store.REMOVED if r["device_id"] in hidden else r["device_id"]
        usd = (r["usd"] or 0.0) * weights.weight(r["model"], W)      # weighted use: what counts toward the limit
        guess = r["acct_src"] == "guess" or (r["acct_src"] is None and (
            r["device_id"] not in installed or t < installed[r["device_id"]] - store.INSTALL_MARGIN))
        ws = wins.get(aid) or []
        for k, (a0, a1) in enumerate(ws):
            if a0 <= t < a1 or (k == len(ws) - 1 and a0 <= t <= a1):
                if k == len(ws) - 1:
                    cur_msgs.setdefault(aid, {}).setdefault(did, 0)
                    cur_msgs[aid][did] += 1
                else:
                    x = week_use.setdefault(aid, {}).setdefault(k, {}).setdefault(did, [0.0, 0, 0.0])
                    week_ts.setdefault(aid, {}).setdefault(k, []).append((t, usd))
                    x[0] += usd
                    x[1] += 1
                    x[2] += usd if guess else 0.0
                break
        if t >= earliest and t >= first_day:
            day = t.astimezone(local).strftime("%Y-%m-%d")
            x = day_use.setdefault(aid, {}).setdefault(day, {}).setdefault(did, [0.0, 0])
            x[0] += usd
            x[1] += 1
            m = month.setdefault(aid, {}).setdefault(did, [0.0, 0, 0, 0.0])
            m[0] += usd
            m[1] += 1
            m[2] += (r["input_tokens"] or 0) + (r["output_tokens"] or 0) + (r["cache_write"] or 0)
            m[3] += usd if guess else 0.0

    five_all = getattr(store.build, "five_all", None) or {}
    earliest_day = first_day.astimezone(timezone.utc)
    readings = {}
    for x in getattr(store.build, "week_readings", None) or []:
        readings.setdefault(x["account_id"], []).append(x)

    names = {}
    out = []
    for aid, a in accts.items():
        w = a.get("weekly") or {}
        tier_now = a.get("tier")
        b_now = w.get("budget")
        known = bool(w.get("window_known")) and not w.get("resets_range")
        weeks = []
        for k, (a0, a1) in enumerate(wins.get(aid) or []):
            if k == len(wins[aid]) - 1:
                weeks.append(_current_week(a, w, a0, a1, cur_msgs.get(aid) or {}))
                continue
            tier = plan_at(changes, aid, a1, tier_now)
            b = b_now * engine.mult("weekly", tier) / engine.mult("weekly", tier_now) \
                if b_now and tier and tier_now and tier in engine.TIERS and tier_now in engine.TIERS else b_now
            use = (week_use.get(aid) or {}).get(k) or {}
            rs = [x for x in readings.get(aid) or []
                  if ((x["resets_at"] and abs(x["resets_at"] - a1) <= MATCH) if (known and x["resets_at"])
                      else a0 <= x["at"] < a1)]
            top = max(rs, key=lambda x: (x["percent"], x["at"])) if rs else None
            tracked = 100.0 * sum(v[0] for v in use.values()) / b if b else None
            reading = top["percent"] if top else None
            # what the laptops had used when Claude read it (2026-11-25: the whole week's use was
            # compared with a reading from mid-week, which hid what came from elsewhere)
            then = 100.0 * sum(u for t_, u in (week_ts.get(aid) or {}).get(k) or [] if t_ <= top["at"]) / b \
                if (b and top) else None
            if reading is not None and tracked is not None:
                acct, source = min(max(reading, tracked), 100.0), ("claude" if reading >= tracked - 0.5 else "laptops")
            elif reading is not None:
                acct, source = min(reading, 100.0), "claude"
            elif tracked is not None and use:
                acct, source = min(tracked, 100.0), "laptops"
            else:
                acct, source = None, None
            devices = []
            for did, (usd, n, guess_usd) in sorted(use.items(), key=lambda kv: -kv[1][0]):
                devices.append({"device_id": did, "percent": round(min(100.0 * usd / b, 100.0), 3) if b else None,
                                "messages": n, "estimated": guess_usd > 0.5 * usd if usd else False})
            weeks.append({
                "start": _iso(a0), "end": _iso(a1), "current": False, "approx": not known,
                "plan": tier, "account": round(acct, 3) if acct is not None else None, "source": source,
                "reading": reading, "reading_at": _iso(top["at"]) if top else None,
                "tracked": round(min(tracked, 100.0), 3) if tracked is not None else None,
                "not_tracked": round(max(reading - min(then or 0.0, 100.0), 0.0), 3) if reading is not None and b else None,
                "limit_reached": reading is not None and reading >= 99.5,
                "messages": sum(v[1] for v in use.values()),
                "devices": devices,
            })
        # the weekly Fable limit: its own weeks (cut at the Fable reset), from the
        # state (fable.weeks, 2026-11-25); the app adds them per person (app._history)
        # the account's 5-hour windows (store, 35 days): how many each week and
        # day, how many reached the limit, the busiest; each laptop's (2026-11-13)
        f5 = [dict(x, _s=_p(x["start"])) for x in five_all.get(aid) or []]
        for k, wk in enumerate(weeks):
            a0, a1 = wins[aid][k]
            wk["five"] = five_summary([x for x in f5 if a0 <= x["_s"] < a1 or (wk["current"] and x["_s"] >= a0)])
        days = []
        for i in range(DAYS):
            d = (first_day + timedelta(days=i)).strftime("%Y-%m-%d")
            got = (day_use.get(aid) or {}).get(d) or {}
            days.append({"day": d, "devices": {did: [round(100.0 * v[0] / b_now, 4) if b_now else None, v[1]]
                                               for did, v in got.items()},
                         "five": five_summary([x for x in f5 if x["_s"].astimezone(local).strftime("%Y-%m-%d") == d], devices=False)})
        mon = {did: {"percent": round(100.0 * v[0] / b_now, 2) if b_now else None, "messages": v[1], "tokens": v[2],
                     "estimated": v[3] > 0.5 * v[0] if v[0] else False}
               for did, v in (month.get(aid) or {}).items()}
        for wk in weeks:
            for d in wk["devices"]:
                names[d["device_id"]] = None
        for did in mon:
            names[did] = None
        out.append({"account_id": aid, "name": a.get("name"), "org_id": a.get("org_id"), "tier": tier_now,
                    "tier_source": a.get("tier_source"), "budget_known": bool(b_now),
                    "resets_at": w.get("resets_at"), "resets_range": w.get("resets_range"), "window_known": known,
                    "weeks": weeks, "days": days, "month": mon,
                    "five_month": five_summary([x for x in f5 if x["_s"] >= earliest_day]),
                    "month_messages": sum(v["messages"] for v in mon.values())})
    shown = store.shown_names(devs)          # same names as the other pages (two laptops alike: + computer)
    for did in names:
        names[did] = "Removed laptops" if did == store.REMOVED else (shown.get(did) or did[:8])
    out.sort(key=lambda x: -(x["month_messages"]))
    return {"generated_at": _iso(datetime.now(timezone.utc)), "weeks": WEEKS, "days": DAYS, "tz": tz,
            "first_day": first_day.strftime("%Y-%m-%d"), "accounts": out, "devices": names}


def five_summary(ws, devices=True):
    """5-hour windows -> {windows, limit (how many reached it), busiest (the
    account's highest %), no_limit (all of them had none: Ultra), devices:
    {laptop: [windows it used, its highest %]}} (2026-11-13)."""
    lim = [x for x in ws if not x.get("no_limit")]
    out = {"windows": len(lim), "limit": sum(1 for x in lim if x.get("limit")),
           "busiest": round(max((x.get("account") or 0.0) for x in lim), 2) if lim else None,
           "no_limit": bool(ws) and not lim}
    if devices:
        dv = {}
        for x in lim:
            for did, p in (x.get("devices") or {}).items():
                if p > 0.0005 or (x.get("beyond") or {}).get(did):
                    v = dv.setdefault(did, [0, 0.0])
                    v[0] += 1
                    v[1] = round(max(v[1], p), 2)
        out["devices"] = dv
    return out


def _current_week(a, w, start, now, msgs):
    """This week, exactly as the other pages show it."""
    devices = []
    for d in w.get("devices") or []:
        p = d.get("percent")
        lo = d.get("percent_low")
        devices.append({"device_id": d["device_id"], "percent": round(min(p, 100.0), 3) if p is not None else None,
                        "messages": msgs.get(d["device_id"], 0), "estimated": False,
                        "percent_low": round(min(lo, 100.0), 3) if lo is not None else None})
    devices.sort(key=lambda d: -(d["percent"] or 0))
    acct = w.get("account_now_at_least")
    reading = w.get("reported")
    tracked = w.get("tracked_percent")
    return {"start": _iso(start), "end": w.get("resets_at") if isinstance(w.get("resets_at"), str) else _iso(_p(w.get("resets_at"))),
            "current": True, "approx": not w.get("window_known") or bool(w.get("resets_range")),
            "plan": a.get("tier"), "account": round(min(acct, 100.0), 3) if acct is not None else None,
            "source": "estimate", "reading": reading, "reading_at": w.get("reported_at"),
            "tracked": round(min(tracked, 100.0), 3) if tracked is not None else None,
            "not_tracked": w.get("not_tracked_percent"), "limit_reached": bool(w.get("over_limit")),
            "range_low": round(w["range_low"], 3) if w.get("range_low") is not None else None,
            "messages": sum(msgs.values()), "devices": devices}


def scope(h, accounts, laptops=None):
    """The history cut down to what a person may see: the accounts of their
    organization (`accounts`: ids), and for a user allowed only My usage,
    only their own laptops (`laptops`) - the rest of each account is then
    "everyone else"."""
    keep = set(accounts)
    out = dict(h, accounts=[], limited=laptops is not None)
    own = set(laptops or [])
    for a in h["accounts"]:
        if a["account_id"] not in keep:
            continue
        if laptops is not None:
            a = dict(a, weeks=[dict(w, devices=[d for d in w["devices"] if d["device_id"] in own],
                                    five=dict(w.get("five") or {}, devices={k: v for k, v in ((w.get("five") or {}).get("devices") or {}).items()
                                                                            if k in own})) for w in a["weeks"]],
                     days=[dict(d, devices={k: v for k, v in d["devices"].items() if k in own}) for d in a["days"]],
                     month={k: v for k, v in a["month"].items() if k in own},
                     # the 30 days' 5-hour windows per laptop too (2026-11-25: other laptops' ids were left in)
                     five_month=dict(a.get("five_month") or {}, devices={k: v for k, v in ((a.get("five_month") or {}).get("devices") or {}).items()
                                                                         if k in own}))
            if not a["month"] and not any(w["devices"] for w in a["weeks"]):
                continue
        out["accounts"].append(a)
    seen = {d["device_id"] for a in out["accounts"] for w in a["weeks"] for d in w["devices"]} | \
        {k for a in out["accounts"] for k in a["month"]}
    out["devices"] = {k: v for k, v in h["devices"].items() if k in seen}
    return out
