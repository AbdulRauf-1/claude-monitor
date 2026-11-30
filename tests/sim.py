"""Fleet simulator: generates usage and readings from a known truth.

A fleet has Claude accounts (each on a plan), and users. A user works on one
or more accounts over time (switching), on a laptop that may or may not run
the agent ("tracked"). Untracked users stand for people without the agent,
claude.ai web chat and the mobile app: they spend the account's limit but
send no events.

Readings are produced the two ways they arrive in real life:
* typed  - a person copies the % from /usage: whole numbers, a few a day;
* terminal - Claude Code in a terminal reports after every message of that
  laptop: one decimal, for the account that laptop is on.

Truth: account % = 100 * all usage in the window / (B * plan multiple).

Limits: when an account reaches 100% of its weekly budget, its users are
blocked unless the account has extra usage (paid overage) enabled; then
they carry on and the % stays shown as 100. Anthropic can also reset an
account's limits early (`early_reset`): usage counts from zero again.
"""

import os
import random
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))

import engine  # noqa: E402
import pricing  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 10, 12, 0, 0, tzinfo=UTC)          # a Monday


class Fleet:
    def __init__(self, seed=1, days=4, b_week=80.0 * 20 / 6, b_5h=8.0, start=T0):
        # b_week: a Pro week. Ultra (max20) is 6x that (measured weekly sizes), so the
        # default keeps an Ultra week at 1600 as before the per-limit multiples
        self.rng = random.Random(seed)
        self.start = start
        self.end = start + timedelta(days=days)
        self.b = {"weekly": b_week, "5h": b_5h}
        self.accounts = {}          # id -> dict(tier, reported, week_start)
        self.users = []             # dict(device, tracked, plan, hours, rate, opus_share, terminal)
        self.typed = []             # (account, time, kinds)
        self.events = []            # (ts, device, account, units, tracked)
        self.readings = []

    # ------------------------------------------------------------ fleet setup
    def account(self, aid, tier, reported=True, week_offset_h=12, extra_usage=False, early_reset=None):
        """Weekly window starts `week_offset_h` hours before the simulation.

        extra_usage: users carry on past 100% (paid overage).
        early_reset: datetime when Anthropic resets this account's limits.
        """
        self.accounts[aid] = {"tier": tier, "reported": reported,
                              "week_start": self.start - timedelta(hours=week_offset_h),
                              "extra_usage": extra_usage, "early_reset": early_reset}
        return self

    def user(self, device, plan, tracked=True, hours=(9, 18), rate=4.0, opus_share=0.9,
             terminal=False, size=1.0):
        """plan: [(account, from_datetime_or_None)] - switches over time."""
        self.users.append(dict(device=device, plan=plan, tracked=tracked, hours=hours,
                               rate=rate, opus_share=opus_share, terminal=terminal, size=size))
        return self

    def type_readings(self, account, hours=(9, 13, 18), kinds=("weekly",), days=None, extra=(),
                      reset_error_min=0):
        """reset_error_min: typed reset times are off by up to this many
        minutes (people copy "Mon 7:00 AM", not 06:59:59)."""
        d = self.start.replace(hour=0, minute=0, second=0, microsecond=0)
        while d < self.end:
            for h in hours:
                t = d.replace(hour=h, minute=self.rng.randint(0, 20))
                if self.start < t < self.end:
                    self.typed.append((account, t, kinds, reset_error_min))
            d += timedelta(days=1)
        for t in extra:
            self.typed.append((account, t, kinds, reset_error_min))
        return self

    # ------------------------------------------------------------------ run
    def _account_at(self, plan, t):
        cur = plan[0][0]
        for acct, since in plan:
            if since is None or since <= t:
                cur = acct
        return cur

    def _message_units(self, opus_share, size):
        model = "claude-opus-5-5" if self.rng.random() < opus_share else "claude-sonnet-5-5"
        cw = int(self.rng.uniform(1000, 15000) * size)
        cr = int(self.rng.uniform(20000, 150000) * size)
        out = int(self.rng.uniform(200, 2500) * size)
        return model, pricing.usd(model, 10, cw, cr, out)

    def run(self):
        t = self.start
        pending = []
        while t < self.end:
            for u in self.users:
                a, b = u["hours"]
                h = t.hour
                active = a <= h < b if a < b else (h >= a or h < b)
                if active and self.rng.random() < min(u["rate"] / 6.0, 1.0):   # 10-minute steps
                    ts = t + timedelta(minutes=self.rng.randint(0, 9))
                    acct = self._account_at(u["plan"], ts)
                    _, units = self._message_units(u["opus_share"], u["size"])
                    pending.append((ts, u["device"], acct, units, u["tracked"], u["terminal"]))
            t += timedelta(minutes=10)
        # Blocking at 100% (no extra usage) depends on everything used before,
        # so admit messages in time order.
        pending.sort(key=lambda e: e[0])
        for e in pending:
            ts, _, acct, units, _, _ = e
            if not self.accounts[acct]["extra_usage"] and self.true_percent(acct, "weekly", ts) >= 100.0:
                continue
            self.events.append(e)
        self.events.sort(key=lambda e: e[0])
        self._five_hour_windows()
        self._make_readings()
        return self

    def _five_hour_windows(self):
        """5-hour windows open at an account's first message after the last one closed."""
        self.fivewin = {aid: [] for aid in self.accounts}
        for ts, _, acct, _, _, _ in self.events:
            w = self.fivewin[acct]
            if not w or ts >= w[-1][1]:
                w.append((ts, ts + engine.WINDOW["5h"]))

    def window(self, acct, kind, t):
        if kind == "weekly":
            ws = self.accounts[acct]["week_start"]
            while ws + engine.WINDOW["weekly"] <= t:
                ws += engine.WINDOW["weekly"]
            return ws, ws + engine.WINDOW["weekly"]
        for s, e in self.fivewin[acct]:
            if s <= t < e:
                return s, e
        return None

    def budget(self, acct, kind):
        return self.b[kind] * engine.mult(kind, self.accounts[acct]["tier"])

    def counting_from(self, acct, kind, t):
        """Start of usage counting: the window start, or an early reset."""
        w = self.window(acct, kind, t)
        if not w:
            return None
        s = w[0]
        er = self.accounts[acct]["early_reset"]
        if kind == "weekly" and er and s < er <= t:
            s = er
        return s

    def true_percent(self, acct, kind, t, device=None, since=None):
        """Uncapped truth (can exceed 100 with extra usage)."""
        s = self.counting_from(acct, kind, t)
        if s is None:
            return 0.0
        if since is not None:
            s = max(s, since)
        u = sum(units for ts, dev, a, units, _, _ in self.events
                if a == acct and s < ts <= t and (device is None or dev == device))
        return 100.0 * u / self.budget(acct, kind)

    def shown_percent(self, acct, kind, t):
        """What /usage shows: capped at 100."""
        return min(self.true_percent(acct, kind, t), 100.0)

    def limit_hit_at(self, acct, kind="weekly"):
        """When the account first reached 100% in its current counting period."""
        s = self.counting_from(acct, kind, self.end)
        tot, b = 0.0, self.budget(acct, kind)
        for ts, _, a, units, _, _ in self.events:
            if a == acct and s < ts <= self.end:
                tot += units
                if tot >= b:
                    return ts
        return None

    def _make_readings(self):
        for acct, t, kinds, err in self.typed:
            for k in kinds:
                w = self.window(acct, k, t)
                if w:
                    shown = float(round(self.shown_percent(acct, k, t)))
                    resets = w[1] + timedelta(minutes=self.rng.randint(-err, err)) if err else w[1]
                    self.readings.append(engine.Reading(acct, k, t, shown, resets, True))
        for ts, dev, acct, _, tracked, terminal in self.events:
            if tracked and terminal:
                at = ts + timedelta(seconds=30)
                for k in engine.WINDOW:
                    w = self.window(acct, k, at)
                    if w:
                        self.readings.append(engine.Reading(acct, k, at, round(self.shown_percent(acct, k, at), 1), w[1], False))

    # --------------------------------------------------------------- outputs
    def engine_inputs(self, typo=None):
        accounts = {aid: engine.Account(aid, reported_tier=a["tier"] if a["reported"] else None)
                    for aid, a in self.accounts.items()}
        events = [engine.Event(dev, acct, ts, units) for ts, dev, acct, units, tracked, _ in self.events if tracked]
        readings = list(self.readings)
        if typo:
            readings.append(typo)
        return accounts, events, readings

    def compute(self, **kw):
        accounts, events, readings = self.engine_inputs(**kw)
        return engine.compute(self.end, accounts, events, readings)
