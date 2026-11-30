"""Keep the agent's own schedule right (agent 3.2+, settings v2 in 3.3.6).

Rather than ask everyone to reinstall, the agent fixes its own schedule once:

    Windows      the "Claude usage shipper" scheduled task repeats every minute,
                 also on battery (Windows' default skips every run on battery),
                 and a run that hangs is stopped after 10 minutes (the default,
                 72 hours, blocks every later run meanwhile)
    Mac / Linux  the crontab line marked "# claude-usage-agent" runs every minute

Done once (state/schedule.json); a failure is retried at most every 6 hours
and never stops usage from being shipped. The installer applies the same
settings right after creating the task (`schedule.py --harden NAME`).
"""

import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(os.path.dirname(HERE), "state", "schedule.json")
TASK = "Claude usage shipper"
RETRY = 6 * 3600
SETTINGS = 2          # 1: every minute; 2: + on battery, never stuck
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _load():
    try:
        with open(STATE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(st, fh)


def harden_script(task):
    """PowerShell that sets the task to: every minute, start and keep running
    on battery, start a missed run as soon as possible, stop a run after 10
    minutes, never two at once, don't stop when the user becomes active."""
    q = task.replace("'", "''")
    return ("$t = Get-ScheduledTask -TaskName '%s' -ErrorAction Stop; $tr = $t.Triggers[0]; "
            "$tr.Repetition.Interval = 'PT1M'; $s = $t.Settings; "
            "$s.DisallowStartIfOnBatteries = $false; $s.StopIfGoingOnBatteries = $false; "
            "$s.StartWhenAvailable = $true; $s.ExecutionTimeLimit = 'PT10M'; $s.MultipleInstances = 'IgnoreNew'; "
            "$s.IdleSettings.StopOnIdleEnd = $false; "
            "Set-ScheduledTask -TaskName '%s' -Trigger $tr -Settings $s -ErrorAction Stop | Out-Null; 'set'" % (q, q))


def _windows(task=TASK):
    ps = harden_script(task)
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                       text=True, timeout=60, creationflags=NO_WINDOW)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError((r.stderr or r.stdout).strip()[-200:] or "scheduled task not found")
    return r.stdout.strip()


def every_minute_line(line):
    """The agent's crontab line with its schedule set to every minute; any
    other line unchanged."""
    if line.rstrip().endswith("# claude-usage-agent") and not line.startswith("* * * * * "):
        return re.sub(r"^\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+", "* * * * * ", line)
    return line


def _cron():
    cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
    if cur.returncode != 0:
        raise RuntimeError("no crontab")
    lines = [every_minute_line(l) for l in cur.stdout.splitlines()]
    changed = lines != cur.stdout.splitlines()
    if not any(l.rstrip().endswith("# claude-usage-agent") for l in lines):
        raise RuntimeError("cron line not found")
    if changed:
        subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, check=True, timeout=30)
        return "changed"
    return "already"


def ensure_every_minute():
    """Returns a short status, or None when there is nothing to do."""
    if os.environ.get("CUM_NO_RESCHEDULE") == "1":           # tests
        return None
    st = _load()
    if st.get("every_minute") and (st.get("settings") or 1) >= SETTINGS:
        return None
    if st.get("tried_at") and time.time() - st["tried_at"] < RETRY:
        return None
    try:
        res = _windows() if sys.platform == "win32" else _cron()
        _save({"every_minute": True, "settings": SETTINGS, "result": res, "at": time.time()})
        return "schedule: every minute, also on battery (%s)" % res
    except Exception as exc:
        _save(dict(st, tried_at=time.time(), error=str(exc)[:200]))
        return "schedule: unchanged (%s)" % str(exc)[:80]


if __name__ == "__main__":
    # the installer: python schedule.py --harden "Claude usage shipper"
    if len(sys.argv) == 3 and sys.argv[1] == "--harden":
        try:
            print(_windows(sys.argv[2]))
            _save({"every_minute": True, "settings": SETTINGS, "result": "installer", "at": time.time()})
        except Exception as exc:
            print("failed: %s" % exc)
            sys.exit(1)
