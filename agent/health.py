"""Keep the agent running, and say why when it wasn't (agent 3.3.9).

soren's laptop, 2026-10-26: the agent stopped on Friday and stayed silent for
three days while the laptop was on and Claude in use - with nothing on the
server saying why. A stopped agent can't report its own problem, so:

* every run notes when it started and finished (state/run.json); the next run
  reports whether the previous one finished, crashed or was cut off;
* the scheduled task's own state (missing, disabled, last result) goes with
  the report, so the admin sees the cause;
* Claude Code runs our Stop hook after every reply - in the desktop app too.
  When the agent hasn't run for STALE seconds, the hook repairs the agent's
  own scheduled task if it is missing or disabled, and starts a run in the
  background. Whenever Claude is used, the agent comes back by itself.

Only the agent's own task ("Claude usage shipper") is ever touched.
Never raises.
"""

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE_DIR = os.path.join(ROOT, "state")
RUN = os.path.join(STATE_DIR, "run.json")
REVIVE = os.path.join(STATE_DIR, "revive.json")
TASK_CACHE = os.path.join(STATE_DIR, "task.json")
TASK = "Claude usage shipper"
STALE = 15 * 60            # no run for this long while Claude is used: start one
REVIVE_EVERY = 15 * 60     # at most one rescue this often
TASK_EVERY = 10 * 60       # the task's state is read at most this often
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
DETACHED = 0x00000008 if sys.platform == "win32" else 0


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh) or {}
    except (OSError, ValueError):
        return {}


def _save(path, data):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None


# ------------------------------------------------------------------ runs

def begin(now=None):
    """Note this run's start; returns how the previous run ended."""
    now = time.time() if now is None else now
    prev = _load(RUN)
    outcome = None
    if prev.get("started"):
        if (prev.get("finished") or 0) >= prev["started"]:
            outcome = "error" if prev.get("error") else "ok"
        else:
            outcome = "unfinished"          # crashed, cut off by the watchdog, or the PC went down
    info = {"outcome": outcome, "at": _iso(prev.get("started")), "error": prev.get("error"),
            "started_by": prev.get("started_by")}
    _save(RUN, {"started": now, "pid": os.getpid(), "started_by": os.environ.get("CUM_STARTED_BY") or "task",
                "previous": info, "finished": prev.get("finished")})
    return info


def end(error=None, now=None):
    d = _load(RUN)
    d.update(finished=time.time() if now is None else now, error=(str(error)[:300] if error else None))
    _save(RUN, d)


def last_alive():
    """When the agent last ran (finished, or started), seconds since epoch; 0 if
    never. Before this version's first run there is no run.json yet: the run
    log (written by every run of older versions too) says it instead."""
    d = _load(RUN)
    t = max(d.get("finished") or 0, d.get("started") or 0)
    try:
        t = max(t, os.path.getmtime(os.path.join(STATE_DIR, "runs.log")))
    except OSError:
        pass
    return t


# ------------------------------------------------------------------ the scheduled task

def task_status(force=False, now=None):
    """The agent's scheduled task as Windows sees it: {"state": Ready | Running
    | Disabled | missing, "last_result": int, "last_run": iso, "battery_blocked":
    bool}, or None off Windows / in tests. Read at most every TASK_EVERY."""
    if sys.platform != "win32" or os.environ.get("CUM_NO_TASKCHECK") == "1":
        return None
    now = time.time() if now is None else now
    c = _load(TASK_CACHE)
    if not force and c.get("at") and now - c["at"] < TASK_EVERY:
        return c.get("status")
    q = TASK.replace("'", "''")
    ps = ("$t = Get-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue; "
          "if (-not $t) { 'missing' } else { $i = $t | Get-ScheduledTaskInfo; "
          "'{0}|{1}|{2}|{3}' -f $t.State, $i.LastTaskResult, "
          "$(if ($i.LastRunTime) { $i.LastRunTime.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') } else { '' }), "
          "$t.Settings.DisallowStartIfOnBatteries }" % q)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, timeout=60, creationflags=NO_WINDOW)
        status = parse_task(r.stdout)
    except Exception as exc:
        status = {"state": "unknown", "error": str(exc)[:120]}
    _save(TASK_CACHE, {"at": now, "status": status})
    return status


