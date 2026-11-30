"""When and how much of an account's use no monitored laptop explains
(2026-11-10, the admin: "not tracked in every Claude account - when did it
happen?").

Claude's own % (the desktop app's samples, every ~15 min while the app polls)
rises with ALL of an account's use; the monitored laptops' messages explain
part of each rise: their weighted use / the account's weekly budget. What is
left is "not tracked": Claude chat, Cowork, a computer without the agent, or
Claude counting the account's work heavier than the shared budget assumes.

For every step between two samples (same week: a drop is a reset; at most
MAX_STEP apart) this gives the rise, the part the laptops explain and when.
Steps where the laptops explain less than IDLE_SHARE of the rise happened
while no monitored laptop was working - someone else used the account. Steps
next to each other of the same kind are joined into periods. Hours carry the
rise (spread over the step's time) and the laptops' part (by each message's
time), so the pages can draw days in the viewer's time zone.

Nothing is stored: worked out on every build from plan_usage and the
messages, over the last DAYS days.

**Long gaps count too** (2026-11-25, the admin: "is the not tracked correct?"):
a step longer than MAX_STEP (the desktop app recorded nothing for hours) used to
be dropped, rise and laptops both - for indigo 50 of the week's 56 points, so the
page explained 1.7 points while the account said 40% not tracked. Such a step is
now a `gap`: how much is known, when inside it is not, so it is listed as
"sometime between" and never spread over hours. A step (short or long) across
one of the account's weekly resets is left out: its rise mixes two weeks.
"""
import bisect
from collections import defaultdict
from datetime import timedelta

import db
import engine
import planusage

DAYS = 35
MAX_STEP = timedelta(hours=12)     # a longer gap (the app closed overnight) says too little about when
IDLE_SHARE = 0.25                  # laptops explain less than this share: nobody monitored was working
MIN_POINTS = 1.0                   # a period shown has at least this many points not tracked
COVERED = 0.5                      # a step whose rise the laptops explain within this is covered
HOUR = 3600


def _samples(conn, since):
    rows = defaultdict(dict)
    for aid, tt, _dev, fh, sd in planusage.load(conn, since):
        if sd is None:
            continue
        old = rows[aid].get(tt)
        if old is None or sd > old[2]:
            rows[aid][tt] = (tt, fh, sd)
    return {aid: planusage.blips(sorted(x.values())) for aid, x in rows.items()}


def _tier_at(changes, t, now_tier):
    """The plan an account had at t: the one before its first change after t."""
    for at, old in changes:
        if at > t:
            return old or now_tier
    return now_tier


def _resets(weekly, start, end):
    """The account's weekly resets between start and end as (earliest, latest):
    the exact hour twice, or the range a reset seen only loosely lies in,
    rolled week by week from this week's."""
    if not weekly.get("window_known"):
        return []
    rng = weekly.get("resets_range")
    if rng:
        lo, hi = db.parse(rng[0]), db.parse(rng[1])
    else:
        ws = weekly.get("window_start")
        lo = hi = db.parse(ws) if isinstance(ws, str) else ws
    if not lo or not hi:
        return []
    out = []
    while hi > start:
        lo, hi = lo - timedelta(days=7), hi - timedelta(days=7)
    while lo <= end:
        if hi >= start:
            out.append((lo, hi))
        lo, hi = lo + timedelta(days=7), hi + timedelta(days=7)
    return out


def _across(resets, t0, t1, long_step):
    """Does the step t0..t1 take in a weekly reset? An exact one inside it; a
    range only for a long step that overlaps it (a short step across a real reset
    shows a drop anyway)."""
    for lo, hi in resets:
        if lo == hi and t0 < lo <= t1:
            return True
        if lo != hi and long_step and t0 < hi and lo < t1:
            return True
    return False


