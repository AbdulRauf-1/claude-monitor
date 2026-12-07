r"""Agent updates: check, then install by itself (agent 3.2+).

Every 5 minutes the shipper calls check(): it asks the server for the
latest version. If it's newer, the shipper installs it right away with
auto_update() (unless config.json says "auto_update": false - then it only
shows one notification per version, as before 3.2), and a notification
says "updated to X". At most 3 tries per version; then it notifies once that
it couldn't, and keeps running the version it has.

A person can still update by hand (Update.cmd / update.sh in the agent
folder, which run `python agent/updater.py update`):

    download the package with the ingest token
    -> check its size and SHA-256 against the manifest
    -> unpack to state/update-<version>/
    -> test that the new code imports and reports the expected version
    -> move the current files to state/backup-<old version>/, move the new ones in
    -> refresh the Claude Code status line and hook (setup_statusline install)
    -> run the new agent once (--version) to prove it works
    on any failure: put the old files back, keep config.json and state/ untouched

    python agent/updater.py check      # ask the server now
    python agent/updater.py update     # install the latest version now
    python agent/updater.py status     # what's installed / available
"""

import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime, timezone

if os.environ.get("CUM_UPDATER_ROOT"):
    # running as the temporary copy made by _relaunch_outside_agent_dir()
    ROOT = os.environ["CUM_UPDATER_ROOT"]
    HERE = os.path.join(ROOT, "agent")
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    ROOT = os.path.dirname(HERE)
STATE_DIR = os.path.join(ROOT, "state")
UPDATE_STATE = os.path.join(STATE_DIR, "update.json")
LOCK = os.path.join(STATE_DIR, "update.lock")
AUTO_TRIES = 3
# (2026-12-03) after AUTO_TRIES failures, try the same version again a day later: a laptop that
# failed on a bad network day still catches up when it is next on (before: never again)
AUTO_RETRY_AFTER = 24 * 3600
# child steps never open a console window (the scheduled run has none)
NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
PACKAGE_DIR = "claude-usage-agent/"          # top folder inside the zip

# What an update replaces. Everything else - config.json, state/ - stays.
MANAGED = ["agent", os.path.join("server", "pricing.py"), "README.txt",
           "install-windows.ps1", "install-mac-linux.sh", "Update.cmd", "update.sh"]

sys.path.insert(0, HERE)
from version import VERSION  # noqa: E402


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def newer(a, b):
    """Is version a newer than version b?"""
    return _vtuple(a) > _vtuple(b)


def _load_state():
    try:
        with open(UPDATE_STATE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = UPDATE_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, indent=2)
    os.replace(tmp, UPDATE_STATE)


def _get(url, token, timeout=30, limit=8 * 1024 * 1024):
    req = urllib.request.Request(url)
    if token:
        req.add_header("X-Api-Key", token)
    try:
        import tls                              # Let's Encrypt's roots carried along (agent 3.3.13+)
        opener = tls.urlopen
    except ImportError:
        opener = lambda r, timeout: urllib.request.urlopen(r, timeout=timeout)
    with opener(req, timeout=timeout) as resp:
        data = resp.read(limit + 1)                 # (3.3.18) never more than the caller expects
    if len(data) > limit:
        raise ValueError("answer from %s is bigger than %d bytes" % (url.split("?")[0], limit))
    return data


def fetch_manifest(server, token, timeout=15):
    return json.loads(_get(server.rstrip("/") + "/ingest/agent/manifest", token, timeout).decode("utf-8"))


def agent_info():
    """Reported with every ingest, so the app can list who needs to update."""
    st = _load_state()
    latest = (st.get("latest") or {}).get("version")
    return {
        "version": VERSION,
        "os": platform.platform(terse=True),
        "python": platform.python_version(),
        "latest_seen": latest,
        "update_available": bool(latest and newer(latest, VERSION)),
        "last_update_error": st.get("last_error"),
    }


# --------------------------------------------------------------------------
# notification
# --------------------------------------------------------------------------

