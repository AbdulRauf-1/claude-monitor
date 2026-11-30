"""Claude Code's own "limit reached" notices, as exact readings.

When an account hits a limit, Claude Code writes a notice into the laptop's
transcript instead of a reply (an assistant message with model <synthetic>,
error "rate_limit"), e.g.

    You've hit your weekly limit · resets Jul 27, 12pm (Asia/Karachi)
    You've hit your session limit · resets 3pm (Asia/Karachi)
    Claude AI usage limit reached|1753178400            (older Claude Code)

That says two things exactly: the limit is at 100% now, and when it resets.
Agent 3.3.16+ sends the notice's text with the message (2026-11-04, the
admin: "if any Claude reached 100%, show the limit is 100, not 99"); the
server turns each into a reading at 100% with that reset - which also pins an
account's weekly reset to the hour (claude-denim's was only a range).

Pure: no database here; the caller stores what reading() returns.
"""

import re
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:                                   # Python 3.8
    ZoneInfo = None

# where the system has no time-zone database (Windows without tzdata):
# the zones seen in the fleet, with their fixed offsets (no summer time)
FIXED = {"Asia/Karachi": 5, "UTC": 0, "Etc/UTC": 0, "Asia/Dubai": 4, "Asia/Kolkata": 5.5, "Europe/London": 0}
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
RESETS = re.compile(r"resets\s+(?:(?P<mon>[A-Za-z]{3})[a-z]*\s+(?P<day>\d{1,2}),?\s+)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)?"
                    r"(?:\s*\((?P<tz>[A-Za-z_/+-]+)\))?", re.I)


def _zone(name):
    if not name:
        return timezone.utc
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    off = FIXED.get(name)
    return timezone(timedelta(hours=off)) if off is not None else None


def kind_of(text):
    """'weekly' (all models), '5h', 'weekly_model' (an Opus / Sonnet limit) or None."""
    t = (text or "").lower()
    if "usage limit reached|" in t:
        return "5h"
    if "limit" not in t or not ("hit your" in t or "limit reached" in t):
        return None
    if re.search(r"\b(opus|sonnet|haiku|fable|mythos)\b", t):
        return "weekly_model"
    if "week" in t:
        return "weekly"
    if "session" in t or "5-hour" in t or "5 hour" in t or "five" in t:
        return "5h"
    return None


def resets_at(text, at):
    """The reset time a notice names (UTC), or None. at: when it was written."""
    m = re.search(r"usage limit reached\|(\d{9,11})", text or "", re.I)
    if m:
        return datetime.fromtimestamp(int(m.group(1)), timezone.utc)
    m = RESETS.search(text or "")
    if not m:
        return None
    tz = _zone(m.group("tz"))
    if tz is None:
        return None
    h, mi = int(m.group("h")), int(m.group("m") or 0)
    ap = (m.group("ap") or "").lower()
    if ap == "pm" and h != 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    local = at.astimezone(tz)
    if m.group("mon"):
        mon = MONTHS.get(m.group("mon")[:3].lower())
        if not mon:
            return None
        try:
            cand = local.replace(month=mon, day=int(m.group("day")), hour=h, minute=mi, second=0, microsecond=0)
        except ValueError:
            return None
        if cand < local - timedelta(days=2):                 # "resets Jan 2" written in late December
            cand = cand.replace(year=cand.year + 1)
    else:
        cand = local.replace(hour=h, minute=mi, second=0, microsecond=0)
        if cand <= local:
            cand += timedelta(days=1)
    return cand.astimezone(timezone.utc)


def reading(text, at):
    """-> {kind, label, resets_at} for a notice that says a limit is reached, or None.
    label is what limit_snapshots expects (db.classify turns it into the kind)."""
    k = kind_of(text)
    if k is None:
        return None
    r = resets_at(text, at)
    if r is None or r <= at or r - at > (timedelta(hours=5, minutes=5) if k == "5h" else timedelta(days=7, minutes=5)):
        return None                       # not a reset that window can have: don't guess
    label = {"weekly": "Weekly - all models", "5h": "5-hour limit", "weekly_model": "Weekly - model limit"}[k]
    if k == "weekly_model":
        # which model's limit (2026-11-13: the weekly Fable limit is read as "Weekly · Fable")
        m = re.search(r"\b(opus|sonnet|haiku|fable|mythos)\b", (text or "").lower())
        if m:
            label = "Weekly · " + m.group(1).capitalize()
    return {"kind": k, "label": label, "resets_at": r}
