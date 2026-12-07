"""Calculation engine v3: each laptop's own share of each account's limits.

Pure functions over plain data - no database, no clock (callers pass `now`).
`server/store.py` (phase 4) feeds it from SQLite; tests feed it simulations.

The model:

    laptop % = 100 * laptop usage units in the window / (B * plan multiple)

* usage units  - API-equivalent cost of each message (pricing.usd), so Opus
                 counts ~5x Sonnet, the way the real limits behave;
* B            - the Pro plan's budget for the window kind, one number for the
                 whole fleet; Max 5x = 5 B, Max 20x = 20 B;
* B is learned - between two readings of one account the % rises by dP while
                 the tracked laptops use U units. Untracked users (people
                 without the agent, claude.ai web, mobile) only ADD to dP, so
                 100 U / dP is a lower bound on the account's budget, equal to
                 it when nobody untracked was active. The highest such values
                 across the fleet - the clean gaps - give B.
"""

import bisect
import operator
import itertools
import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import timedelta

WINDOW = {"weekly": timedelta(days=7), "5h": timedelta(hours=5)}
TIERS = {"pro": 1, "max5": 5, "max20": 20}      # the plans; also their 5-hour multiples
# How each plan's limit compares with Pro's. Since 2026-11 Claude's plans are
# Pro, Max (Claude says 5x Pro) and Ultra (Claude says 10x Pro a week, no
# 5-hour limit for verified accounts - claude.com/pricing). The WEEKLY sizes
# stay the measured 1 : 3.5 : 6 (Anthropic's earlier 40-80 / 140-280 / 240-480
# h): checked 2026-11-02 against every account's readings, 1 : 5 : 10 pulled
# the learned Pro budget from $2,014 to $1,315 (Ultra's own readings fix it at
# ~$12-13k whatever the multiple) and the fully monitored Pro accounts then ran
# up to 9.5 points ahead of their readings; with 1 : 3.5 : 6 they are within
# 1.3. The 5-hour sizes are the plans' 1 : 5 : 20 (Ultra: only while Claude
# still reports a 5-hour % for it).
# 2026-11-26 (the admin: "not tracked goes way above even when all the members
# are monitored"): measured again with the model weights (2026-11-09) - week by
# week for six weeks every Pro account's own steps give ~$1,800 and every Max
# account's ~$9,000 (5x; 3.5x made them read $2,100-2,600 Pro, next to Pro's own
# $1,800), steady, so Max is 5x as Claude says. Ultra 6.5x: indigo's weeks as Ultra
# (before its change to Max, 10 Nov) measure ~$12,300, the "~$12-13k" Ultra was
# always measured at; cobalt, the only Ultra now, has outside use (reads lower).
MULT = {"weekly": {"pro": 1.0, "max5": 5.0, "max20": 6.5},
        "5h": {"pro": 1.0, "max5": 5.0, "max20": 20.0}}


def mult(kind, tier):
    """The plan's limit as a multiple of Pro's, for this kind of limit."""
    return MULT["5h" if kind == "5h" else "weekly"][tier]
# Claude's plan names since 2026-11 (claude.com/pricing): Max = 5x Pro, Ultra = the
# former Max 20x (10x Pro a week, no 5-hour limit for verified accounts). The
# keys stay max5 / max20: they are stored in the database.
TIER_LABEL = {"pro": "Pro", "max5": "Max", "max20": "Ultra"}
# Budget measurements older than this are ignored (limits can change).
MEASUREMENT_AGE = timedelta(days=28)


# --------------------------------------------------------------------------
# inputs
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
    device_id: str
    account_id: str
    ts: object            # timezone-aware datetime
    units: float          # API-equivalent cost of the message


@dataclass(frozen=True)
class Reading:
    account_id: str
    kind: str             # "weekly" | "5h"
    at: object            # when the % was observed
    percent: float
    resets_at: object     # identifies the window instance
    whole: bool = True    # typed readings are whole numbers (rounded)
    approx: bool = False  # window worked out from samples, its start only estimated
    auto: bool = False    # Claude's own number (desktop app, Claude Code) - never typed by a person


@dataclass
class Account:
    account_id: str
    reported_tier: str = None   # from terminal Claude Code: exact
    override_tier: str = None   # set by a person on the account page
    # a plan change seen in Claude's own readings (planchange.py, 2026-11-10):
    # (last reading on the old plan, first on the new), whether the account is
    # Ultra now (True / False; None = no change seen), and the plan before it
    changed_at: tuple = None
    ultra_now: bool = None
    tier_before: str = None


# readings from before an account's plan change teach the budget as their own
# "account", with the plan it had then (a Max week's steps read as Ultra would
# move every account's budget - like cobalt's flipping plan did, 2026-11-10)
BEFORE = "#before"


def split_at_change(gs, accounts):
    """(gaps, {pseudo account: plan before}) - each changed account's gaps
    from before its change under its own id + BEFORE; gaps across it left out."""
    ch = {a.account_id: a for a in accounts.values() if a.changed_at}
    if gs is None or not ch:
        return gs, {}
    out = []
    for g in gs:
        a = ch.get(g.account_id)
        if a is None:
            out.append(g)
        elif g.end <= a.changed_at[0]:
            out.append(replace(g, account_id=g.account_id + BEFORE))
        elif g.start >= a.changed_at[1]:
            out.append(g)
    return out, {aid + BEFORE: a.tier_before for aid, a in ch.items() if a.tier_before in TIERS}


def tier_from_text(text):
    """Map Claude's rate-limit tier strings to "pro" / "max5" / "max20".
    Pro is reported as "default_claude_ai" (2026-10-30: every Pro account looked
    "plan unknown" until a plan was set by hand)."""
    t = (text or "").lower().replace("-", "_")
    if "20x" in t or "max_20" in t or "ultra" in t:
        return "max20"
    if "5x" in t or "max_5" in t or "max" in t:
        return "max5"
    if "pro" in t or t in ("default_claude_ai", "claude_ai"):
        return "pro"
    return None


# --------------------------------------------------------------------------
# usage lookups
# --------------------------------------------------------------------------

_first = operator.itemgetter(0)