def notify(title, body):
    """Desktop notifications are OFF (agent 3.3.8): the monitor runs silently
    and people never see it - no pop-ups for updates or anything else (the
    user, 2026-10-21). CUM_NOTIFY=1 turns them back on."""
    if os.environ.get("CUM_NOTIFY") != "1":
        return
    if os.environ.get("CUM_NOTIFY_LOG"):                # tests: record instead of showing
        with open(os.environ["CUM_NOTIFY_LOG"], "a", encoding="utf-8") as fh:
            fh.write(title + "\n")
        return
    if os.environ.get("CUM_NO_NOTIFY") == "1":         # tests
        return
    try:
        if sys.platform == "win32":
            ps = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
                "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
                "$x = $t.GetElementsByTagName('text'); $x.Item(0).AppendChild($t.CreateTextNode($env:CUM_T)) > $null;"
                "$x.Item(1).AppendChild($t.CreateTextNode($env:CUM_B)) > $null;"
                "$n = [Windows.UI.Notifications.ToastNotification]::new($t);"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
                "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($n)"
            )
            env = dict(os.environ, CUM_T=title, CUM_B=body)
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env, **NO_WINDOW,
                           timeout=20, capture_output=True)   # NO_WINDOW: no console window
        elif sys.platform == "darwin":
            subprocess.run(["osascript", "-e", 'display notification "%s" with title "%s"'
                            % (body.replace('"', "'"), title.replace('"', "'"))], timeout=20, capture_output=True)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", title, body], timeout=20, capture_output=True)
    except Exception:
        pass


def check(server, token, quiet=True, auto=False):
    """Ask the server for the latest version; notify once per new version.
    Never raises: a failed check must not stop usage from being shipped."""
    st = _load_state()
    try:
        m = fetch_manifest(server, token)
    except Exception as exc:
        st["last_check_error"] = str(exc)[:200]
        st["checked_at"] = _now()
        _save_state(st)
        return None
    st.update(latest=m, checked_at=_now(), last_check_error=None)
    if auto and newer(m.get("version"), VERSION):
        if not quiet:
            print("update  : %s available (you have %s) - installing it" % (m["version"], VERSION))
    elif newer(m.get("version"), VERSION) and st.get("notified_version") != m.get("version"):
        how = "double-click Update.cmd in the agent folder" if sys.platform == "win32" else "run: sh update.sh (in the agent folder)"
        notify("Claude usage monitor %s is available" % m["version"],
               "You have %s. To update, %s." % (VERSION, how))
        st["notified_version"] = m["version"]
        if not quiet:
            print("update  : %s available (you have %s) - %s" % (m["version"], VERSION, how))
    _save_state(st)
    return m


