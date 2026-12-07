"""Automatic weekly / 5-hour readings from the Claude desktop app.

The desktop app samples the signed-in account's plan usage about every 15
minutes while it runs and keeps the samples in `plan-usage-history.json` in
its data folder:

    {"version": 2, "samples": [{"t": <ms>, "org": "<organization id>",
                                "u": {"fh": <5-hour %>, "sd": <weekly %>}}, ...]}

There is no login data in that file. Each organization is mapped to an
account through the app's session folders (claude-code-sessions/<account>/
<org>/); an organization not found there is credited to the desktop account
signed in at that time (state/account_log.jsonl), when the log covers it.

The shipper calls ship() every run (every minute); only samples newer than
the last one sent go out. The server works out each sample's window (reset
time) - the file has the % only.
"""

import glob
import json
import os
import urllib.error
from datetime import datetime, timezone

FILE = "plan-usage-history.json"
BATCH = 500


def _candidates():
    # one list for the whole agent (statusline.desktop_candidates): where the
    # app keeps its data moves with app updates
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    from statusline import desktop_candidates
    return desktop_candidates()


def app_dir():
    """The desktop data folder holding the newest history file, or None.
    (The Microsoft Store app shows one folder under two paths; a scheduled
    task sees only the real one, so every location is tried.)"""
    found = [d for d in _candidates() if os.path.isfile(os.path.join(d, FILE))]
    if not found:
        return None
    return max(found, key=lambda d: os.path.getmtime(os.path.join(d, FILE)))


def org_accounts(d):
    """{organization id: set of account ids} from the app's session folders."""
    out = {}
    root = os.path.join(d, "claude-code-sessions")
    try:
        accts = os.listdir(root)
    except OSError:
        return out
    for a in accts:
        ap = os.path.join(root, a)
        if not os.path.isdir(ap):
            continue
        for org in os.listdir(ap):
            if os.path.isdir(os.path.join(ap, org)):
                out.setdefault(org, set()).add(a)
    return out