class Usage:
    """Cumulative usage per account and per (account, device), for fast sums."""

    def __init__(self, events):
        per_acct = defaultdict(list)
        per_dev = defaultdict(list)
        for e in events:
            per_acct[e.account_id].append((e.ts, e.units))
            per_dev[(e.account_id, e.device_id)].append((e.ts, e.units))
        self._acct = {k: self._cum(v) for k, v in per_acct.items()}
        self._dev = {k: self._cum(v) for k, v in per_dev.items()}
        self.devices_of = defaultdict(set)
        for (a, d) in per_dev:
            self.devices_of[a].add(d)
        self._timeline = defaultdict(list)
        for e in sorted(events, key=lambda e: e.ts):
            self._timeline[e.device_id].append((e.ts, e.account_id))

    @staticmethod
    def _cum(items):
        items.sort(key=_first)
        return [t for t, _u in items], list(itertools.accumulate(u for _t, u in items))

    @staticmethod
    def _upto(series, t):
        times, cum = series
        i = bisect.bisect_right(times, t)
        return cum[i - 1] if i else 0.0

    def last(self, account_id, device_id):
        """When the laptop last sent a message on this account, or None."""
        s = self._dev.get((account_id, device_id))
        return s[0][-1] if s and s[0] else None

    def account(self, account_id, t0, t1):
        """Tracked units on the account in (t0, t1]."""
        s = self._acct.get(account_id)
        return self._upto(s, t1) - self._upto(s, t0) if s else 0.0

    def device(self, account_id, device_id, t0, t1):
        s = self._dev.get((account_id, device_id))
        return self._upto(s, t1) - self._upto(s, t0) if s else 0.0

    def when_account_reaches(self, account_id, t0, units):
        """First time t > t0 at which tracked units in (t0, t] reach `units`."""
        s = self._acct.get(account_id)
        if not s or units <= 0:
            return t0 if units <= 0 else None
        times, cum = s
        base = self._upto(s, t0)
        i = bisect.bisect_left(cum, base + units)
        return times[i] if i < len(times) else None

    def switches(self, device_id, since=None):
        """[(account_id, first_ts, last_ts)] runs of consecutive use."""
        out = []
        for ts, acct in self._timeline.get(device_id, []):
            if since and ts < since:
                continue
            if out and out[-1][0] == acct:
                out[-1] = (acct, out[-1][1], ts)
            else:
                out.append((acct, ts, ts))
        return out


# --------------------------------------------------------------------------
# readings -> windows -> gaps
# --------------------------------------------------------------------------

def _non_decreasing(readings):
    """Drop readings that break the rise of the % inside one window.

    Within a window the % never falls, so a reading higher than later ones is
    a typo (or a stale cache). Keep the longest non-decreasing run in time,
    which survives one bad value instead of blocking everything after it.
    """
    rs = sorted(readings, key=lambda r: r.at)
    tails, idx, prev = [], [], [None] * len(rs)
    for i, r in enumerate(rs):
        j = bisect.bisect_right([rs[k].percent for k in idx], r.percent)
        if j > 0:
            prev[i] = idx[j - 1]
        if j == len(idx):
            idx.append(i)
        else:
            idx[j] = i
    out, k = [], idx[-1] if idx else None
    while k is not None:
        out.append(rs[k])
        k = prev[k]
    return out[::-1]


# Readings of one window can disagree on its reset time: typed ones are
# copied by hand ("Mon 7:00 AM" for 06:59:59) and may be off by minutes or an
# hour. Readings whose reset times are this close belong to one window.
RESET_TOLERANCE = {"weekly": timedelta(hours=3), "5h": timedelta(minutes=30)}
# At or above this the % is pinned at 100 and says nothing about usage.
CAPPED = 99.5
# Without a reading at 100%, an estimate past 100% is "near the limit", not
# "limit reached" - unless the laptops then went quiet (blocked) for this long
BLOCKED_AFTER = timedelta(minutes=30)
BLOCKED_USE = 3.0          # % of the budget: at most this after the crossing (the estimate runs early)
NEAR_CAP = 99.0            # an estimate without a reading at 100% shows at most this
OWN_STEP = 5.0             # an account's own steps of this many points prove its budget
OWN_RATE_MIN = (5.0, 50.0, timedelta(hours=6))   # points, units, time: enough to measure an account's own rate


def own_rate(anchors, usage, aid):
    """How fast this account's % has really grown per unit its monitored
    laptops used, this window: (last % - first %) / units in between. It
    includes use the monitor can't see (Claude chat, phones, laptops without
    the agent) in proportion, so the account's figure after its last exact
    reading keeps pace with the real one. anchors: [(time, %)], oldest first
    (the window start at 0% when it is exact). None when there's too little."""
    pts, units, span = OWN_RATE_MIN
    if len(anchors) < 2:
        return None
    (t0, p0), (t1, p1) = anchors[0], anchors[-1]
    if p1 - p0 < pts or t1 - t0 < span:
        return None
    u = usage.account(aid, t0, t1)
    return (p1 - p0) / u if u >= units else None
# A drop this big, confirmed by the next reading, is an early reset of the
# account's limits (Anthropic does this occasionally), not a typo.
RESET_DROP = 5.0