def compute(conn, accounts, events, now):
    """{account_id: {"hours": [[hour (epoch / 3600), rise, laptops]], "periods": [...],
    "samples": n}} for each account with desktop samples. accounts: the build's
    account dicts (tier, plan_change, weekly budget); events: engine.Event
    (weighted use)."""
    since = now - timedelta(days=DAYS)
    smp = _samples(conn, since)
    changes = defaultdict(list)
    for aid, at, old in conn.execute("SELECT account_id, at, old_plan FROM plan_changes ORDER BY at"):
        changes[aid].append((db.parse(at), engine.tier_from_text(old)))
    ev = defaultdict(list)
    for e in events:
        if e.ts >= since - MAX_STEP:
            ev[e.account_id].append((e.ts, e.units))
    out = {}
    for a in accounts:
        aid = a["account_id"]
        rs = smp.get(aid) or []
        budget = (a.get("weekly") or {}).get("budget")
        tier = a.get("tier")
        if not rs or not budget or tier not in engine.TIERS:      # (one sample + its week's start is enough)
            continue
        ch = list(changes.get(aid, []))
        pc = a.get("plan_change")
        if pc and pc.get("at") and pc.get("from") in engine.TIERS:
            ch.append((db.parse(pc["at"]), pc["from"]))
            ch.sort(key=lambda x: x[0])
        xs = sorted(ev.get(aid, []))
        ts = [x[0] for x in xs]
        cum = [0.0]
        for _, u in xs:
            cum.append(cum[-1] + u)

        def used(t0, t1):
            return cum[bisect.bisect_right(ts, t1)] - cum[bisect.bisect_right(ts, t0)]

        hours = defaultdict(lambda: [0.0, 0.0])
        steps, gaps = [], []
        resets = _resets(a.get("weekly") or {}, since - MAX_STEP, now)
        # every week starts at 0% (2026-11-25: cobalt's first sample came 18 h after the reset at
        # 13%, so the timeline had nothing to measure that rise from): a start at each reset -
        # its exact hour, or for a reset known only as a range its earliest hour, whose first
        # rise then counts as a gap (when isn't known; the laptops counted from the earliest
        # hour, so not tracked is never overstated)
        # (a range's start sits at its latest hour, so an old week's sample inside the range
        # is never taken for the new week's rise; its laptops count from the earliest hour)
        pts = [(t_, p_, None) for t_, _f, p_ in rs]
        for lo, hi in resets:
            if since <= lo and hi <= now and not any(abs((t_ - hi).total_seconds()) <= 300 and p_ <= 1.0 for t_, p_, _v in pts):
                pts.append((hi, 0.0, lo if lo != hi else None))
        pts.sort(key=lambda x: (x[0], x[1]))
        if len(pts) < 2:
            continue
        for (t0, p0, loose), (t1, p1, _l1) in zip(pts, pts[1:]):
            if p1 < p0 or t1 <= t0 or (_across(resets, t0, t1, t1 - t0 > MAX_STEP) if loose is None
                                       else any(t0 < lo2 <= t1 for lo2, _h in resets)):   # (a range's start: the NEXT reset)
                continue                                   # a reset in between: two weeks mixed
            b = budget * engine.mult("weekly", _tier_at(ch, t1, tier)) / engine.mult("weekly", tier)
            rise = p1 - p0
            lap = 100.0 * used(loose or t0, t1) / b
            if t1 - t0 > MAX_STEP or loose:                # how much is known, not when
                gaps.append({"from": db.iso(loose or t0), "to": db.iso(t1), "points": round(rise, 1), "laptops": round(lap, 1),
                             "not_tracked": round(max(rise - lap, 0.0), 1)})
                continue
            steps.append((t0, t1, rise, lap))
            # the rise over the step's hours by time; the laptops' part by each message's hour
            span = (t1 - t0).total_seconds()
            h = int(t0.timestamp() // HOUR)
            while h * HOUR < t1.timestamp():
                lo, hi = max(h * HOUR, t0.timestamp()), min((h + 1) * HOUR, t1.timestamp())
                if hi > lo and rise:
                    hours[h][0] += rise * (hi - lo) / span
                h += 1
            i = bisect.bisect_right(ts, t0)
            j = bisect.bisect_right(ts, t1)
            for k in range(i, j):
                hours[int(ts[k].timestamp() // HOUR)][1] += 100.0 * xs[k][1] / b
        # periods: steps next to each other, of one kind, with use left over
        periods, cur = [], None
        for t0, t1, rise, lap in steps:
            left = rise - lap
            kind = None if left < COVERED else ("idle" if lap < IDLE_SHARE * rise else "busy")
            if cur and kind == cur["kind"] and t0 == cur["to"]:
                cur["to"], cur["points"], cur["laptops"] = t1, cur["points"] + rise, cur["laptops"] + lap
                continue
            if cur:
                periods.append(cur)
            cur = {"kind": kind, "from": t0, "to": t1, "points": rise, "laptops": lap} if kind else None
        if cur:
            periods.append(cur)
        periods = [{"from": db.iso(p["from"]), "to": db.iso(p["to"]), "points": round(p["points"], 1),
                    "laptops": round(p["laptops"], 1), "not_tracked": round(p["points"] - p["laptops"], 1),
                    "idle": p["kind"] == "idle"}
                   for p in periods if p["points"] - p["laptops"] >= MIN_POINTS]
        periods.reverse()                                   # newest first
        gaps.reverse()                                      # newest first
        out[aid] = {"from": db.iso(since), "samples": len(rs), "gaps": gaps,
                    "hours": [[h, round(r, 2), round(l, 2)] for h, (r, l) in sorted(hours.items()) if r >= 0.005 or l >= 0.005],
                    "periods": periods}
    return out
