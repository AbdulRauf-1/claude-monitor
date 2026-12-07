"""The desktop app's plan-usage samples -> readings the engine can use.

Each sample (from agent/planusage.py) is an account's weekly % and 5-hour %
at a moment, with no reset time. The engine needs each reading's window, so
it is worked out here, every time the state is built (better information -
a reset typed from /usage, a terminal reading - then improves old samples
too):

weekly  - the weekly reset comes back at the same time every week. Its time
          is taken from a known reset (a typed or terminal reading), or
          from the samples themselves: where the % drops sharply, the reset
          was between the two samples (only drops seen within a few hours
          are precise enough). Every sample then belongs to the week ending
          at the next reset after it. With neither, weekly samples are left
          out (nothing can be known about their window).
5-hour  - a window opens with the first message after the previous one
          closed and resets 5 hours later. A known reset wins; otherwise a
          new window starts when the % drops, or when the previous window
          must have ended; its start is the first monitored message in the
          gap, else the middle of the gap (at most 5 hours back).
"""

from datetime import timedelta

WEEK = timedelta(days=7)
FIVE = timedelta(hours=5)
DROP_WEEK = 5.0                     # a fall this big between samples is a weekly reset
TIGHT = timedelta(hours=6)          # only drops seen within this are precise enough
ALIGN = timedelta(hours=3)          # a newer drop this far off the known schedule moves it
SAMPLE_GAP = timedelta(minutes=15)  # the app samples about this often
# a sample out of line with the ones on both sides of it is not the account's
# (2026-11-12, claude-zinc: 32% -> 18% -> 33%, Farley's own account read as
# she switched to it; the drop was taken as a reset and the week's messages vanished)
OUTLIER_RATE = 10.0                # weekly points an hour: faster than any account climbs
OUTLIER_SPAN = timedelta(hours=6)  # ... and only between samples this close
SWITCH_NEAR = timedelta(minutes=30)  # a laptop that sent another account's sample this close was switching
# (v4.67) a laptop whose desktop-app messages this close to a sample all went to another account had switched
MSG_NEAR = timedelta(minutes=30)
FRESH_WEEK = 15      # a weekly % this high right after a drop isn't a new week's first reading


def thin(rows, every=timedelta(hours=2)):
    """rows: [(t, %, reset, ...)] in time order. Keep a reading when its % or
    window changed, every 2 hours, and the last one of each window: 15-minute
    samples of an unchanged % add nothing but work."""
    out = []
    for i, r in enumerate(rows):
        last_of_window = i + 1 == len(rows) or rows[i + 1][2] != r[2]
        if (not out or r[1] != out[-1][1] or r[2] != out[-1][2] or r[0] - out[-1][0] >= every
                or last_of_window):
            out.append(r)
    return out


def on_the_hour(lo, hi):
    """The reset inside [lo, hi]: weekly limits reset on a whole hour (cobalt
    13:00, indigo 07:00 UTC from Claude Code itself), so the whole hour in the
    span nearest its middle; else the middle."""
    mid = lo + (hi - lo) / 2
    top = mid.replace(minute=0, second=0, microsecond=0)
    hours = [h for h in (top, top + timedelta(hours=1)) if lo <= h <= hi]
    return min(hours, key=lambda h: abs(h - mid)) if hours else mid


def _narrow(spans):
    """Spans [(lo, hi)] (oldest first) that each hold one weekly reset, laid on
    the newest one's week and narrowed while they agree; an older span that
    doesn't agree is an older schedule (an early reset moved it) and stops it.
    -> (lo, hi) of the newest reset."""
    lo, hi = spans[-1]
    for a, b in reversed(spans[:-1]):
        k = round(((lo - a) + (hi - b)) / 2 / WEEK)
        nlo, nhi = max(lo, a + k * WEEK), min(hi, b + k * WEEK)
        if nlo > nhi:
            break
        lo, hi = nlo, nhi
    return lo, hi