def _clusters(rs, kind):
    """Group one account's readings of one kind into windows by reset time."""
    rs = sorted(rs, key=lambda r: r.resets_at)
    groups = []
    for r in rs:
        if groups and r.resets_at - groups[-1][0].resets_at <= RESET_TOLERANCE[kind]:
            groups[-1].append(r)
        else:
            groups.append([r])
    out = []
    for g in groups:
        # the window's true reset time: a terminal reading's if there is one
        # (exact), otherwise the middle of the typed ones
        exact = sorted(r.resets_at for r in g if not r.whole)
        pool = exact or sorted(r.resets_at for r in g)
        out.append((pool[len(pool) // 2], g))
    return out


def _segments(rs):
    """Split one window's readings at confirmed early resets.

    Returns [(start_or_None, readings)]; None = the window's own start, else
    the estimated time of the reset (halfway between the readings around it).

    A reset needs two readings in a row more than RESET_DROP below the
    segment's high point. The high point only counts readings that a later
    reading backs up (comes within RESET_DROP of it), so one mistyped high
    value (95 for 9.5) can't make normal readings after it look like a reset;
    _non_decreasing then drops the typo.

    (v4.68, 2026-12-07) The newest reading alone is enough when it is Claude's own number (`auto`: the desktop app,
    Claude Code - never a typo): Claude now lets a person redeem a weekly reset (a full one, or a Fable one that gives
    back the week's Fable use) at any time, and the week keeps its usual reset day. cobalt: 97% on Thursday, a reset
    used, 33% on Sunday - waiting for a second reading left the card at "≈ 99%" with nobody to correct it. A reading
    filed under an account a laptop just left is taken out before this (planusage.switched / foreign).
    """
    rs = sorted(rs, key=lambda r: r.at)
    segs = [[None, []]]

    def supported_top(seg):
        # one pass from the end, keeping the highest % seen after each reading
        top, after = -1.0, None
        for r in reversed(seg):
            if after is not None and after >= r.percent - RESET_DROP:
                top = max(top, r.percent)
            after = r.percent if after is None else max(after, r.percent)
        return top

    for i, r in enumerate(rs):
        seg = segs[-1][1]
        if seg and i + 1 < len(rs):
            top = supported_top(seg)
            if r.percent < top - RESET_DROP and rs[i + 1].percent < top - RESET_DROP:
                prev = seg[-1].at
                segs.append([prev + (r.at - prev) / 2, []])
        elif seg and i + 1 == len(rs) and r.auto:
            # the newest reading, Claude's own: a drop below the backed-up high point (or, with nothing backed up
            # yet, below the reading before it) is a reset someone redeemed
            top = supported_top(seg)
            if top < 0:
                top = seg[-1].percent
            if r.percent < top - RESET_DROP:
                prev = seg[-1].at
                segs.append([prev + (r.at - prev) / 2, []])
        segs[-1][1].append(r)
    return [(start, items) for start, items in segs]


def windows(readings):
    """{(account, kind, resets_at, start, exact_start): [readings, cleaned]}.

    One entry per window segment. `start` is the window's start
    (resets_at - span) with exact_start=True, or the estimated time of an
    early reset with exact_start=False.
    """
    grouped = defaultdict(list)
    for r in readings:
        if r.kind in WINDOW and r.resets_at is not None and r.percent is not None:
            grouped[(r.account_id, r.kind)].append(r)
    out = {}
    for (acct, kind), rs in grouped.items():
        for resets_at, members in _clusters(rs, kind):
            for start, seg in _segments(members):
                exact = start is None
                start = resets_at - WINDOW[kind] if exact else start
                kept = _non_decreasing(seg)
                if kept:
                    out[(acct, kind, resets_at, start, exact)] = kept
    return out


# Between two readings of a window whose start is only estimated (desktop-app
# samples), a step is used only when they are this close: a window ending and
# the next one starting in between would otherwise look like a small rise.
APPROX_STEP = timedelta(hours=1)
# Plan detection only: a weekly window can't reset and climb back past the
# earlier % within a day without it showing, so steps between desktop-app
# readings up to this far apart still tell an account's plan.
DETECT_APPROX_STEP = timedelta(hours=24)
DETECT_STEPS, DETECT_SPREAD = 5, 1.6     # steps of OWN_STEP+ points agreeing within this factor

# How far a reading can be from the truth: typed readings are whole numbers
# (+-0.5), terminal ones have one decimal (+-0.05), the window start is exactly 0.
SLACK = {"start": 0.0, "whole": 0.5, "decimal": 0.05}


@dataclass
class Gap:
    account_id: str
    kind: str
    start: object
    end: object
    d_percent: float
    units: float          # tracked units in (start, end]
    precise: bool         # neither end is a typed (whole-number) reading
    slack: float = 0.0    # the most the true rise can exceed d_percent
    step: bool = True     # True: between consecutive readings; False: span from window start
    from_start: bool = False  # starts at the window's exact start (0%)

    @property
    def budget_floor(self):
        """The account's budget is at least this - guaranteed.

        Untracked users only add to the rise, and the rise is taken at its
        largest possible value given rounding, so this never overstates the
        budget (and so never understates a laptop's %).
        """
        return 100.0 * self.units / (self.d_percent + self.slack)

    @property
    def consistency(self):
        """The smallest budget at which the monitored laptops, from the window
        start to this reading, used no more than the reading itself.

        A budget below it would show a laptop above its own account (the
        reading says the account was at P%, the laptops alone would be more).
        The reading is taken as typed; only small typed values (where rounding
        is a big part of the number) get their rounding allowance.
        """
        p = self.d_percent
        pad = self.slack if p < (20.0 if self.slack >= 0.5 else 2.0) else 0.0
        return 100.0 * self.units / (p + pad)

    @property
    def budget_ratio(self):
        """100 * U / dP without rounding padding: unbiased when the gap is
        clean (rounding errs both ways), used where cleanliness is established."""
        return 100.0 * self.units / self.d_percent


def gaps(win, usage, approx_step=APPROX_STEP, kinds=None):
    """Two kinds of gap per window, both from the % readings:

    * steps - between consecutive readings (merged until the % has moved at
      least 2 points between typed readings, 1 between terminal ones): short,
      so most likely to be clean;
    * spans - from the window start (exactly 0%) to each reading: long, so
      rounding hardly matters, and clean whenever the account is used only
      by laptops with the agent.
    """
    out = []
    for (acct, kind, resets_at, start, exact), rs in win.items():
        if kinds and kind not in kinds:
            continue
        # A reading pinned at 100% hides how far past the budget the account
        # went (extra usage), so it can't end or start a gap. After an early
        # reset the exact start time is unknown, so there is no 0% anchor.
        readings = [(r.at, float(r.percent), "whole" if r.whole else "decimal", r.approx)
                    for r in rs if r.at > start and r.percent < CAPPED]
        # a window known only from desktop-app samples has no exact start
        exact = exact and not all(r.approx for r in rs)
        anchors = ([(start, 0.0, "start", False)] if exact else []) + readings

        def add(i, j, step):
            (ta, pa, sa, xa), (tb, pb, sb, xb) = anchors[i], anchors[j]
            if (xa or xb) and tb - ta > approx_step:
                return
            u = usage.account(acct, ta, tb)
            if u > 0 and pb > pa:
                out.append(Gap(acct, kind, ta, tb, pb - pa, u,
                               precise="whole" not in (sa, sb), slack=SLACK[sa] + SLACK[sb], step=step,
                               from_start=sa == "start"))

        i = 0
        while i < len(anchors) - 1:
            j = i + 1
            while j < len(anchors):
                whole = "whole" in (anchors[i][2], anchors[j][2])
                if anchors[j][1] - anchors[i][1] >= (2.0 if whole else 1.0):
                    break
                j += 1
            if j >= len(anchors):
                break
            add(i, j, True)
            i = j
        if exact:
            for j in range(2, len(anchors)):    # j=1 is already the first step
                add(0, j, False)
    return out


@dataclass
class Fit:
    kind: str
    budget: float = None          # B: Pro budget in units per 100%
    gaps_used: int = 0
    top: list = field(default_factory=list)
    confidence: str = "none"      # none | low | medium | high
    source: str = "learned"       # learned | set (by the admin, see compute)
    learned: float = None         # what the data says, kept when the admin sets B
    floor: float = None           # smallest B that keeps every laptop within its account
    raised_by: str = None         # the account whose reading set that floor, when it raised B


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _overlap_value(steps):
    """If the steps' plausible ranges all overlap (allowing one outlier),
    return the middle of the overlap, else None.

    Each step's true rise lies within d_percent +- slack (typed readings are
    rounded), so its budget lies in [100U/(dP+slack), 100U/(dP-slack)]. On a
    fully tracked account every range contains the true budget, so they all
    overlap; on a shared account, steps taken at different times of day carry
    different amounts of other people's use, and the ranges drift apart.
    Needs 4+ steps.
    """
    ranges = []
    for g in steps:
        # only steps precise enough to tell clean from shared: rounding may
        # move them at most 20% (typed steps of 5+ points; terminal steps)
        if g.slack > 0.2 * g.d_percent:
            continue
        lo = 100.0 * g.units / (g.d_percent + g.slack)
        hi = 100.0 * g.units / (g.d_percent - g.slack)
        ranges.append((lo, hi))
    if len(ranges) < 4:
        return None

    def meet(rs):
        lo, hi = max(r[0] for r in rs), min(r[1] for r in rs)
        return math.sqrt(lo * hi) if lo <= hi else None

    v = meet(ranges)
    if v is None and len(ranges) >= 5:
        for i in range(len(ranges)):
            v = meet(ranges[:i] + ranges[i + 1:])
            if v is not None:
                break
    return v


def consistent_accounts(all_gaps, kind, tiers):
    """Accounts whose steps all agree - very likely used only by laptops
    running the agent.

    On a fully tracked account every step gives the same ratio (budget),
    morning or night. On a shared account the ratio swings with the other
    people's hours. Needs 4+ steps; the extremes are dropped before judging.
    Returns {account_id: median normalised step value}.
    """
    by_acct = defaultdict(list)
    for g in all_gaps:
        if g.kind == kind and g.step and tiers.get(g.account_id) in TIERS:
            by_acct[g.account_id].append(g)
    out = {}
    for aid, steps in by_acct.items():
        v = _overlap_value(steps)
        if v is not None:
            out[aid] = v / mult(kind, tiers[aid])
    return out


# B from each account's steps added up (2026-11-26): all its laptops' use over all
# of Claude's rises between readings up to AGG_STEP apart. Outside use only adds
# to the rises, so an account shared with people outside the monitor reads LOW
# and a fully monitored one reads true: B = the highest of them. Single steps were
# used before - B was their 3rd-highest "floor" of hundreds, and a stale or
# out-of-line sample on any account set every account's budget (live: $2,828
# where every fully monitored Pro account measured ~$1,800, so a third of their
# use showed as "not tracked").
AGG_STEP = timedelta(hours=12)
AGG_MIN_STEPS = 6
AGG_MIN_POINTS = 15.0
AGG_MIN_ACCOUNTS = 2


def account_budgets(agg_gaps, kind, tiers, since=None):
    """{account: its measured budget / its plan's multiple} for accounts with
    AGG_MIN_STEPS+ steps and AGG_MIN_POINTS+ points of rise while their laptops
    worked."""
    by = defaultdict(lambda: [0.0, 0.0, 0])
    for g in agg_gaps or ():
        if (g.kind == kind and g.step and tiers.get(g.account_id) in TIERS and g.units > 0 and g.d_percent >= 1.0
                and (since is None or g.end >= since)):
            x = by[g.account_id]
            x[0] += g.units
            x[1] += g.d_percent
            x[2] += 1
    return {aid: 100.0 * u / p / mult(kind, tiers[aid]) for aid, (u, p, n) in by.items()
            if n >= AGG_MIN_STEPS and p >= AGG_MIN_POINTS}


def fit_budget(kind, all_gaps, tiers, since=None, floor_gaps=None, agg_gaps=None):
    """B, and how sure we are, from the gaps on accounts with a known plan.

    Every gap's floor / plan multiple is a guaranteed lower bound on B.

    Strong evidence (confidence high):
      * an account whose steps all agree (consistent_accounts): its median;
      * three or more short terminal steps that agree within 15%: their median.
    B is the largest strong value (all are lower bounds, so the largest is
    closest to the truth).

    Without strong evidence, B is the third-highest floor (second with 3-4,
    highest with fewer) - still a lower bound, so laptop %s are upper limits
    ("at most"), and confidence is low. Two agreeing terminal steps or one
    consistent-looking account short of 4 steps give medium.
    """
    # Anthropic can change the limits; only recent measurements count.
    usable = [g for g in all_gaps if g.kind == kind and tiers.get(g.account_id) in TIERS
              and (since is None or g.end >= since)]
    # The floors (guaranteed lower bounds, and "never below what a reading
    # proves") rest only on use the agents saw happen (floor_gaps, 2026-11-06):
    # a new laptop's uploaded history filed by session folder days before its
    # install had set them - Abbot Ravi's raised the Pro week by 24%.
    sure = usable if floor_gaps is None else [g for g in floor_gaps if g.kind == kind and tiers.get(g.account_id) in TIERS
                                              and (since is None or g.end >= since)]
    vals = sorted((g.budget_floor / mult(kind, tiers[g.account_id]) for g in sure), reverse=True)
    if not vals:
        sure = usable
        vals = sorted((g.budget_floor / mult(kind, tiers[g.account_id]) for g in usable), reverse=True)
    fit = Fit(kind=kind, gaps_used=len(vals))
    agg = account_budgets(agg_gaps, kind, tiers, since) if agg_gaps is not None else {}
    # (one account alone can't tell outside use from its budget: 2+ needed, else the floors below)
    if len(agg) >= AGG_MIN_ACCOUNTS:
        # (the old floor is kept only to report; each account keeps its own "laptops
        # never above its reading" in _account_window)
        cons = [(g.consistency / mult(kind, tiers[g.account_id]), g.account_id) for g in sure if g.from_start]
        fit.floor = max(cons)[0] if cons else None
        # the highest - the 2nd highest once 4+ accounts qualify, so one odd account (a
        # laptop's messages filed under the wrong account, an old plan's stretch) can't
        # set every account's budget (live 2026-11-26: indigo's weeks as Ultra before its
        # change read $2,048 Pro-equivalent, the Pro accounts $1,650-1,880)
        top = sorted(agg.values(), reverse=True)
        fit.budget = top[1] if len(top) >= 4 else top[0]
        fit.top = top
        fit.gaps_used = len(agg)
        fit.confidence = "high" if len(agg) >= 3 else "medium"
        return fit
    if not vals:
        return fit
    strong = list(consistent_accounts(usable, kind, tiers).values())
    precise = sorted((g.budget_ratio / mult(kind, tiers[g.account_id]) for g in usable if g.step and g.precise),
                     reverse=True)
    if len(precise) >= 3 and precise[0] / precise[2] <= 1.15:
        strong.append(_median(precise[:3]))
    # Every floor is a guaranteed lower bound on B, so B can't be below the
    # proven ones. (The k-th highest rather than the highest, so one mistyped
    # reading can't set it.)
    k = 3 if len(vals) >= 5 else (2 if len(vals) >= 3 else 1)
    proven = vals[k - 1]
    # A "strong" candidate below a proven floor is contaminated - an account
    # that only LOOKED fully tracked because its untracked users happened to
    # work the same hours as its tracked ones. Drop those.
    strong = [v for v in strong if v >= 0.9 * proven]
    if strong:
        fit.budget = max(max(strong), proven)
        fit.confidence = "high"
        fit.top = sorted(strong, reverse=True)
    else:
        fit.budget = proven
        fit.top = vals[:k + 2]
        fit.confidence = "medium" if (len(precise) >= 2 and precise[0] / precise[1] <= 1.15) else "low"
    # "Never below what the readings prove" (from each window's start to each reading
    # the monitored laptops can't have used more than the reading) was one floor for
    # every account until 2026-11-26: one account's reading raised every account's
    # budget (the e2e S67: 17 -> 40 for all). It is now each account's own, in
    # _account_window (the weekly limit); here it is only reported. The 5-hour fit
    # keeps it pooled (its windows have their own budget_w per window).
    cons = [(g.consistency / mult(kind, tiers[g.account_id]), g.account_id) for g in sure if g.from_start]
    if cons:
        fit.floor, who = max(cons)
        if kind != "weekly" and fit.floor > fit.budget:
            fit.budget, fit.raised_by = fit.floor, who
    return fit


# A reading is doubtful when the laptops' own use up to it needs a budget far
# above the other evidence - a typo like 4 for 40, or another account's %
# typed into this one. Other accounts' figures can't be the yardstick (an
# account shared with people who don't run the agent always looks small), so
# only the account's own other readings and a firmly learned budget are.
DOUBTFUL_VS_OWN = 5.0
DOUBTFUL_VS_STRONG = 1.6


def doubtful(all_gaps, tiers, fits, since=None):
    """{(account_id, kind, at): reason} for readings that don't fit."""
    out = {}
    for kind in WINDOW:
        # a reading at 100% is Claude saying the limit is reached (a "limit
        # reached" notice, 2026-11-04): never "too low" for the use before it
        spans = [g for g in all_gaps if g.kind == kind and g.from_start and tiers.get(g.account_id) in TIERS
                 and (since is None or g.end >= since) and g.d_percent < CAPPED]
        f = fits.get(kind)
        strong = max(f.top) if (f and f.confidence == "high" and f.source == "learned" and f.top) else None
        # each account's two highest values (by reading), so "the highest of
        # the others" is one lookup per reading instead of a scan
        vals = defaultdict(dict)
        for g in spans:
            c = g.consistency / mult(kind, tiers[g.account_id])
            vals[g.account_id][g.end] = max(c, vals[g.account_id].get(g.end, c))
        best = {aid: sorted(v.items(), key=lambda kv: -kv[1])[:2] for aid, v in vals.items()}
        for g in spans:
            c = g.consistency / mult(kind, tiers[g.account_id])
            v = vals[g.account_id]
            others = [x for end, x in best[g.account_id] if end != g.end]
            if strong and c > DOUBTFUL_VS_STRONG * strong:
                out[(g.account_id, kind, g.end)] = "the monitored laptops alone used more than this % allows"
            elif len(v) >= 3 and others and c > DOUBTFUL_VS_OWN * others[0]:
                out[(g.account_id, kind, g.end)] = "far too low next to this account's other readings"
    return out


@dataclass
class TierInfo:
    tier: str = None
    source: str = "unknown"       # reported | override | detected | unknown
    confidence: str = "none"
    at_least: str = None          # when unknown: the smallest plan still possible


def _consistent_value(account_gaps):
    """One account's budget if its steps' ranges overlap (it looks fully
    tracked), else None - before its plan is known."""
    return _overlap_value([g for g in account_gaps if g.step])


def detect_tier(account_gaps, budget):
    """The account's plan, only when the evidence settles it.

    Untracked use (people without the agent, claude.ai web) makes an account's
    gaps look like a SMALLER plan, never a bigger one. So:

    * a fully tracked-looking account (its steps all agree): the plan whose
      budget is nearest - conclusive;
    * otherwise the gaps only prove "at least this big": if only Max 20x can
      explain them, that's conclusive; anything less is left unknown, with the
      smallest plan still possible recorded in `at_least`.
    """
    if not account_gaps or not budget:
        return TierInfo()
    clean = _consistent_value(account_gaps)
    if clean is not None:
        ratio = clean / budget
        tier = min(TIERS, key=lambda t: abs(math.log(ratio / mult("weekly", t))))
        return TierInfo(tier, "detected", "high")
    # steps that agree (the highest and lowest left out): an account used by
    # the monitored laptops alone - other people's use comes and goes and
    # would spread them apart
    vals = sorted(g.budget_ratio for g in account_gaps if g.step and g.d_percent >= OWN_STEP)
    if len(vals) >= DETECT_STEPS:
        mid = vals[1:-1]
        if mid[-1] / mid[0] <= DETECT_SPREAD:
            ratio = _median(mid) / budget
            tier = min(TIERS, key=lambda t: abs(math.log(ratio / mult("weekly", t))))
            return TierInfo(tier, "detected", "medium")
    floors = sorted((g.budget_floor for g in account_gaps), reverse=True)
    best = floors[0] if len(floors) < 3 else floors[1]       # one lucky value can't decide it
    ratio = best / budget
    # (a margin of at most half the way to Ultra: with Max 5x and Ultra 6.5x since
    # 2026-11-26, a fixed 1.35 needed 6.75x - more than Ultra itself)
    if ratio > mult("weekly", "max5") * min(1.35, math.sqrt(mult("weekly", "max20") / mult("weekly", "max5"))):
        return TierInfo("max20", "detected", "medium")
    info = TierInfo()
    info.at_least = "max5" if ratio > mult("weekly", "pro") * 1.35 else "pro"
    return info


def resolve_tiers(accounts, all_gaps, fits):
    """The plan Claude reports first (it is the account's real plan - the
    admin, 2026-10-30: "it should always be detected"), then one set by hand,
    then detection against the fleet budget."""
    out = {}
    weekly = fits.get("weekly")
    by_acct = defaultdict(list)
    for g in all_gaps:
        if g.kind == "weekly":
            by_acct[g.account_id].append(g)
    for a in accounts.values():
        if a.ultra_now is not None:
            # Claude's own readings show the plan changed (2026-11-10, indigo:
            # Ultra -> Max): only Ultra has no 5-hour limit, so a plan name that
            # says otherwise is from before the change. A plan that fits wins
            # (reported, then set by hand); else what the steps since the change
            # show; else Ultra, or (not Ultra any more) Max until confirmed.
            def ok(t, u=a.ultra_now):
                return t in TIERS and (t == "max20") == u
            if ok(a.reported_tier):
                out[a.account_id] = TierInfo(a.reported_tier, "reported", "high")
            elif ok(a.override_tier):
                out[a.account_id] = TierInfo(a.override_tier, "override", "high")
            elif a.ultra_now:
                out[a.account_id] = TierInfo("max20", "changed", "high")
            else:
                d = detect_tier(by_acct.get(a.account_id, []), weekly.budget if weekly else None)
                out[a.account_id] = (TierInfo(d.tier, "changed", "medium") if ok(d.tier) and d.confidence == "high"
                                     else TierInfo("max5", "changed", "low"))
        elif a.reported_tier in TIERS:
            out[a.account_id] = TierInfo(a.reported_tier, "reported", "high")
        elif a.override_tier in TIERS:
            out[a.account_id] = TierInfo(a.override_tier, "override", "high")
    for a in accounts.values():
        if a.account_id not in out:
            d = detect_tier(by_acct.get(a.account_id, []), weekly.budget if weekly else None)
            if not d.tier:
                # (v4.69, 2026-12-07, the admin: "it should mark something first, if needed to be changed, then we can
                # do that") a plan Claude doesn't report and the readings don't show yet: the smallest plan still
                # possible - Pro unless the readings say at least Max - marked "assumed"; it never teaches the shared
                # budget, and Claude's report, a detection or a person's pick replaces it
                d = TierInfo(d.at_least or "pro", "assumed", "low", at_least=d.at_least)
            out[a.account_id] = d
    return out


# --------------------------------------------------------------------------
# the report
# --------------------------------------------------------------------------

def _apply_override(fits, override):
    """The admin's own Pro budget wins over the learned one (it is still
    learned, and shown next to it)."""
    for k, v in (override or {}).items():
        if k in fits and v:
            f = fits[k]
            fits[k] = Fit(kind=k, budget=float(v), gaps_used=f.gaps_used, top=f.top, confidence="high",
                          source="set", learned=f.budget, floor=f.floor)
    return fits


def _fit(accounts, readings, usage, since, budget_override, floor_usage=None):
    win = windows(readings)
    all_gaps = gaps(win, usage)
    floor_gaps = None if floor_usage is None else gaps(win, floor_usage)
    # an account whose plan changed: its earlier gaps count with the earlier plan
    fit_gaps, before = split_at_change(all_gaps, accounts)
    floor_gaps, _ = split_at_change(floor_gaps, accounts)
    # 1. B from accounts whose plan is known for sure (a plan name its own
    #    readings contradict is not sure - resolve_tiers decides those)
    known = {a.account_id: (a.reported_tier if a.reported_tier in TIERS else a.override_tier)
             for a in accounts.values()
             if (a.override_tier in TIERS or a.reported_tier in TIERS) and a.ultra_now is None}
    known.update(before)
    # (steps learn from every message whose account is certain, like plan detection)
    agg_gaps, _ = split_at_change(gaps(win, usage, approx_step=AGG_STEP, kinds=("weekly",)), accounts)
    agg = {"weekly": agg_gaps}
    fits = _apply_override({k: fit_budget(k, fit_gaps, known, since, floor_gaps, agg.get(k)) for k in WINDOW}, budget_override)
    # 2. detect the other plans, then refit including confident detections
    # plan detection also uses steps between desktop-app readings up to a day apart
    detect_gaps, _ = split_at_change(gaps(win, usage, approx_step=DETECT_APPROX_STEP, kinds=("weekly",)), accounts)
    tiers = resolve_tiers(accounts, detect_gaps, fits)
    firm = {aid: t.tier for aid, t in tiers.items()
            if t.tier and (t.source not in ("detected", "changed", "assumed") or t.confidence == "high")}
    firm.update(before)
    if len(firm) > len(known):
        fits = _apply_override({k: fit_budget(k, fit_gaps, firm, since, floor_gaps, agg.get(k)) for k in WINDOW}, budget_override)
    return win, all_gaps, fits, tiers, firm, detect_gaps, (floor_gaps if floor_gaps is not None else fit_gaps)


# An account whose own steps agree, measured only while every laptop that used
# it had the monitor, may run a SMALLER budget than its plan's average
# (claude-zinc, 2026-10-30: Pro measured ~$1,610 a week against the pooled
# ~$2,014, so its only laptop showed 74% of an 87% account). Then its laptops
# use that measured budget - never below what keeps them under the account's
# own reading, never below half the plan's.
# After an exact reading an account grows at its own measured pace when that
# is faster than its plan's - but at most this many times the plan's rate:
# uncapped, a shared account's pace ran up to 22-50 points past its next real
# reading (claude-lime, 2026-10-30; back-test of 93 steps: at most 1.5x had the
# smallest error and ran 5+ points ahead 3 times instead of 6).
# 2026-12-01: 1.25x - since the budget is learned right (v4.62) the account's own
# pace needs less room. Back-test on the live data, 26 moments Claude gave a new
# reading (avg 11 points after the one before): 1.5x missed by 2.3 on average
# (+1.0 bias, worst +9.0, 3 misses over 5 points high), 1.25x by 1.8 (+0.2, worst
# -5.8 / +3.8, none over 5 high), 1.0x by 1.9 (-1.0, worst -7.3).
OWN_RATE_CAP = 1.25
# A week without a reading from Claude: the account's limit may be this much bigger than
# its plan's average (indigo 2026-12-02: 1.22x), so its laptops' figures show as a range.
RANGE_SPAN = 1.25
OWN_LOW_STEPS = 3
OWN_LOW_SPREAD = 1.35
# A week that ended without a newer reading is carried forward on its weekly
# schedule for this many weeks (after that: the rolling 7-day fallback).
ROLL_WEEKS = 3


def own_measured(steps, aid, kind, since, installed, usage):
    """The budget this account's own readings measure, or None.

    steps: weekly steps (desktop-app readings up to a day apart allowed).
    Only steps of OWN_STEP+ points, after `since`, during which every laptop
    that used the account already had its agent (installed[device] <= step
    start) - history from before an install can't explain a rise. They must
    agree (largest / smallest <= OWN_LOW_SPREAD): untracked users come and go
    and spread them apart."""
    if not installed:
        return None
    vals = []
    for g in steps or ():
        if g.account_id != aid or g.kind != kind or not g.step or g.d_percent < OWN_STEP or g.end < since:
            continue
        devs = [d for d in usage.devices_of.get(aid, ()) if usage.device(aid, d, g.start, g.end) > 0]
        if not devs or any(installed.get(d) is None or installed[d] > g.start for d in devs):
            continue
        vals.append(g)
    if len(vals) < OWN_LOW_STEPS:
        return None
    ratios = sorted(g.budget_ratio for g in vals)
    if ratios[-1] / ratios[0] > OWN_LOW_SPREAD:
        return None
    # all agreeing steps together: whole-number readings make each step's own
    # ratio wobble, their sum doesn't
    return 100.0 * sum(g.units for g in vals) / sum(g.d_percent for g in vals)


def compute(now, accounts, events, readings, budget_override=None, learn_events=None, installed=None,
            floor_events=None):
    """Everything the app shows, as plain dicts.

    accounts: {account_id: Account}; events: [Event]; readings: [Reading].
    installed: {device_id: when its agent first reported} - lets an account's
    own readings measure its budget (own_measured); None turns that off.
    learn_events: the events whose account is known for sure, the only ones
    the budget is learned from (default: all). A laptop's history from before
    its agent was installed is credited to the account it was signed in to at
    install - a guess - so it counts toward the laptop, but must not teach
    the budget: one laptop that used another account then would make the
    budget look huge and every laptop's % tiny.
    floor_events: the events the budget's floors may rest on (default:
    learn_events) - only use the agents saw happen (2026-11-06).
    """
    readings0 = list(readings)
    usage = Usage(events)
    compute.usage = usage                  # (v4.71) store.build reuses it instead of building a second one
    learn = usage if learn_events is None else Usage(learn_events)
    sure = None if floor_events is None else Usage(floor_events)
    since = now - MEASUREMENT_AGE
    win, all_gaps, fits, tiers, firm, detect_gaps, sure_gaps = _fit(accounts, readings, learn, since, budget_override, sure)
    # 3. readings that don't fit are left out (and listed), then fit again -
    #    judged on use the agents saw happen, like the floors (2026-11-06)
    bad = {(a.split(BEFORE)[0], k, t): why for (a, k, t), why in doubtful(sure_gaps, firm, fits, since).items()}
    if bad:
        readings = [r for r in readings if (r.account_id, r.kind, r.at) not in bad]
        win, all_gaps, fits, tiers, firm, detect_gaps, sure_gaps = _fit(accounts, readings, learn, since, budget_override, sure)
    left_out = [{"account_id": a, "kind": k, "at": t, "percent": next((r.percent for r in readings0
                 if (r.account_id, r.kind, r.at) == (a, k, t)), None), "reason": why}
                for (a, k, t), why in bad.items()]
    # readings dropped for falling inside a window: listed when the drop is
    # more than rounding (a typed 7 before a terminal 6.8 is just rounding)
    kept = defaultdict(list)
    for (acct, kind, _r, _s, _e), rs in win.items():
        kept[(acct, kind)].extend(rs)
    kept_set = {r for rs in kept.values() for r in rs}
    for r in readings:
        if r.kind in WINDOW and r.resets_at is not None and r.percent is not None and r not in kept_set:
            same = [x for x in kept[(r.account_id, r.kind)] if abs(x.resets_at - r.resets_at) <= RESET_TOLERANCE[r.kind]]
            later = [x.percent for x in same if x.at > r.at]
            earlier = [x.percent for x in same if x.at < r.at]
            why = ("higher than the readings after it" if later and r.percent - min(later) > 1.0 else
                   "lower than the readings before it" if earlier and max(earlier) - r.percent > 1.0 else None)
            if why:
                left_out.append({"account_id": r.account_id, "kind": r.kind, "at": r.at, "percent": r.percent,
                                 "reason": why})
    left_out.sort(key=lambda x: x["at"], reverse=True)

    report = {"now": now, "fits": fits, "tiers": tiers, "accounts": {}, "devices": {}, "gaps": all_gaps,
              "doubtful": left_out}
    for aid in accounts:
        own = own_measured(detect_gaps, aid, "weekly", since, installed, usage)
        report["accounts"][aid] = {k: _account_window(now, aid, k, win, usage, fits[k], tiers[aid], all_gaps,
                                                      own if k == "weekly" else None,
                                                      sure if sure is not None else learn)
                                   for k in WINDOW}
    for aid, devs in usage.devices_of.items():
        for d in devs:
            report["devices"].setdefault(d, {"accounts": {}, "switches": usage.switches(d, now - WINDOW["weekly"])})
            report["devices"][d]["accounts"][aid] = {
                k: next((x for x in report["accounts"].get(aid, {}).get(k, {}).get("devices", [])
                         if x["device_id"] == d), None)
                for k in WINDOW}
    return report


def _current_window(now, aid, kind, win):
    """The newest window segment of this account and kind with readings:
    (resets_at, start, exact_start, readings) or None."""
    best = None
    for (a, k, resets_at, start, exact), rs in win.items():
        if a == aid and k == kind and rs:
            key = (resets_at, start)
            if best is None or key > (best[0], best[1]):
                best = (resets_at, start, exact, rs)
    return best


def own_floor(all_gaps, aid, kind, start):
    """The budget this account's own readings in its current window prove:
    its monitored laptops alone used U for a rise of dP points (taken at its
    largest given rounding), so the budget is at least U / dP. Untracked use
    only adds to the rise, so this never overstates the budget. Only steps
    of OWN_STEP+ points (rounding can't move them much)."""
    vals = [g.budget_floor for g in all_gaps or ()
            if g.account_id == aid and g.kind == kind and g.step and g.d_percent >= OWN_STEP
            and start is not None and g.start >= start]
    return max(vals) if vals else None


def _account_window(now, aid, kind, win, usage, fit, tier, all_gaps=None, measured=None, floor_usage=None):
    span = WINDOW[kind]
    cur = _current_window(now, aid, kind, win)
    early_after = None
    out = {"kind": kind, "tier": tier.tier, "tier_source": tier.source,
           "tier_confidence": tier.confidence, "tier_at_least": getattr(tier, "at_least", None),
           "devices": []}
    if cur and cur[0] > now:
        resets_at, start, exact, rs = cur
        last = rs[-1]
        out.update(window_known=True, window_start=start, resets_at=resets_at,
                   early_reset=not exact, reported=last.percent, reported_at=last.at,
                   readings=[(r.at, r.percent) for r in rs])
        # (v4.68) a reset redeemed this window: where it came down from (the highest % before it, same window)
        before = [r for (a, k, ra, s, _e), rs2 in win.items()
                  if a == aid and k == kind and ra == resets_at and s < start for r in rs2]
        out["early_from"] = max(r.percent for r in before) if (not exact and before) else None
        early_after = max(r.at for r in before) if (not exact and before) else None
    elif cur and kind == "weekly" and now - cur[0] < ROLL_WEEKS * span:
        # the week with readings has ended and the new one has none yet: weekly
        # limits reset on the same day and hour every week, so the new week
        # starts at the old reset - its laptops count from there (claude-cyan,
        # 2026-10-30: reset at 12:17, Upton still showed 63.7% of the new week
        # from the old 7-day fallback)
        n = int((now - cur[0]) / span)
        start = cur[0] + n * span
        out.update(window_known=True, window_start=start, resets_at=start + span, early_reset=False,
                   reported=None, reported_at=None, expired=False, rolled=True, readings=[], early_from=None)
    else:
        # no reading for the current window: fall back to a rolling window so
        # laptops still get a number; the account's own % is unknown
        start = now - span
        out.update(window_known=False, window_start=start, resets_at=None, early_reset=False,
                   reported=None, reported_at=None, expired=bool(cur), readings=[], early_from=None)
    budget = fit.budget * mult(kind, tier.tier) if (fit.budget and tier.tier) else None
    # (v4.68) a redeemed reset puts the week back to 0% and keeps its reset time (the admin, 2026-12-07): it came
    # after the reading before the drop, and no earlier than where the account's monitored use up to the first
    # reading after it adds up to that reading (use outside the monitor only adds) - so its laptops count from
    # there and never above the account. cobalt: 97% on Thursday 20:40, 33% on Sunday 05:03 - the halfway point
    # (Saturday) counted 1.7% of laptop use since the reset and called the rest "not tracked"
    if (budget and cur and cur[0] > now and not cur[2] and out.get("reported") is not None
            and out["reported"] < CAPPED and early_after is not None):
        first = cur[3][0]
        need = budget * first.percent / 100.0
        back = usage.account(aid, early_after, first.at)
        start = early_after if back <= need else (usage.when_account_reaches(aid, early_after, back - need) or early_after)
        out["window_start"] = start
    # window may prove it larger (then its laptops and its estimate aren't
    # overstated)
    own = own_floor(all_gaps, aid, kind, start) if (budget and out["window_known"]) else None
    out["budget_own"] = bool(own and own > budget)
    if out["budget_own"]:
        budget = own
    elif (budget and measured and budget * 0.5 <= measured < budget and out["window_known"] and out["reported"]
          and out["reported"] < CAPPED and fit.source != "set"):
        # (never over a budget the admin set by hand, never from a reading pinned at 100%)
        # its own readings measure a smaller budget: use it, but never so small
        # that its laptops would show more than the account's own reading
        keep = 100.0 * usage.account(aid, start, out["reported_at"]) / out["reported"]
        if keep < budget:
            budget = max(measured, keep)
            out["budget_own"] = True
    # its laptops never above its own reading (2026-11-26: per account now - the pooled
    # budget no longer carries one floor for everyone): from the week's start as the
    # laptops are counted (a reset known only as a range: its earliest hour) to each
    # reading of 3%+, against the reading as given - only a small whole-number one gets its
    # rounding allowance, exactly as the pooled floor did (Gap.consistency): the laptops of
    # a fully monitored account never show more than Claude said; on the use the agents
    # saw happen, like the pooled floor before (a new laptop's uploaded history doesn't move it)
    if budget and kind == "weekly" and cur and cur[0] > now and fit.source != "set":
        su = floor_usage if floor_usage is not None else usage

        def pad(r):
            sl = SLACK["whole" if r.whole else "decimal"]
            return sl if r.percent < (20.0 if sl >= 0.5 else 2.0) else 0.0
        keep = [100.0 * su.account(aid, start, r.at) / (r.percent + pad(r)) for r in cur[3]
                if r.at > start and 3.0 <= r.percent < CAPPED]
        if keep and max(keep) > budget:
            budget = max(keep)
            out["budget_own"] = True
    out["budget"] = budget
    if budget is None:
        out["status"] = "not_measured"
    elif tier.source == "detected":
        out["status"] = "calculated_plan_detected"
    else:
        out["status"] = "calculated"
    out["confidence"] = _min_conf(fit.confidence, tier.confidence) if budget else "none"

    tracked_now = tracked_at_reading = 0.0
    for d in sorted(usage.devices_of.get(aid, ())):
        u_now = usage.device(aid, d, start, now)
        if u_now <= 0:
            continue
        u_read = usage.device(aid, d, start, out["reported_at"]) if out["reported_at"] else None
        pct = 100.0 * u_now / budget if budget else None
        out["devices"].append({"device_id": d, "units": u_now, "percent": pct, "last_at": usage.last(aid, d)})
        tracked_now += u_now
        tracked_at_reading += u_read or 0.0
    out["devices"].sort(key=lambda x: -x["units"])
    out["tracked_units"] = tracked_now
    out["tracked_percent"] = 100.0 * tracked_now / budget if budget else None
    if budget and out["reported"] is not None:
        tracked_then = 100.0 * tracked_at_reading / budget
        out["not_tracked_percent"] = max(out["reported"] - tracked_then, 0.0)
        # the account can only have grown since the reading, and can't be
        # below what its monitored laptops used (a typed reading is rounded)
        # since the last exact reading the account grows by what the laptops
        # used, at the account's own measured pace when that is faster (other
        # people / chat on the account), else at the plan budget
        per_unit = 100.0 / budget
        anchors = ([(start, 0.0)] if (cur and cur[2]) else []) + [(r.at, float(r.percent)) for r in rs if r.percent < CAPPED]
        rate = own_rate(anchors, usage, aid) if cur else None
        out["own_rate"] = bool(rate and rate > per_unit)
        if out["own_rate"]:
            per_unit = min(rate, OWN_RATE_CAP * per_unit)
        out["account_now_at_least"] = max(out["reported"] + per_unit * (tracked_now - tracked_at_reading),
                                          out["tracked_percent"])
        out["over_explained"] = tracked_then > out["reported"] + 2.0   # budget likely too small
    else:
        out["not_tracked_percent"] = None
        out["account_now_at_least"] = None
        out["over_explained"] = False
    for d in out["devices"]:
        d["share_of_tracked"] = d["units"] / tracked_now if tracked_now else 0.0
    _over_limit(out, aid, now, usage, budget, start)
    # everything used, past the limit too: 100% + everything tracked after the
    # crossing (/usage stays at 100) - only for each laptop's part of it below
    used = out["account_now_at_least"]
    if out["over_limit"] and budget and used is not None:
        used = max(used, 100.0 + 100.0 * sum(d["beyond_units"] for d in out["devices"]) / budget)
    # A limit is 100%, never more (the admin, 2026-10-30: "if it is reached it
    # should be 100%"): a reached limit shows exactly 100% and no figure goes
    # past it. Use after the limit (extra usage) stays in each laptop's
    # beyond_percent.
    if out["over_limit"]:
        out["account_now_at_least"] = 100.0            # also with no budget learned yet (a reading or notice said 100)
    elif used is not None:
        out["account_now_at_least"] = min(used, 100.0)
    out["near_limit"] = False
    if (not out["over_limit"] and out["account_now_at_least"] is not None and out["account_now_at_least"] > NEAR_CAP
            and (out["tracked_percent"] or 0.0) <= NEAR_CAP):          # never below the laptops' own figures
        # estimated past 100% while the laptops kept working and no reading
        # says 100: not a reached limit, just close to it
        out["account_now_at_least"] = NEAR_CAP
        out["near_limit"] = True
    # Each laptop's part of everything the account has used so far (all
    # people, tracked or not): its % / the account's % now (past the limit,
    # of everything used); then no laptop's figure goes past 100% either.
    acct_now = used if out["over_limit"] else out["account_now_at_least"]
    for d in out["devices"]:
        # can't exceed 100%: with a conservative budget a laptop's estimate can
        # edge past the account's own figure when it did nearly all the work
        d["share_of_account"] = (min(d["percent"] / acct_now, 1.0)
                                 if (d["percent"] is not None and acct_now) else None)
        if d["percent"] is not None:
            d["percent"] = min(d["percent"], 100.0)
    # No reading from Claude this week (2026-12-02, indigo: 49% shown all night, Claude's
    # first reading 41%): the laptops' figures are a range - the low end is the same use
    # against a limit RANGE_SPAN x the plan's average (in 35 days of new weeks Claude's
    # first reading was never below it; use outside the monitor only adds to it).
    out["range_low"] = None
    if (kind == "weekly" and out["reported"] is None and not out["over_limit"]
            and (out["tracked_percent"] or 0.0) > 0):
        out["range_low"] = min(out["tracked_percent"], 100.0) / RANGE_SPAN
        for d in out["devices"]:
            d["percent_low"] = d["percent"] / RANGE_SPAN if d["percent"] is not None else None
    return out


def _over_limit(out, aid, now, usage, budget, start):
    """Did the account reach 100%, when, and how much each laptop used after.

    Past 100% Claude either blocks the account or, with extra usage (paid
    overage) on, lets it carry on while /usage keeps showing 100%.

    The crossing time is estimated from each reading (taken at the lowest
    value its rounding allows) plus the tracked usage after it, using the
    learned budget; the earliest estimate wins. Untracked use can only make
    the true crossing earlier still, while the learned budget is slightly
    conservative (a few % small), which pulls the estimate earlier too - so
    the crossing and the per-laptop "beyond the limit" figures are estimates
    whose accuracy follows the budget's (typically within ~5%).
    """
    readings = out.get("readings") or []
    capped = [(t, p) for t, p in readings if p >= CAPPED]
    hit = None
    if budget:
        # Each reading gives a lower bound on the % at its time (a typed
        # reading can be 0.5 high from rounding; a "100" may be 99.5). From
        # there, tracked usage alone reaching the rest of the budget is the
        # latest the crossing can be - untracked use only makes it earlier.
        # The earliest of these is used: still never before the truth.
        for t, p in readings:
            low = max(p - (0.5 if float(p).is_integer() else 0.05), 0.0)
            low = min(low, 100.0 - 1e-9)
            cross = usage.when_account_reaches(aid, t, (100.0 - low) / 100.0 * budget)
            if cross and cross <= now and (hit is None or cross < hit):
                hit = cross
        if not readings:
            cross = usage.when_account_reaches(aid, start, budget)
            if cross and cross <= now:
                hit = cross
    if capped and hit is None:
        # /usage showing 100% is conclusive that the limit was reached, even
        # when the budget-based estimate doesn't get there (a blocked account
        # adds no usage after it; the learned budget may be a hair large).
        hit = capped[0][0]
    if hit is not None and not capped:
        # Only an estimate says 100%. A blocked account goes quiet after it;
        # laptops still working mean it isn't blocked (or the estimate is
        # high) - then the estimate is "near the limit", not "reached".
        after = usage.account(aid, hit, now)
        recent = usage.account(aid, now - BLOCKED_AFTER, now)
        if now - hit < BLOCKED_AFTER or recent > 0 or after > BLOCKED_USE / 100.0 * budget:
            out["limit_estimated_at"] = hit
            hit = None
    out["limit_hit_at"] = hit
    out["over_limit"] = hit is not None
    out["limit_hit_by_reading"] = bool(capped)
    for d in out["devices"]:
        if hit is None:
            d["beyond_units"], d["beyond_percent"] = 0.0, (0.0 if budget else None)
        else:
            u = usage.device(aid, d["device_id"], hit, now)
            d["beyond_units"] = u
            d["beyond_percent"] = 100.0 * u / budget if budget else None


_ORDER = ["none", "low", "medium", "high"]


def _min_conf(a, b):
    return _ORDER[min(_ORDER.index(a or "none"), _ORDER.index(b or "none"))]
