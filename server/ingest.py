"""What laptops send is checked before it is stored (2026-11-20, the security
review).

Every laptop reports with one shared token, so a report is only as honest as
the laptop that sends it. This module makes sure a report can never be more
than data: every field has the type, size and range the agent really sends;
anything else is dropped (a field) or refused (an event / the request). So a
report can't put markup or a 5 MB "name" into the database, can't break the
numbers for everyone with a NaN, an infinity or a negative amount, and can't
make a page fail on a value of the wrong type.

Pure functions; nothing here touches the database. Back-tested on every
stored message before it went live: nothing the agents send is rejected.
"""

import math
import re
from datetime import datetime

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
MAX_EVENTS = 5000            # an agent's batch is 500
MAX_SAMPLES = 2000
MAX_TOKENS = 10 ** 10        # per message; real ones are far below
MAX_USD = 1000.0             # per message, API-equivalent; the largest real one so far is $18.53


def text(v, n, required=False):
    """A plain string of at most n characters (control characters removed), or None."""
    if not isinstance(v, str):
        return None
    v = _CTRL.sub(" ", v).strip()[:n]
    return v if (v or not required) and v != "" else None


def number(v, lo=0.0, hi=float("inf")):
    """A finite number within [lo, hi], or None (never a bool, NaN or infinity)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v if lo <= v <= hi else None


def when(v):
    """An ISO time as the agents write it ("2026-11-20T08:04:59.186Z"), or None."""
    v = text(v, 40)
    if not v:
        return None
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return v


def plain(v, depth=4, n=300, width=30):
    """Only JSON's own plain values, bounded: strings cut, deep or wide parts dropped."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v if not isinstance(v, float) or math.isfinite(v) else None
    if isinstance(v, str):
        return _CTRL.sub(" ", v)[:n]
    if depth <= 0:
        return None
    if isinstance(v, list):
        return [plain(x, depth - 1, n, width) for x in v[:width]]
    if isinstance(v, dict):
        return {str(k)[:60]: plain(x, depth - 1, n, width) for k, x in list(v.items())[:width] if isinstance(k, str)}
    return None


def device_id(v):
    """A laptop's id: the agent's "<hostname>-<8 hex>" - any printable text up to 160."""
    return text(v, 160, required=True)


def account(v):
    """{id, email, name, plan} or None."""
    if not isinstance(v, dict):
        return None
    aid = text(v.get("id"), 100)
    if not aid:
        return None
    return {"id": aid, "email": text(v.get("email"), 200), "name": text(v.get("name"), 200), "plan": text(v.get("plan"), 80)}


_DESKTOP_BOOL = ("app", "file", "latest_org_known")
_DESKTOP_INT = ("copies", "entries", "orgs", "orgs_known")
_DESKTOP_TIME = ("tray_open", "changed", "latest", "sent_upto")
_DESKTOP_TEXT = (("where", 120), ("last_result", 300), ("code_version", 40), ("error", 200))


def desktop(v):
    """What the agent sees of the desktop app's usage record: known fields only,
    each of its own type (a list of numbers stays a list of numbers)."""
    if not isinstance(v, dict):
        return None
    out = {}
    for k in _DESKTOP_BOOL:
        if isinstance(v.get(k), bool):
            out[k] = v[k]
    for k in _DESKTOP_INT:
        x = number(v.get(k), 0, 10 ** 9)
        if x is not None:
            out[k] = int(x)
    for k in _DESKTOP_TIME:
        x = when(v.get(k))
        if x:
            out[k] = x
        elif k in v and v[k] is None:
            out[k] = None
    for k, n in _DESKTOP_TEXT:
        x = text(v.get(k), n)
        if x:
            out[k] = x
    if isinstance(v.get("per_day"), list):
        out["per_day"] = [int(number(x, 0, 10 ** 6) or 0) for x in v["per_day"][:7]]
    sk = v.get("skipped")
    if isinstance(sk, dict):
        out["skipped"] = {str(k)[:40]: int(number(x, 0, 10 ** 9) or 0) for k, x in list(sk.items())[:10] if isinstance(k, str)}
    elif "skipped" in v:
        out["skipped"] = None
    return out


def agent(v):
    """The agent's version etc. and how it is running."""
    if not isinstance(v, dict):
        return None
    out = {"version": text(v.get("version"), 20), "os": text(v.get("os"), 80), "python": text(v.get("python"), 20),
           "latest_seen": text(v.get("latest_seen"), 20), "update_available": bool(v.get("update_available")),
           "last_update_error": text(v.get("last_update_error"), 300)}
    if isinstance(v.get("health"), dict):
        out["health"] = plain(v["health"])
    return out


def capture(v):
    if not isinstance(v, dict):
        return None
    at = when(v.get("at"))
    return {"at": at, "has_rate_limits": bool(v.get("has_rate_limits")), "version": text(v.get("version"), 40)} if at else None