def weekly_anchor(samples, known):
    """A reset time of this account's weekly window (any week), or None.

    samples: [(t, %)] in time order; known: reset times from typed or
    terminal readings. Every drop seen within TIGHT says the reset lies in
    that span; together they pin it down (claude-cyan, 2026-10-30: a drop
    seen within 32 minutes and a newer one within 4 hours - its newest drop's
    middle, 12:17 UTC, was taken; the real reset is 14:00 UTC, 7 pm PKT)."""
    spans = [(t1, t2) for (t1, p1), (t2, p2) in zip(samples, samples[1:])
             if p2 < p1 - DROP_WEEK and t2 - t1 <= TIGHT]
    # (v4.68, 2026-12-07) a drop off the account's schedule is a reset someone redeemed (Claude's reset option: the
    # week back to 0%, its reset day and hour stay - the admin); the schedule moves only when two drops agree on a new
    # time. Before, one off-schedule drop moved it (the redeem's hour became the account's weekly reset)
    groups = _phase_groups(spans)
    if known:
        anchor = max(known)
        moved = [g for g in groups if len(g) >= 2 and not _same_phase(on_the_hour(*g[-1]), anchor)
                 and on_the_hour(*g[-1]) > anchor - WEEK]
        if moved:
            anchor = on_the_hour(*_narrow(max(moved, key=lambda g: g[-1][1])))   # the schedule moved (twice seen)
        return anchor
    if not groups:
        return None
    # the time most drops agree on; a tie goes to the older time (the schedule moves only when seen twice)
    best = max(enumerate(groups), key=lambda x: (len(x[1]), -x[0]))[1]
    return on_the_hour(*_narrow(best))


def _same_phase(a, b, tol=ALIGN):
    k = round((a - b) / WEEK)
    return abs(a - (b + k * WEEK)) <= tol


def _phase_groups(spans):
    """Spans [(lo, hi)] (oldest first) of weekly drops, grouped by the time of week they fall at (within ALIGN):
    each group oldest first. A redeemed reset is a group of its own."""
    groups = []
    for sp in spans:
        h = on_the_hour(*sp)
        for g in groups:
            if _same_phase(h, on_the_hour(*g[-1])):
                g.append(sp)
                break
        else:
            groups.append([sp])
    return groups


def after_use(t1, t2, p2, units, threshold):
    """A drop's earliest possible reset, from the account's own messages: the
    app read p2% at t2, so the reset came after the monitored use that would
    already show more than that (threshold: half a point of the week, in $,
    set high so it never narrows too far).
    claude-denim, 2026-11-03: Farley worked until 18:22 PKT on the old week,
    so its Tuesday reset is after 18:05, not after 11:06."""
    if not units or not threshold:
        return t1
    # read p2% after the reset: everything since it is at most p2 + 0.5 points
    threshold = threshold * (p2 + 0.5) / 0.5
    acc = 0.0
    for t, u in reversed(units):
        if t <= t1:
            break
        if t <= t2:
            acc += u
            if acc >= threshold:
                return max(t1, t)
    return t1


