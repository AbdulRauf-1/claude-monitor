"""The weekly Fable limit (2026-11-13): a weekly limit for Fable models only,
separate from the weekly all-models one, that some accounts have while it
runs (Claude shows it as "Weekly · Fable" in Settings -> Usage).

Claude doesn't record its % on the laptops: the desktop app keeps it only in
memory (its plan-usage-history.json holds five_hour, seven_day and a few fixed
limits, not model-scoped ones like Fable). So the account's Fable % comes from
a reading: one typed from claude.ai Settings -> Usage, or Claude Code's "limit
reached" notice for Fable (a reading at 100% with its exact reset). Every
laptop's Fable use is exact (its Fable messages); the size of the Fable limit
is what the readings prove - each laptop's Fable use up to a reading / the %
read - so a laptop is never above its account. After a reading the account's
figure grows with every Fable message.

An account has a Fable figure only in a week it used Fable or has a Fable
reading; when nobody uses Fable the section disappears by itself.

**Mythos counts toward the Fable limit** (2026-11-24, the admin; the data agrees:
both times cobalt hit "your Fable limit", on 16 and 24 Nov, the messages right
before Claude's notice were Mythos 5.2). So "Fable use" here is Fable + Mythos
messages, each laptop's split into the two is kept for the pages.

**The Fable week is remembered** (2026-11-24): every notice gives its exact
reset (cobalt: Monday 13:00 UTC), and the newest one ever seen is rolled week by
week, so the window stays exact in weeks without a notice.

**About a month of Fable weeks** (2026-11-25, the admin: "some account has used
the weekly limit in previous week, they should be mentioned"): `weeks()` works
out this week and the four before it the same way - each week its own readings,
limit, who Claude told and each laptop's part - for every account that used
Fable or Mythos in them. A week's limit size is only what that week's readings
prove: cobalt hit it after ~$310 of use one week and ~$1,190 the next, so a size
is never carried to another week or account (a week without a reading shows each
laptop's share of the use, no %).
"""
from datetime import timedelta

import db
import weights

WEEK = timedelta(days=7)
SAME_RESET = timedelta(minutes=30)
LABEL = "Weekly · Fable"


FAMILIES = ("fable", "mythos")     # the models Claude's Fable limit counts


def family(model):
    """"fable" / "mythos" for a model the Fable limit counts, else None."""
    f = (weights.version(model) or "").split("-")[0]
    return f if f in FAMILIES else None


def is_fable(model):
    """Does this message count toward the weekly Fable limit? (Fable or Mythos)"""
    return family(model) is not None


def _readings(conn, since):
    out = {}
    for aid, at, pct, resets, dev in conn.execute(
            "SELECT account_id, captured_at, percent_used, resets_at, device_id FROM limit_snapshots "
            "WHERE kind='weekly_model' AND label_key LIKE '%fable%' AND account_id IS NOT NULL AND captured_at >= ? "
            "AND percent_used IS NOT NULL ORDER BY captured_at", (db.iso(since),)):
        out.setdefault(aid, []).append({"at": db.parse(at), "percent": float(pct), "resets_at": db.parse(resets) if resets else None,
                                        "source": "typed" if dev == "dashboard-entry" else "notice",
                                        "device": None if dev == "dashboard-entry" else dev})
    return out


RESET_DROP = 5.0      # a Fable % this far below the week's high so far: a reset was redeemed (v4.68)


def _anchors(conn):
    """{account: the newest Fable reset any reading ever gave} - the Fable week
    repeats, so it places the window in weeks without a notice."""
    return {aid: db.parse(r) for aid, r in conn.execute(
        "SELECT account_id, MAX(resets_at) FROM limit_snapshots WHERE kind='weekly_model' AND label_key LIKE '%fable%' "
        "AND account_id IS NOT NULL AND resets_at IS NOT NULL GROUP BY account_id") if r}