def auto_update(out=print):
    """Install a newer version found by check(), now, and wait for it.
    Returns a short status or None. Never raises."""
    st = _load_state()
    latest = (st.get("latest") or {}).get("version")
    if not newer(latest, VERSION):
        return None
    a = st.get("auto") or {}
    if a.get("version") != latest:
        a = {"version": latest, "tries": 0}
    if a["tries"] >= AUTO_TRIES:
        try:
            last = datetime.strptime(a.get("at") or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            waited = (datetime.now(timezone.utc) - last).total_seconds()
        except ValueError:
            waited = AUTO_RETRY_AFTER
        if waited < AUTO_RETRY_AFTER:
            return "update  : %s could not be installed (%d tries); still on %s" % (latest, a["tries"], VERSION)
        a = {"version": latest, "tries": 0, "rounds": a.get("rounds", 1) + 1}
    a["tries"] += 1
    a["at"] = _now()
    st["auto"] = a
    _save_state(st)
    try:
        r = subprocess.run([_python(), os.path.join(HERE, "updater.py"), "update", "--auto"], cwd=ROOT,
                           capture_output=True, text=True, timeout=900, **NO_WINDOW)
        ok = r.returncode == 0
        tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    except Exception as exc:
        ok, tail = False, [str(exc)[:200]]
    if not ok and a["tries"] >= AUTO_TRIES:
        notify("Claude usage monitor couldn't update",
               "Version %s didn't install after %d tries. This laptop keeps working on %s." % (latest, a["tries"], VERSION))
    return "update  : %s %s (%s)" % ("installed" if ok else "not installed, try %d of %d" % (a["tries"], AUTO_TRIES),
                                      latest, tail[0][:120])


# --------------------------------------------------------------------------
# install
# --------------------------------------------------------------------------

def _python():
    """A console Python for child steps (pythonw has no stdout)."""
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(alt):
            return alt
    return exe


def _unpack(data, dest):
    """Extract the package's claude-usage-agent/ folder into dest, refusing
    anything that would land outside it."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = info.filename
            if not name.startswith(PACKAGE_DIR) or name.endswith("/"):
                continue
            rel = name[len(PACKAGE_DIR):]
            # (3.3.18) also no backslash or drive ("agent/\\Windows\\x", "agent/D:x"), and the result must stay inside
            if (not rel or rel.startswith(("/", "\\")) or "\\" in rel or ":" in rel
                    or ".." in rel.split("/") or "" in rel.split("/")):
                raise ValueError("unsafe path in package: %r" % name)
            inside = os.path.realpath(os.path.join(dest, *rel.split("/")))
            if not inside.startswith(os.path.realpath(dest) + os.sep):
                raise ValueError("unsafe path in package: %r" % name)
            if rel == "config.json" or rel.startswith("state/"):
                continue                                   # never replace the person's settings
            target = os.path.join(dest, *rel.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            mode = (info.external_attr >> 16) & 0o777
            if mode and os.name == "posix":
                os.chmod(target, mode)          # keep update.sh executable, config.json private


def _test_new(dest, expected):
    """The new code must import cleanly and report the expected version."""
    # (3.3.18) the folders go in as arguments, not into the code (an apostrophe in a user name broke it)
    code = ("import sys; sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2]);"
            "import version, statusline, setup_statusline, shipper;"
            "assert version.VERSION == sys.argv[3], version.VERSION; print('ok')")
    r = subprocess.run([_python(), "-c", code, os.path.join(dest, "agent"), os.path.join(dest, "server"), expected],
                       cwd=dest, capture_output=True, text=True, timeout=120, **NO_WINDOW)
    if r.returncode != 0 or "ok" not in r.stdout:
        raise RuntimeError("new version failed its self-test: %s" % (r.stderr.strip()[-400:] or r.stdout.strip()[-400:]))


def _move(src, dst, attempts=10):
    """Rename with retries: on Windows a running scheduled job can hold a file."""
    for i in range(attempts):
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst) if os.path.isfile(src) else shutil.move(src, dst)
            return
        except OSError:
            if i == attempts - 1:
                raise
            time.sleep(1.5)


def update_running():
    """An install is under way (the shipper skips its run meanwhile)."""
    try:
        return time.time() - os.path.getmtime(LOCK) < 15 * 60
    except OSError:
        return False


def update(server, token, out=print):
    """Install the latest version. Returns 0 on success (or nothing to do)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(LOCK, "w") as fh:
        fh.write(str(os.getpid()))
    try:
        return _update(server, token, out)
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass


def _update(server, token, out=print):
    st = _load_state()
    m = fetch_manifest(server, token)
    if not newer(m.get("version"), VERSION):
        out("Already up to date (%s)." % VERSION)
        return 0
    ver = m["version"]
    out("Updating %s -> %s ..." % (VERSION, ver))
    data = _get(server.rstrip("/") + "/ingest/agent/package", token, timeout=120)
    if len(data) != m.get("size") or hashlib.sha256(data).hexdigest() != m.get("sha256"):
        raise RuntimeError("downloaded package does not match the manifest (size or SHA-256)")
    import signing                              # agent 3.3.15+: only packages signed with the release key
    if not signing.verify(data, m.get("sig")):
        raise RuntimeError("the package isn't signed with the monitor's release key - not installed")

    stage = os.path.join(STATE_DIR, "update-%s" % ver)
    shutil.rmtree(stage, ignore_errors=True)
    try:
        _unpack(data, stage)
        _test_new(stage, ver)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise

    backup = os.path.join(STATE_DIR, "backup-%s" % VERSION)
    shutil.rmtree(backup, ignore_errors=True)
    moved = []
    try:
        for rel in MANAGED:
            cur, new = os.path.join(ROOT, rel), os.path.join(stage, rel)
            if not os.path.exists(new):
                continue
            if os.path.exists(cur):
                _move(cur, os.path.join(backup, rel))
                moved.append(rel)
            _move(new, cur)
        # refresh the status line / hook (paths, new hook kinds)
        subprocess.run([_python(), os.path.join(ROOT, "agent", "setup_statusline.py"), "install"],
                       cwd=ROOT, capture_output=True, timeout=120, **NO_WINDOW)
        r = subprocess.run([_python(), os.path.join(ROOT, "agent", "shipper.py"), "--version"],
                           cwd=ROOT, capture_output=True, text=True, timeout=120, **NO_WINDOW)
        if ver not in r.stdout:
            raise RuntimeError("new version did not start (exit code %s) %s"
                               % (r.returncode, (r.stderr.strip()[-400:] or r.stdout.strip()[-400:])))
    except Exception:
        out("Update failed - restoring %s." % VERSION)
        for rel in MANAGED:
            cur, old = os.path.join(ROOT, rel), os.path.join(backup, rel)
            if rel in moved and os.path.exists(old):
                if os.path.isdir(cur):
                    shutil.rmtree(cur, ignore_errors=True)
                elif os.path.exists(cur):
                    os.remove(cur)
                _move(old, cur)
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    st.update(installed_version=ver, updated_at=_now(), last_error=None, notified_version=None)
    _save_state(st)
    # keep the two most recent backups
    backups = sorted((d for d in os.listdir(STATE_DIR) if d.startswith("backup-")),
                     key=lambda d: _vtuple(d[len("backup-"):]))
    for d in backups[:-2]:
        shutil.rmtree(os.path.join(STATE_DIR, d), ignore_errors=True)
    out("Updated to %s. Your settings and history were kept." % ver)
    return 0


def _cfg():
    for p in (os.path.join(ROOT, "config.json"),):
        if os.path.exists(p):
            with open(p, encoding="utf-8-sig") as fh:
                return json.load(fh)
    return {}


def _relaunch_outside_agent_dir():
    """The update replaces agent/, so don't run from inside it: copy this
    script to a temp file and run that instead."""
    if os.environ.get("CUM_UPDATER_COPY") == "1":
        return None
    # (3.3.18) a private folder of its own, and -I: nothing planted next to it in a shared temp folder runs
    folder = tempfile.mkdtemp(prefix="cum_updater_")
    tmp = os.path.join(folder, "cum_updater.py")
    shutil.copyfile(os.path.abspath(__file__), tmp)
    env = dict(os.environ, CUM_UPDATER_COPY="1", CUM_UPDATER_ROOT=ROOT)
    try:
        return subprocess.call([_python(), "-I", tmp] + sys.argv[1:], env=env, **(NO_WINDOW if "--auto" in sys.argv else {}))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    cfg = _cfg()
    server, token = cfg.get("server", "http://127.0.0.1:8787"), cfg.get("token")
    if action == "update":
        rc = _relaunch_outside_agent_dir()
        if rc is not None:
            return rc
        try:
            before = VERSION
            rc = update(server, token)
            if rc == 0 and "--auto" in sys.argv:
                after = (_load_state().get("installed_version"))
                if after and after != before:
                    notify("Claude usage monitor updated to %s" % after,
                           "It keeps running in the background - nothing to do.")
            return rc
        except Exception as exc:
            st = _load_state()
            st["last_error"] = str(exc)[:300]
            _save_state(st)
            print("Update failed: %s" % exc, file=sys.stderr)
            print("Nothing was changed; the agent keeps running version %s." % VERSION, file=sys.stderr)
            return 1
    if action == "check":
        m = check(server, token, quiet=False)
        print("latest  : %s" % (m or {}).get("version", "unknown (server unreachable)"))
        print("this    : %s" % VERSION)
        return 0
    st = _load_state()
    print("installed : %s" % VERSION)
    print("latest    : %s (checked %s)" % ((st.get("latest") or {}).get("version", "-"), st.get("checked_at", "never")))
    if st.get("last_error"):
        print("last error: %s" % st["last_error"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