def loose_reset(samples, units=None, threshold=None):
    """When no drop was seen closely enough (laptops whose desktop app writes
    only a few samples a day): every fall of DROP_WEEK+ between two samples
    less than a week apart says the reset lies between them; the reset comes
    back every week, so those spans, laid on one week, narrow it down.
    units: [(t, $)] of the account's messages (time order) narrow each span.
    -> (earliest, latest) of the latest reset, or None."""
    spans = [(after_use(t1, t2, p2, units, threshold), t2) for (t1, p1), (t2, p2) in zip(samples, samples[1:])
             if p2 < p1 - DROP_WEEK and t2 - t1 < WEEK]
    if not spans:
        return None

    def narrowed(base, others):
        lo, hi = base
        for a, b in others:
            k = round(((lo - a) + (hi - b)) / 2 / WEEK)
            lo, hi = max(lo, a + k * WEEK), min(hi, b + k * WEEK)
            if lo >= hi:
                return None
        return lo, hi
    if len(spans) == 1 or narrowed(spans[-1], spans[:-1]):
        return narrowed(spans[-1], spans[:-1])
    # (v4.68) they don't all agree: a reset someone redeemed is one drop off the week's time. The time most of the
    # drops agree on (2+), the drops off it left out; with no such agreement it stays unknown, as before
    best = None
    for i, base in enumerate(spans):
        fit = [sp for j, sp in enumerate(spans) if j != i and narrowed(base, [sp])]
        if len(fit) + 1 >= 2 and (best is None or len(fit) + 1 > best[0] or (len(fit) + 1 == best[0] and base[1] > best[1][1])):
            got = narrowed(base, fit)
            if got:
                best = (len(fit) + 1, base, got)
    return best[2] if best and best[0] * 2 > len(spans) - 0 and best[0] >= 2 else None


def fits_week(t, lo, hi, slack=timedelta(0)):
    """Is t a time the weekly reset in [lo, hi] can be, in any week?
    (2026-11-04: checking a reset an admin knows; the range is moved onto
    t's week first.)"""
    k = round(((lo - t) + (hi - t)) / 2 / WEEK)
    return lo - k * WEEK - slack <= t <= hi - k * WEEK + slack


def weekly_reset_for(t, anchor):
    """The end of the weekly window containing t."""
    k = (t - anchor) // WEEK + 1
    return anchor + k * WEEK


def five_hour_windows(samples, known, events=()):
    """[(t, %, reset, approx)] for 5-hour samples that are inside a window;
    approx = the window's start was worked out, not known.

    known: reset times from typed / terminal 5-hour readings;
    events: times of this account's monitored messages (sorted)."""
    kw = sorted((r - FIVE, r) for r in known)
    out, cur, prev = [], None, None
    ev = sorted(events)
    for t, p in samples:
        k = next(((a, b) for a, b in kw if a <= t < b), None)
        if k:
            cur = (k[0], k[1], False)
        elif p <= 0:
            cur = None if (cur is None or t >= cur[1]) else cur
            prev = (t, p)
            continue
        else:
            dropped = prev is not None and p < prev[1] - 0.5
            if cur is None or t >= cur[1] or dropped:
                lo = prev[0] if prev else t - SAMPLE_GAP
                if cur is not None and not dropped:
                    lo = max(lo, cur[1])
                lo = max(lo, t - FIVE)
                first = next((e for e in ev if lo < e <= t), None)
                start = first if first is not None else lo + (t - lo) / 2
                end = start + FIVE
                nxt = next((a for a, b in kw if a > start), None)
                if nxt is not None and nxt < end:
                    end = nxt
                cur = (start, end, True)
        out.append((t, p, cur[1], cur[2]))
        prev = (t, p)
    return out