def parse_task(out):
    out = (out or "").strip().splitlines()[-1:] or [""]
    line = out[0].strip()
    if line == "missing":
        return {"state": "missing"}
    parts = line.split("|")
    if len(parts) != 4:
        return {"state": "unknown"}
    try:
        res = int(parts[1])
    except ValueError:
        res = None
    return {"state": parts[0], "last_result": res, "last_run": parts[2] or None,
            "battery_blocked": parts[3].strip().lower() == "true"}


def _python():
    """pythonw next to the running Python (no window), else this Python."""
    d = os.path.dirname(sys.executable)
    w = os.path.join(d, "pythonw.exe")
    return w if sys.platform == "win32" and os.path.exists(w) else sys.executable


def repair_task():
    """Re-create the agent's task if it is missing, enable it if disabled.
    Only that task; never in tests (CUM_NO_RESCHEDULE). -> what was done, or None."""
    if sys.platform != "win32" or os.environ.get("CUM_NO_RESCHEDULE") == "1":
        return None
    st = task_status(force=True) or {}
    shipper = os.path.join(HERE, "shipper.py")
    try:
        if st.get("state") == "missing":
            tr = subprocess.list2cmdline([_python(), shipper, "--once"])
            r = subprocess.run(["schtasks", "/Create", "/F", "/TN", TASK, "/SC", "MINUTE", "/MO", "1", "/TR", tr],
                               capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
            if r.returncode != 0:
                return "couldn't re-create the task: " + (r.stderr or r.stdout).strip()[:120]
            sys.path.insert(0, HERE)
            import schedule
            schedule._windows(TASK)
            return "task re-created"
        if st.get("state") == "Disabled":
            r = subprocess.run(["schtasks", "/Change", "/TN", TASK, "/ENABLE"], capture_output=True, text=True,
                               timeout=60, creationflags=NO_WINDOW)
            return "task enabled" if r.returncode == 0 else "couldn't enable the task"
    except Exception as exc:
        return "task repair failed: %s" % str(exc)[:120]
    return None


# ------------------------------------------------------------------ the rescue (from the Stop hook)

def revive(now=None, start=None):
    """Called after every Claude reply. If the agent hasn't run for STALE
    seconds: repair its task, start a run in the background. Returns what
    it did, or None (nothing needed)."""
    if os.environ.get("CUM_NO_REVIVE") == "1":
        return None
    now = time.time() if now is None else now
    if now - last_alive() < STALE:
        return None
    r = _load(REVIVE)
    if now - (r.get("at") or 0) < REVIVE_EVERY:
        return None
    _save(REVIVE, {"at": now})
    fixed = repair_task()
    try:
        env = dict(os.environ, CUM_STARTED_BY="claude")
        (start or _start)([_python(), os.path.join(HERE, "shipper.py"), "--once"], env)
        did = "run started" + ("; " + fixed if fixed else "")
    except Exception as exc:
        did = "couldn't start a run: %s" % str(exc)[:120]
    _save(REVIVE, {"at": now, "did": did, "task_fix": fixed})
    return did


def _start(cmd, env):
    subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True,
                     creationflags=(DETACHED | NO_WINDOW) if sys.platform == "win32" else 0)


def report():
    """What goes with every report: how the previous run ended, who started
    this one, the last rescue, and the task's state."""
    d = _load(RUN)
    r = _load(REVIVE)
    return {"previous_run": d.get("previous"), "started_by": d.get("started_by"),
            "rescue": ({"at": _iso(r.get("at")), "did": r.get("did")} if r.get("at") else None),
            "task": task_status()}
