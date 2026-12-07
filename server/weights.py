"""How much each Claude model version counts toward a plan's limits
(2026-11-09).

pricing.py prices every Opus alike ($15/$75), every Sonnet alike, every Haiku
alike. Claude's own limits don't: on indigo (2026-11-09, two laptops and nothing
else) Alan's Opus 4.6 moved the week's % about three times faster per $ than
Rafe's Opus 5.5, so Alan looked smaller than Rafe and the gap showed as "not
tracked". Here each version gets a weight, learned from Claude's own readings:
the steps between the desktop app's weekly samples (same week, 30 min - 8 h,
a rise of 1+ points) against what each version used in them, every account with
its own scale, Opus 5 = 1. A weight is pulled toward 1 by how little evidence
backs it (steps where the version is at least a quarter of the use), so a
version with a handful of steps can't swing the numbers; a version never seen
(old, or brand new) counts as 1 - like its family in the price table - until
readings teach it. Models that aren't Claude (a local model run through Claude
Code) count nothing toward a Claude account.

2026-11-11 (Fable 5.2 arrived and counted 1.0 while Fable 5.1 counts ~1.6): every
Claude model name is read as family + version, whatever comes next (Fable 5.2,
Mythos, Opus 6, Sonnet 6-1, old "claude-3-5-sonnet", Bedrock / Vertex ids, "[1m]"
suffixes); a version not learned yet counts like the nearest learned version of
its family (the newest one before it), Mythos like the Fable of the same version
(same capabilities and prices), and its own readings pull it from there - not
from 1 - as they come in.

Back-test on the live data (10 days, 93 readings): the app within 3 points of
Claude's next reading 72% -> 78%, average error 2.60 -> 2.42 points; indigo
(Alan Opus 4.6 / Rafe Opus 5.5 / not tracked) 2.2 / 3.3 / 3.6% -> 3.9 / 3.3 / 1.9%.
"""
import math
import functools
import re
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import db
import planusage

LEARN_DAYS = 45
SHRINK = 6.0                 # steps of evidence at which a weight moves halfway (in log) to what the data says
STEP_MIN, STEP_MAX = timedelta(minutes=30), timedelta(hours=8)
BASE = "opus-5"
REFRESH = 6 * 3600           # seconds: re-learned four times a day (the steps change slowly)
LOWEST, HIGHEST = 0.2, 5.0   # a weight outside this is a data problem, not a model

# a family with no readings of its own counts like this one (same capabilities and prices)
SIBLING = {"mythos": "fable"}
_NOT_FAMILY = {"v", "latest", "preview", "fast", "beta", "claude"}

_lock = threading.Lock()
_cache = {"at": 0.0, "value": None, "db": None}


@functools.lru_cache(maxsize=8192)
def version(model):
    """(v4.71: remembered per name - a build asked 638,000 times for a few dozen names)
    A model id -> its version key ("opus-4-6", "fable-5-2", "mythos-5-2"),
    the family alone when the name has no version, "claude" for no name, or
    None for a model that isn't Claude. Any family and any version: new ones
    need no change here."""
    m = (model or "").lower().strip()
    if not m or m == "unknown":
        return "claude"                   # no model name (older agents): counted, as the price table does
    m = re.sub(r"\[[^\]]*\]", "", m)              # "claude-opus-5-5[1m]"
    m = re.sub(r"^(?:[a-z]{2,6}\.)?anthropic\.", "", m)   # Bedrock: "us.anthropic.claude-..."
    m = m.split("@")[0].split(":")[0]             # Vertex "@20250929", Bedrock "-v1:0"
    if not m.startswith("claude"):
        return None
    toks = [t for t in re.split(r"[-_./]", m)[1:] if t]
    fam = next((t for t in toks if t.isalpha() and t not in _NOT_FAMILY), None)
    if fam is None:
        return "claude"
    i = toks.index(fam)
    nums = []
    for t in toks[i + 1:]:                        # "opus-4-1-20250805": 4, 1, then the date
        if t.isdigit() and len(t) <= 2:
            nums.append(t)
        else:
            break
    if not nums:                                  # the old naming: "claude-3-5-sonnet-20241022"
        nums = [t for t in toks[:i] if t.isdigit() and len(t) <= 2]
    return "-".join([fam] + nums)


def _key(v):
    return tuple(int(x) for x in v.split("-")[1:] if x.isdigit())


def nearest(v, weights):
    """The weight a version not learned yet counts with: the same version of
    its sibling family (Mythos -> Fable), else the newest learned version of its
    family before it (or the oldest after it), else the sibling family's, else 1."""
    fam = v.split("-")[0]
    sib = SIBLING.get(fam)
    if sib and sib + v[len(fam):] in weights:
        return weights[sib + v[len(fam):]]
    for f in (fam, sib):
        if not f:
            continue
        same = sorted((_key(k), w) for k, w in weights.items() if k.split("-")[0] == f and _key(k))
        if same:
            here = _key(v)
            before = [w for k, w in same if k <= here]
            return before[-1] if before else same[0][1]
    return 1.0