def _window(rd, weekly, now, anchor=None):
    """(start, end or None, known): from the newest Fable reading's reset
    (rolled week by week to the one ahead), else the newest reset ever seen for
    this account's Fable limit, else the account's weekly window."""
    resets = [r["resets_at"] for r in rd if r["resets_at"]] or ([anchor] if anchor else [])
    if resets:
        end = max(resets)
        while end <= now:
            end += WEEK
        return end - WEEK, end, True
    ws, we = weekly.get("window_start"), weekly.get("resets_at")
    ws = db.parse(ws) if isinstance(ws, str) else ws
    we = db.parse(we) if isinstance(we, str) else we
    if ws and we and weekly.get("window_known") and not weekly.get("resets_range"):
        return ws, we, False
    return now - WEEK, None, False


WEEKS = 5                          # this week and the four before it: about a month


def rows(conn, since, W=None):
    """Fable and Mythos messages since `since`, shaped like store's model_rows
    (device, account, ts, model, ..., usd, weighted use)."""
    W = W if W is not None else weights.current(conn)["weights"]
    out = []
    for r in conn.execute(
            "SELECT device_id, account_id, ts, model, usd FROM usage_events WHERE account_id IS NOT NULL AND ts >= ? "
            "AND (lower(model) LIKE '%fable%' OR lower(model) LIKE '%mythos%')", (db.iso(since),)):
        t = db.parse(r["ts"])
        if t is not None and is_fable(r["model"]):
            usd = r["usd"] or 0.0
            out.append((r["device_id"], r["account_id"], t, r["model"], 0, 0, 0, 0, usd, usd * weights.weight(r["model"], W)))
    return out


def compute(conn, accounts, model_rows, hidden, removed, now):
    """{account_id: this week's Fable figures} for the accounts that used Fable
    or Mythos this week or have a Fable reading."""
    out = {}
    for aid, ws in weeks(conn, accounts, model_rows, hidden, removed, now).items():
        if ws and ws[-1]["current"] and ws[-1]["used"]:
            out[aid] = ws[-1]
    return out


def weeks(conn, accounts, model_rows, hidden, removed, now, n=WEEKS):
    """{account_id: its last `n` Fable weeks, oldest first, the last one this
    week} for every account that used Fable or Mythos (or has a Fable reading)
    in them. A week nobody used is {"used": False, ...} so the weeks line up."""
    rds = _readings(conn, now - n * WEEK - timedelta(days=1))
    anchors = _anchors(conn)
    rows_ = {}
    for r in model_rows:
        f = family(r[3])
        if f:
            rows_.setdefault(r[1], []).append((r[2], r[-1], r[0], f))
    out = {}
    for a in accounts:
        aid = a["account_id"]
        start, end, known = _window(rds.get(aid) or [], a.get("weekly") or {}, now, anchors.get(aid))
        span = [(start - k * WEEK, start - (k - 1) * WEEK) for k in range(n - 1, 0, -1)] + [(start, end)]
        mine = sorted(rows_.get(aid, []))
        got = []
        for k, (s0, s1) in enumerate(span):
            cur = k == len(span) - 1
            upto = now if cur else s1
            use, fams = [], {}
            for ts, u, d, f in mine:
                if s0 <= ts <= upto and (cur or ts < s1):
                    d = removed if d in hidden else d
                    use.append((ts, u, d))
                    fams[(d, f)] = fams.get((d, f), 0) + 1
            rd = [r for r in rds.get(aid) or [] if s0 <= r["at"] <= upto and (cur or r["at"] < s1)
                  and (r["resets_at"] is None or s1 is None or abs(r["resets_at"] - s1) <= SAME_RESET)]
            got.append(_week(use, fams, rd, s0, s1, known, cur, hidden, removed))
        if any(w["used"] for w in got):
            out[aid] = got
    return out


