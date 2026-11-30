"""A plan change seen in Claude's own readings (2026-11-10).

The plan an account's laptops report comes from each laptop's Claude Code
sign-in file, which only Claude Code refreshes: laptops that use the desktop
app alone keep reporting the plan the account had when they last refreshed it
(indigo went from Ultra to Max on 2026-11-10 and no laptop reported it).

Claude's own record does show it: the desktop app's samples carry the weekly
% and the 5-hour %, and only Ultra has no 5-hour limit - its samples have no
5-hour % at all (checked on every account: Pro and Max samples always have
one, 0 when nothing is open). So when an account's newest samples (two or more
in a row) have no 5-hour % and earlier ones had one, it became Ultra between
the two; the other way round, it is no longer Ultra. The engine then trusts
only a plan that fits (engine.resolve_tiers) and teaches the budget the steps
from before the change with the plan it had then (engine.split_at_change).
"""
from collections import defaultdict
from datetime import timedelta

import db
import engine
import planusage

MIN_RUN = 2            # samples in a row on the new side before a change counts
_DAY = timedelta(days=1)


def detect(conn, accounts=None):
    """{account_id: {"last_old": datetime, "first_new": datetime, "ultra_now": bool,
    "tier_before": "pro" | "max5" | "max20" | None}} for accounts whose newest
    desktop samples show a plan change. `accounts`: {id: engine.Account} (for
    the plan it reports), optional."""
    raw = defaultdict(list)
    for aid, t, _dev, fh, sd in planusage.load(conn):
        if sd is not None:
            raw[aid].append((t, fh, sd))
    rows = {aid: [(t, fh is None) for t, fh, _sd in planusage.blips(rs)] for aid, rs in raw.items()}
    changes = defaultdict(list)
    for r in conn.execute("SELECT account_id, at, old_plan, new_plan FROM plan_changes ORDER BY at"):
        changes[r[0]].append((db.parse(r[1]), r[2], r[3]))
    out = {}
    for aid, xs in rows.items():
        if len(xs) <= MIN_RUN:
            continue
        no5 = xs[-1][1]
        i = len(xs) - 1
        while i >= 0 and xs[i][1] == no5:
            i -= 1
        if i < 0 or len(xs) - 1 - i < MIN_RUN:
            continue                              # one regime only, or too few on the new side
        last_old, first_new = xs[i][0], xs[i + 1][0]
        reported = getattr((accounts or {}).get(aid), "reported_tier", None)
        if not no5:
            before = "max20"                      # no 5-hour % = Ultra
        else:
            # it became Ultra: the plan before is the one it reported then
            named = [engine.tier_from_text(old) for at, old, _new in changes.get(aid, [])
                     if at >= last_old - _DAY]
            before = named[0] if named else (reported if reported not in (None, "max20") else None)
            if before is None:
                # Claude reported the same plan name on both sides (Max 20x was
                # renamed Ultra on 2026-11-02): nothing to change
                continue
        out[aid] = {"last_old": last_old, "first_new": first_new, "ultra_now": no5, "tier_before": before}
    return out