_resolved = {"id": None, "map": {}}


def weight(model, weights):
    v = version(model)
    if v is None:
        return 0.0
    if v in weights:
        return weights[v]
    if _resolved["id"] is not id(weights):
        _resolved["id"], _resolved["map"] = id(weights), {}
    if v not in _resolved["map"]:
        _resolved["map"][v] = nearest(v, weights)
    return _resolved["map"][v]


def learn(conn, now=None):
    """{version: weight} from Claude's own readings, plus details for the app."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=LEARN_DAYS)
    ev = defaultdict(list)
    for r in conn.execute("SELECT account_id, ts, model, usd FROM usage_events WHERE account_id IS NOT NULL AND ts >= ? "
                          "AND COALESCE(model,'') != '<synthetic>'", (db.iso(since),)):
        v = version(r[2])
        if v and r[3]:
            ev[r[0]].append((db.parse(r[1]), v, r[3]))
    for x in ev.values():
        x.sort()
    # Claude's readings, without samples out of line with their neighbours (planusage, 2026-11-12)
    raw = defaultdict(list)
    for aid, t, _dev, fh, sd in planusage.load(conn, since):
        if sd is not None:
            raw[aid].append((t, fh, sd))
    pu = {aid: [(t, float(sd)) for t, _fh, sd in planusage.blips(rs)] for aid, rs in raw.items()}
    steps = []
    for aid, rs in pu.items():
        es = ev.get(aid) or []
        j = 0
        for (t0, p0), (t1, p1) in zip(rs, rs[1:]):
            if not (STEP_MIN <= t1 - t0 <= STEP_MAX) or p1 - p0 < 1 or p1 >= 99.5:
                continue
            while j < len(es) and es[j][0] <= t0:
                j += 1
            x = defaultdict(float)
            k = j
            while k < len(es) and es[k][0] <= t1:
                x[es[k][1]] += es[k][2]
                k += 1
            if sum(x.values()) > 0:
                steps.append((aid, p1 - p0, dict(x)))
    groups = sorted({g for _, _, x in steps for g in x})
    raw = {g: 1.0 for g in groups}
    if BASE in groups and len(steps) >= 20:
        scale = {}
        accts = sorted({a for a, _, _ in steps})
        for _ in range(60):
            for aid in accts:
                num = sum(r * sum(raw[g] * v for g, v in x.items()) for a, r, x in steps if a == aid)
                den = sum(sum(raw[g] * v for g, v in x.items()) ** 2 for a, r, x in steps if a == aid)
                scale[aid] = num / den if den else 1.0
            for g in groups:
                if g == BASE:
                    continue
                num = den = 0.0
                for a, r, x in steps:
                    if g in x:
                        rest = sum(raw[h] * v for h, v in x.items() if h != g)
                        num += scale[a] * x[g] * (r - scale[a] * rest)
                        den += (scale[a] * x[g]) ** 2
                if den:
                    raw[g] = min(max(num / den, LOWEST), HIGHEST)
    n = {g: sum(1 for _, _, x in steps if x.get(g, 0.0) >= 0.25 * sum(x.values())) for g in groups}
    # each weight is pulled toward what it would count as without its own
    # readings: its nearest learned relative (Fable 5.2 -> Fable 5.1), else 1
    first = {g: (1.0 if g == BASE else math.exp(n[g] / (n[g] + SHRINK) * math.log(raw[g]))) for g in groups}
    out = {}
    for g in groups:
        if g == BASE:
            out[g] = 1.0
            continue
        others = {k: w for k, w in first.items() if k != g and n[k] >= n[g] and n[k] > 0}
        prior = nearest(g, others) if g != "claude" else 1.0
        share = n[g] / (n[g] + SHRINK)
        out[g] = round(math.exp(share * math.log(raw[g]) + (1 - share) * math.log(prior)), 3)
    return {"weights": out, "raw": {g: round(raw[g], 3) for g in groups}, "steps": n, "total_steps": len(steps),
            "learned_at": db.iso(now)}


def current(conn):
    """The weights now (re-learned every REFRESH seconds; {} - every model as
    the price table - when there are too few readings to learn from)."""
    with _lock:
        if _cache["value"] is not None and _cache["db"] == db.DB_PATH and time.time() - _cache["at"] < REFRESH:
            return _cache["value"]
    try:
        value = learn(conn)
    except Exception:                     # never let the weights stop the numbers
        value = {"weights": {}, "raw": {}, "steps": {}, "total_steps": 0, "learned_at": None}
    with _lock:
        _cache["value"], _cache["at"], _cache["db"] = value, time.time(), db.DB_PATH
    return value


def reset():
    with _lock:
        _cache["value"], _cache["at"] = None, 0.0