def org_activity(d):
    """{organization id: {account id: [(created ms, last active ms), ...]}}
    from the app's session files (only their two times are read)."""
    out = {}
    root = os.path.join(d, "claude-code-sessions")
    for f in glob.glob(os.path.join(root, "*", "*", "*.json")):
        org_dir = os.path.dirname(f)
        acct, org = os.path.basename(os.path.dirname(org_dir)), os.path.basename(org_dir)
        try:
            with open(f, encoding="utf-8") as fh:
                j = json.load(fh) or {}
            a, b = int(j.get("createdAt") or 0), int(j.get("lastActivityAt") or j.get("createdAt") or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if a and b >= a:
            out.setdefault(org, {}).setdefault(acct, []).append((a, b))
    return out


# a session's own times, widened a little: the app samples the % about every
# 15 minutes, so a sample just before or after a session belongs to it too
ACTIVE_MARGIN = 30 * 60 * 1000


def _active_at(spans, ms):
    """The one account with a desktop session going at ms, or None."""
    hits = [a for a, ss in spans.items() if any(x - ACTIVE_MARGIN <= ms <= y + ACTIVE_MARGIN for x, y in ss)]
    return hits[0] if len(hits) == 1 else None


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (ms % 1000)


def _desktop_at(history, ts):
    """The desktop account signed in at ISO time ts - only when the log
    actually covers that time (never a guess for older samples)."""
    pick = None
    for h in history:
        if h.get("src") != "desktop":
            continue
        if (h.get("at") or "") <= ts:
            pick = h
        else:
            break
    return pick["id"] if pick else None


def samples(history=(), since_ms=0, d=None, why=None):
    """[{ms, t, account_id, five_hour, seven_day}] newer than since_ms,
    oldest first. Samples whose account can't be told are skipped (counted
    in `why` by reason, when given)."""
    d = d or app_dir()
    if not d:
        return []
    try:
        with open(os.path.join(d, FILE), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    orgs = org_accounts(d)
    mapped = set().union(*orgs.values()) if orgs else set()
    activity = None
    out = []
    why = why if why is not None else {}
    for s in data.get("samples") or []:
        try:
            ms, org, u = int(s["t"]), s.get("org"), s.get("u") or {}
        except (KeyError, TypeError, ValueError):
            continue
        if ms <= since_ms or not isinstance(u, dict):
            continue
        fh_, sd = u.get("fh"), u.get("sd")
        if not isinstance(fh_, (int, float)) and not isinstance(sd, (int, float)):
            why["no_numbers"] = why.get("no_numbers", 0) + 1
            continue
        t = _iso(ms)
        cands = orgs.get(org) or set()
        if len(cands) == 1:
            acct = next(iter(cands))
            # (3.3.18) the desktop app was signed in to ANOTHER account then, one with no organization on file yet
            # (its first session there): they share this organization and the sample is that account's (Alan,
            # 2026-12-04: zinc's 60% filed under indigo, the only account on file for the shared org)
            at = _desktop_at(history, t)
            if at and at != acct and at not in mapped:
                acct = at
        else:
            # several accounts share the org: the one signed in then; an org
            # not on file: the account signed in then, unless that account is
            # known to belong to another org
            at = _desktop_at(history, t)
            acct = at if (at and (at in cands if cands else at not in mapped)) else None
            if not acct and len(cands) > 1:
                # the log doesn't reach back that far (Aston, 2026-10-28: 77 entries
                # from before the install, his org filed under two accounts): the
                # account whose desktop session was going then
                if activity is None:
                    activity = org_activity(d)
                acct = _active_at({a: v for a, v in (activity.get(org) or {}).items() if a in cands}, ms)
        if not acct:
            reason = "shared_org" if len(cands) > 1 else "unknown_org"
            why[reason] = why.get(reason, 0) + 1
            continue
        out.append({"ms": ms, "t": t, "account_id": acct,
                    "five_hour": float(fh_) if isinstance(fh_, (int, float)) else None,
                    "seven_day": float(sd) if isinstance(sd, (int, float)) else None})
    out.sort(key=lambda x: x["ms"])
    return out


def tray_opened():
    """When someone last opened the desktop app's tray icon (ms), or None.
    The app fetches the account's % every 15 minutes only for a day after
    that ("background poll paused: tray not opened recently" in its log), so
    this says whether the record can update at all. Only this one value is
    taken from the app's config.json; nothing else in it is read or kept."""
    best = None
    for d in _candidates():
        try:
            with open(os.path.join(d, "config.json"), encoding="utf-8") as fh:
                v = (json.load(fh) or {}).get("planUsageLastTrayOpenAt")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(v, (int, float)) and v > 0 and (best is None or v > best):
            best = int(v)
    return best


def status(conn=None, meta_get=None, history=()):
    """What the agent sees of the desktop app's usage record, for the admin
    (agent 3.3.2+, sent with every report): no usage content, only whether
    the file is there, how fresh it is, and whether its entries map to an
    account. Never raises."""
    try:
        found = [d for d in _candidates() if os.path.isfile(os.path.join(d, FILE))]
        app = any(os.path.isfile(os.path.join(d, "config.json")) for d in _candidates())
        out = {"app": app, "file": bool(found), "copies": len(found)}
        tray = tray_opened()
        if tray:
            out["tray_open"] = _iso(tray)
        if found:
            d = max(found, key=lambda x: os.path.getmtime(os.path.join(x, FILE)))
            path = os.path.join(d, FILE)
            out["where"] = ("claude-data" if "Claude-Data" in d else "store app" if "Packages" in d
                            else "mac" if "Library" in d else "roaming" if d.rstrip("/\\").endswith("Claude")
                            else "found by search: " + os.path.basename(os.path.dirname(d)) + "/" + os.path.basename(d))
            out["changed"] = _iso(int(os.path.getmtime(path) * 1000))
            with open(path, encoding="utf-8") as fh:
                ss = (json.load(fh) or {}).get("samples") or []
            out["entries"] = len(ss)
            # how often the app writes it: entries per day over the last 7 days
            now_ms = int(__import__("time").time() * 1000)
            per_day = [0] * 7
            for s in ss:
                age = (now_ms - int(s.get("t") or 0)) // 86400000
                if 0 <= age < 7:
                    per_day[int(age)] += 1
            out["per_day"] = per_day                    # [today, yesterday, ...]
            # the desktop app's built-in Claude Code version (newest folder)
            try:
                vers = [v for v in os.listdir(os.path.join(d, "claude-code")) if v[:1].isdigit()]
                out["code_version"] = max(vers, key=lambda v: [int(x) if x.isdigit() else 0 for x in v.split(".")])
            except (OSError, ValueError):
                pass
            if ss:
                last = max(ss, key=lambda s: int(s.get("t") or 0))
                out["latest"] = _iso(int(last["t"]))
                orgs = org_accounts(d)
                out["latest_org_known"] = bool(orgs.get(last.get("org")))
                out["orgs"] = len({s.get("org") for s in ss})
                out["orgs_known"] = sum(1 for o in {s.get("org") for s in ss} if orgs.get(o))
        if conn is not None and meta_get:
            ms = int(meta_get(conn, "plan_usage_ms", "0") or 0)
            out["sent_upto"] = _iso(ms) if ms else None
            out["last_result"] = meta_get(conn, "plan_usage_result")
            try:
                out["skipped"] = json.loads(meta_get(conn, "plan_usage_skipped") or "null")
            except ValueError:
                pass
        return out
    except Exception as exc:
        return {"error": str(exc)[:200]}


def ship(conn, url, token, device_id, label, pf, post, meta_get, meta_set, history=()):
    res = _ship(conn, url, token, device_id, label, pf, post, meta_get, meta_set, history)
    if res:
        meta_set(conn, "plan_usage_result", "%s %s" % (_iso(int(__import__("time").time() * 1000))[:19] + "Z", res))
    return res


def _ship(conn, url, token, device_id, label, pf, post, meta_get, meta_set, history=()):
    """Send the samples not sent yet. Returns a short status line, or None
    when there was nothing to do. Never raises: a server without the
    endpoint (older) or a network error just leaves them for the next run."""
    last = int(meta_get(conn, "plan_usage_ms", "0") or 0)
    why = {}
    ss = samples(history, last, why=why)
    # entries newer than the last one sent that can't be matched to an account,
    # by reason - so the admin sees why they don't reach the server
    if json.dumps(why or None, sort_keys=True) != (meta_get(conn, "plan_usage_skipped") or "null"):
        meta_set(conn, "plan_usage_skipped", json.dumps(why or None, sort_keys=True))
    if not ss:
        return None
    sent = 0
    for i in range(0, len(ss), BATCH):
        part = ss[i:i + BATCH]
        try:
            post(url.rstrip("/") + "/ingest/plan-usage",
                 {"device_id": device_id, "label": label, "platform": pf,
                  "samples": [{k: s[k] for k in ("t", "account_id", "five_hour", "seven_day")} for s in part]},
                 token)
        except urllib.error.HTTPError as exc:
            return "plan use: server refused (%s) - kept for later" % exc.code
        except Exception as exc:                       # network: try again next run
            return "plan use: not sent (%s)" % exc
        meta_set(conn, "plan_usage_ms", str(part[-1]["ms"]))
        sent += len(part)
    last = ss[-1]
    return "plan use: %d sample(s), latest weekly %s%% / 5-hour %s%%" % (
        sent, "?" if last["seven_day"] is None else "%g" % last["seven_day"],
        "?" if last["five_hour"] is None else "%g" % last["five_hour"])