_EV_TEXT = (("session_id", 100), ("project", 300), ("cwd", 500), ("model", 120), ("service_tier", 40),
            ("entrypoint", 40), ("notice", 200), ("account_id", 100))
_EV_INT = ("input_tokens", "cache_write", "cache_read", "output_tokens", "thinking_tokens", "raw_total")


def event(e):
    """One message's usage, or None when it isn't one (wrong types, a time that
    isn't a time, an amount that is negative, not finite or absurd)."""
    if not isinstance(e, dict):
        return None
    msg_id, ts = text(e.get("msg_id"), 200), when(e.get("ts"))
    if not msg_id or not ts:
        return None
    out = {"msg_id": msg_id, "ts": ts}
    for k, n in _EV_TEXT:
        out[k] = text(e.get(k), n)
    for k in _EV_INT:
        v = e.get(k, 0)
        v = 0 if v is None else number(v, 0, MAX_TOKENS)
        if v is None:
            return None
        out[k] = int(v)
    for k, hi in (("weighted", MAX_TOKENS * 100.0), ("usd", MAX_USD)):
        v = e.get(k, 0.0)
        v = 0.0 if v is None else number(v, 0.0, hi)
        if v is None:
            return None
        out[k] = v
    out["acct_src"] = e.get("acct_src") if e.get("acct_src") in ("session", "log", "guess") else None
    # (v4.67) only the folder's name, never its path (user names, client folders): agents before 3.3.18 sent it
    if out.get("cwd"):
        out["cwd"] = folder_name(out["cwd"])
        out["project"] = out["cwd"]
    elif out.get("project"):
        out["project"] = folder_name(out["project"], encoded=True)
    return out


def folder_name(path, encoded=False):
    """"C:\\Users\\alan\\Clients\\Acme" -> "Acme"; a Claude Code folder name ("C--Users-alan-Clients-Acme") -> "Acme"."""
    name = (path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if encoded:
        name = name.rsplit("-", 1)[-1]
    return name[:120] or None


def events(v):
    """(clean events, how many were refused)."""
    if not isinstance(v, list):
        return [], 0
    out = [event(e) for e in v[:MAX_EVENTS]]
    good = [e for e in out if e]
    return good, len(v) - len(good)


def usage(p):
    """A /ingest/usage request, cleaned; None when it has no usable laptop id."""
    if not isinstance(p, dict):
        return None
    dev = device_id(p.get("device_id"))
    if not dev:
        return None
    evs, refused = events(p.get("events") or [])
    others = [a for a in (account(x) for x in (p.get("accounts") or [])[:50] if isinstance(p.get("accounts"), list)) if a] \
        if isinstance(p.get("accounts"), list) else []
    return {"device_id": dev, "label": text(p.get("label"), 120), "platform": text(p.get("platform"), 120),
            "setup": p.get("setup") is True, "account": account(p.get("account")), "accounts": others,
            "capture": capture(p.get("capture")), "agent": agent(p.get("agent")), "desktop": desktop(p.get("desktop")),
            "events": evs, "refused": refused}


def plan_usage(p):
    """A /ingest/plan-usage request, cleaned (or None)."""
    if not isinstance(p, dict):
        return None
    dev = device_id(p.get("device_id"))
    if not dev:
        return None
    out = []
    for s in (p.get("samples") or [])[:MAX_SAMPLES] if isinstance(p.get("samples"), list) else []:
        if not isinstance(s, dict):
            continue
        t, aid = when(s.get("t")), text(s.get("account_id"), 100)
        fh, sd = number(s.get("five_hour"), 0, 1000), number(s.get("seven_day"), 0, 1000)
        if t and aid and (fh is not None or sd is not None):
            out.append({"t": t, "account_id": aid, "five_hour": fh, "seven_day": sd})
    return {"device_id": dev, "label": text(p.get("label"), 120), "platform": text(p.get("platform"), 120), "samples": out}


def limits(p):
    """A /ingest/limits request, cleaned (or None)."""
    if not isinstance(p, dict):
        return None
    dev = device_id(p.get("device_id"))
    if not dev:
        return None
    wins = []
    for w in (p.get("windows") or [])[:10] if isinstance(p.get("windows"), list) else []:
        if not isinstance(w, dict):
            continue
        label, pct = text(w.get("label"), 80), number(w.get("percentUsed"), 0, 1000)
        if label and pct is not None:
            wins.append({"label": label, "percentUsed": pct, "resetsAt": when(w.get("resetsAt"))})
    return {"device_id": dev, "label": text(p.get("label"), 120), "platform": text(p.get("platform"), 120),
            "account": account(p.get("account")), "captured_at": when(p.get("captured_at")), "plan": text(p.get("plan"), 80),
            "windows": wins}