def _week(use, fams, rd, start, end, known, current, hidden, removed):
    """One Fable week's figures from its messages and readings."""
    if not use and not rd:
        return {"start": db.iso(start), "end": db.iso(end) if end else None, "window_known": known,
                "current": current, "used": False, "messages": 0, "devices": [], "limit": False,
                "account": None, "reported": None, "hit_by": [], "limit_at": None}
    # the Fable limit is at least what each reading proves
    budget = None
    for r in rd:
        used_t = sum(u for ts, u, _d in use if ts <= r["at"])
        if used_t <= 0:
            continue
        # (typed exactly as Claude shows it: no rounding allowance, so a laptop
        # is never above the account's reading)
        b = used_t if r["percent"] >= 99.5 else 100.0 * used_t / max(r["percent"], 0.5)
        budget = max(budget or 0.0, b)
    # (v4.68, 2026-12-07) a Fable reset someone redeemed: Claude's Fable % came down within the week (a reading
    # more than RESET_DROP below the highest before it). The week's figures start again from there - the limit's
    # size stays what the readings proved, "limit reached" only from readings after it, use from then on
    rd = sorted(rd, key=lambda r: r["at"])
    reset_at, reset_from, high = None, None, None
    for r in rd:
        if high is not None and r["percent"] < high - RESET_DROP:
            reset_at, reset_from = r["at"], high
            high = r["percent"]
        else:
            high = r["percent"] if high is None else max(high, r["percent"])
    if reset_at is not None:
        rd = [r for r in rd if r["at"] >= reset_at]
        use = [(ts, u, d) for ts, u, d in use if ts > reset_at]
    last = max(rd, key=lambda r: r["at"]) if rd else None
    limit = any(r["percent"] >= 99.5 for r in rd)
    acct = exact = None
    if last is not None:
        since = sum(u for ts, u, _d in use if ts > last["at"])
        acct = last["percent"] + (100.0 * since / budget if budget else 0.0)
        exact = since <= 0
        acct = 100.0 if limit else min(acct, 100.0)
    devs, total = {}, sum(u for _ts, u, _d in use)
    cum = 0.0
    for ts, u, d in use:
        x = devs.setdefault(d, {"device_id": d, "messages": 0, "units": 0.0, "inside": 0.0, "beyond": 0.0})
        x["messages"] += 1
        x["units"] += u
        part = max(min(u, budget - cum), 0.0) if budget else 0.0
        x["inside"] += part
        x["beyond"] += u - part
        cum += u
    dl = []
    for x in sorted(devs.values(), key=lambda x: -x["units"]):
        dl.append({"device_id": x["device_id"], "messages": x["messages"],
                   "fable_messages": fams.get((x["device_id"], "fable"), 0),
                   "mythos_messages": fams.get((x["device_id"], "mythos"), 0),
                   "share": round(x["units"] / total, 4) if total else 0.0,
                   "percent": round(100.0 * x["inside"] / budget, 3) if budget else None,
                   "beyond": round(100.0 * x["beyond"] / budget, 3) if budget and x["beyond"] > 1e-9 else 0.0})
    tracked = sum(d["percent"] or 0.0 for d in dl) if budget else None
    return {"start": db.iso(start), "end": db.iso(end) if end else None, "window_known": known,
            "current": current, "used": True,
            "reported": last["percent"] if last else None, "reported_at": db.iso(last["at"]) if last else None,
            "source": last["source"] if last else None, "account": round(acct, 3) if acct is not None else None,
            "account_exact": bool(exact), "limit": limit, "budget_known": bool(budget),
            "messages": sum(d["messages"] for d in dl), "devices": dl,
            "fable_messages": sum(d["fable_messages"] for d in dl),
            "mythos_messages": sum(d["mythos_messages"] for d in dl),
            # the laptops whose Claude said "you've hit your Fable limit" that week
            "hit_by": sorted({(removed if r["device"] in hidden else r["device"])
                              for r in rd if r["device"] and r["percent"] >= 99.5}),
            "limit_at": db.iso(min(r["at"] for r in rd if r["percent"] >= 99.5)) if limit else None,
            "not_tracked": round(max(acct - tracked, 0.0), 3) if acct is not None and tracked is not None else None,
            "reset_at": db.iso(reset_at) if reset_at else None, "reset_from": reset_from}