def blips(rs):
    """Samples the desktop app wrote before it had the account's numbers: 0%
    weekly and 0% 5-hour, and the next sample back at or above the one before
    (claude-denim, 2026-10-30 03:22: 10% -> 0 -> 27% three hours later, two
    days after its week reset). A real reset doesn't come back up. Taken as a
    drop, such a sample contradicted the real resets and left the account with
    no week at all. rs: [(t, five_hour, seven_day)] in time order."""
    out = []
    for i, (t, fh, sd) in enumerate(rs):
        if (sd == 0 and not fh and 0 < i < len(rs) - 1 and rs[i - 1][2] and rs[i + 1][2] is not None
                and rs[i + 1][2] >= rs[i - 1][2]):
            continue
        out.append((t, fh, sd))
    # 2026-11-12: a sample that drops (or jumps) and is back at the level before
    # it at the next sample, faster than any account climbs, isn't the account's
    # either - one at a time, the worst first, until none is left
    while True:
        bad = None
        for i in range(1, len(out) - 1):
            (t0, _a, p0), (t1, _b, p1), (t2, _c, p2) = out[i - 1], out[i], out[i + 1]
            if p0 is None or p1 is None or p2 is None or t2 - t0 > OUTLIER_SPAN:
                continue
            up = max((t2 - t1).total_seconds() / 3600.0, 1 / 60.0)
            jump = max((t1 - t0).total_seconds() / 3600.0, 1 / 60.0)
            if ((p1 < p0 - 2 and p2 >= p0 - 1 and (p2 - p1) / up > OUTLIER_RATE)
                    or (p1 > p0 + 2 and abs(p2 - p0) <= 1 and (p1 - p0) / jump > OUTLIER_RATE)):
                gap = abs(p1 - p0)
                if bad is None or gap > bad[1]:
                    bad = (i, gap)
        if bad is None:
            return out
        del out[bad[0]]


def load(conn, since=None):
    """The desktop app's samples [(account_id, t, device_id, five_hour,
    seven_day)] in time order, without those a laptop filed under the wrong
    account while switching (`foreign`). Every reader of plan_usage goes
    through this (store, untracked, weights, planchange), then `blips`."""
    import db
    q = "SELECT account_id, t, device_id, five_hour, seven_day FROM plan_usage"
    rows = [(r[0], db.parse(r[1]), r[2], r[3], r[4]) for r in
            (conn.execute(q + " WHERE t >= ? ORDER BY t", (db.iso(since),)) if since else conn.execute(q + " ORDER BY t"))]
    bad = foreign(rows)
    bad |= switched(conn, [r for r in rows if (r[0], r[1], r[2]) not in bad])
    return [r for r in rows if (r[0], r[1], r[2]) not in bad] if bad else rows


def switched(conn, rows):
    """(v4.67, 2026-12-04) Samples a laptop filed under an account it had just LEFT. Alan Ravi Cherie's laptop
    moved from indigo (98%) to zinc at about 15:00; its 15:22 sample - zinc's 60% - was filed under
    indigo, and since nobody used indigo after that, no later indigo sample showed it was out of line (`foreign`
    needs one on both sides): indigo showed a made-up new week at 60% until someone used it again.
    Only a DROP is taken (the harm: a drop reads as a new week, and with nobody on the account nothing puts it
    right). A sample is the laptop's other account's when it is more than 2 points below the account's own
    previous sample, every desktop-app message of that laptop in the MSG_NEAR after it went to one other
    account (2 or more, the account known for certain; with none after it, the MSG_NEAR before it), and it
    can't be the start of a new week: FRESH_WEEK % or more, or within 3 points of that other account's own
    sample (any laptop, within 3 h). The desktop app's samples are of the account it is signed in to, and so
    are its messages (Alan: last indigo message 14:53, the sample 15:22 at 60%, zinc's messages from 15:25).
    Checked on 35 days of live samples: only that one is taken; jumps up stay (Hadley's slate really hit
    100% at 07:38 on 2026-11-17 and then moved to cobalt, at 89%). rows: in time order.
    -> set of (account_id, t, device_id) to leave out."""
    import db
    q = ("SELECT account_id, count(*) FROM usage_events WHERE device_id=? AND ts >= ? AND ts %s ? "
         "AND entrypoint='claude-desktop' AND acct_src IN ('log', 'session') GROUP BY account_id")
    by_acct = {}
    for aid, t, dev, fh, sd in rows:
        if sd is not None:
            by_acct.setdefault(aid, []).append((t, sd))
    out, prev = set(), {}
    for aid, t, dev, fh, sd in rows:
        p0 = prev.get(aid)
        if sd is not None and p0 is not None and sd < p0 - 2 and dev:
            got = dict(conn.execute(q % "<=", (dev, db.iso(t), db.iso(t + MSG_NEAR))).fetchall()) \
                or dict(conn.execute(q % "<", (dev, db.iso(t - MSG_NEAR), db.iso(t))).fetchall())
            if len(got) == 1 and aid not in got and sum(got.values()) >= 2:
                other = next(iter(got))
                near = [p for tt, p in by_acct.get(other, []) if abs(tt - t) <= timedelta(hours=3)]
                if sd >= FRESH_WEEK or any(abs(p - sd) <= 3 for p in near):
                    out.add((aid, t, dev))
                    continue
        if sd is not None:
            prev[aid] = sd
    return out


def foreign(rows):
    """The samples a laptop filed under one account while it was switching to
    or from another (it sent another account's sample within SWITCH_NEAR) and
    that are out of line with the account's own samples on both sides - a
    drop the next sample is back from, or a jump it is back down from, however
    far apart. rows: [(account_id, t, device_id, five_hour, seven_day)].
    -> set of (account_id, t, device_id) to leave out (2026-11-12)."""
    by_dev, by_acct = {}, {}
    for aid, t, dev, fh, sd in rows:
        by_dev.setdefault(dev, []).append((t, aid))
        if sd is not None:
            by_acct.setdefault(aid, []).append((t, dev, sd))
    out = set()
    for aid, xs in by_acct.items():
        xs.sort(key=lambda x: x[0])
        for i in range(1, len(xs) - 1):
            t, dev, p1 = xs[i]
            p0, p2 = xs[i - 1][2], xs[i + 1][2]
            if not ((p1 < p0 - 2 and p2 >= p0 - 1) or (p1 > p0 + 2 and abs(p2 - p0) <= 1)):
                continue
            if any(a != aid and abs(tt - t) <= SWITCH_NEAR for tt, a in by_dev.get(dev, [])):
                out.add((aid, t, dev))
    return out


def readings(rows, known_weekly, known_5h, events, units=None, thresholds=None, spans=None):
    """rows: [(account_id, t, five_hour, seven_day)] (any order, any laptop).
    known_*: {account_id: [reset times]}; events: {account_id: [times]};
    units: {account_id: [(t, $)]} and thresholds: {account_id: $} narrow a
    loosely seen reset; spans (a dict, filled in): {account_id: (earliest,
    latest)} of a weekly reset not seen to the hour.
    -> [(account_id, kind, t, percent, resets_at, approx)]"""
    by = {}
    for aid, t, fh, sd in rows:
        by.setdefault(aid, []).append((t, fh, sd))
    out = []
    for aid, rs in by.items():
        rs.sort(key=lambda r: r[0])
        rs = blips(rs)
        wk = [(t, sd) for t, _, sd in rs if sd is not None]
        anchor = weekly_anchor(wk, known_weekly.get(aid) or [])
        if anchor is not None:
            for t, p, r in thin([(t, p, weekly_reset_for(t, anchor)) for t, p in wk]):
                out.append((aid, "weekly", t, p, r, False))
        else:
            span = loose_reset(wk, (units or {}).get(aid), (thresholds or {}).get(aid))
            if span:
                lo, hi = span
                if spans is not None:
                    spans[aid] = span
                mid = on_the_hour(lo, hi)
                # a sample inside the reset's span (any week) can't be placed: left out
                ok = [(t, p) for t, p in wk
                      if not (lo + round((t - mid) / WEEK) * WEEK < t <= hi + round((t - mid) / WEEK) * WEEK)]
                for t, p, r in thin([(t, p, weekly_reset_for(t, mid)) for t, p in ok]):
                    out.append((aid, "weekly", t, p, r, True))     # its window is only approximate
        fv = [(t, fh) for t, fh, _ in rs if fh is not None]
        for t, p, r, approx in thin(five_hour_windows(fv, known_5h.get(aid) or [], events.get(aid) or [])):
            out.append((aid, "5h", t, p, r, approx))
    return out
