"""End-to-end QA of agent updates (phase 2), fully on scratch copies.

    python tests/qa_update_flow.py [--keep]

What it does, never touching this PC's live agent, ~/.claude or the live
server:

  1. copies dist/claude-usage-agent into a scratch "fake home" with a test
     config, and starts a throwaway server (scratch DB, test token, scratch
     release folder) on a free local port; checks dist/ matches agent/
  2. no release published yet: the agent runs and stays quiet
  3. release.py, run on a scratch copy of the project (never the real one:
     it bumps agent/version.py, which is this PC's live agent), refuses a
     package that doesn't compile and puts the version back; then builds a
     good one into the scratch release folder
  4. the shipper, run twice: the laptop appears with its agent version and
     "update available"; exactly one notification
  5. tampered package (SHA-256 mismatch) -> refused, nothing changed
  6. broken package (fails its self-test) -> refused, nothing changed
  7. package that installs but won't start -> rolled back to the old files
  8. good package -> installed; config.json and state/ kept, backup made,
     the new agent starts, the server sees the new version
  9. running update again -> "Already up to date"
 10. the real ~/.claude/settings.json was not touched

Exit code 0 when every step passes.
"""

import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "dist", "claude-usage-agent")
TOKEN = "qa-token-not-secret"
RESULTS = []


def step(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, (" - " + detail) if detail and not ok else ""))
    return ok


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def version_of(folder):
    src = open(os.path.join(folder, "agent", "version.py"), encoding="utf-8").read()
    return re.search(r'VERSION\s*=\s*"([0-9.]+)"', src).group(1)


def newer_than(a, b):
    return tuple(int(x) for x in a.split(".")) > tuple(int(x) for x in b.split("."))


def bump(v):
    a, b, c = (int(x) for x in v.split("."))
    return "%d.%d.%d" % (a, b, c + 1)


def make_package(src_dir, version, break_it=False, wont_start=False):
    """Zip the agent folder as release.py does, with its version set and,
    for the failure cases, a defect."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(src_dir):
            dirs[:] = sorted(d for d in dirs if d not in ("state", "__pycache__", "logs"))
            for f in sorted(files):
                p = os.path.join(root, f)
                arc = "claude-usage-agent/" + os.path.relpath(p, src_dir).replace(os.sep, "/")
                data = open(p, "rb").read()
                if arc.endswith("agent/version.py"):
                    data = re.sub(rb'VERSION\s*=\s*"[0-9.]+"', b'VERSION = "%s"' % version.encode(), data)
                if break_it and arc.endswith("agent/shipper.py"):
                    data += b"\nraise SystemExit('broken build')\n"
                if wont_start and arc.endswith("agent/shipper.py"):
                    # imports fine (passes the self-test) but can't run
                    data = data.replace(b'print("claude-usage-agent %s" % VERSION)',
                                        b'raise SystemExit("this build will not start")')
                    assert b"will not start" in data
                info = zipfile.ZipInfo(arc)
                info.create_system = 3
                info.external_attr = (0o100755 if f.endswith(".sh") else 0o100644) << 16
                z.writestr(info, data)
    return buf.getvalue()


# Agents 3.3.15+ install only signed packages: tests sign with a TEST key, which
# the test agents trust through CUM_RELEASE_PUBKEY (never the real release key).
_TK = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "test-release-key.json")))
TEST_PUBKEY = "%s:%d" % (_TK["n"], _TK["e"])


def test_sign(data):
    sys.path.insert(0, os.path.join(ROOT, "agent"))
    import signing
    return signing.sign(data, int(_TK["n"], 16), int(_TK["d"], 16))


def publish(rel, data, version, sha=None, sig="test"):
    os.makedirs(rel, exist_ok=True)
    with open(os.path.join(rel, "claude-usage-agent.zip"), "wb") as fh:
        fh.write(data)
    with open(os.path.join(rel, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"version": version, "sha256": sha or hashlib.sha256(data).hexdigest(), "size": len(data),
                   "notes": "qa", "released_at": "2026-01-01T00:00:00Z",
                   "sig": test_sign(data) if sig == "test" else sig}, fh)


def get_state(base):
    with urllib.request.urlopen(base + "/api/v3/state", timeout=30) as r:
        return json.load(r)


def qa_laptop(base):
    return [x for x in get_state(base)["devices"] if x["label"] == "qa-laptop"]


def main():
    keep = "--keep" in sys.argv
    scratch = tempfile.mkdtemp(prefix="cum-qa-update-")
    home = os.path.join(scratch, "home")
    agent = os.path.join(home, "claude-usage-agent")
    rel = os.path.join(scratch, "rel")
    notices = os.path.join(scratch, "notices.txt")
    real_settings = os.path.expanduser("~/.claude/settings.json")
    before = os.path.getmtime(real_settings) if os.path.exists(real_settings) else None

    shutil.copytree(PKG, agent, ignore=shutil.ignore_patterns("state", "__pycache__", "logs", "config.json"))
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    with open(os.path.join(agent, "config.json"), "w", encoding="utf-8") as fh:
        # the notify-only path first; automatic installs are tested at the end
        json.dump({"server": base, "token": TOKEN, "label": "qa-laptop", "auto_update": False}, fh)
    cfg_before = open(os.path.join(agent, "config.json"), "rb").read()

    env = dict(os.environ, USERPROFILE=home, HOME=home, APPDATA=os.path.join(home, "AppData", "Roaming"),
               LOCALAPPDATA=os.path.join(home, "AppData", "Local"), CUM_NO_NOTIFY="1",
               CUM_NOTIFY_LOG=notices, PYTHONDONTWRITEBYTECODE="1",
               CUM_CHECK_EVERY="0",          # check every run, not every 15 minutes
               CUM_NO_RESCHEDULE="1",        # never touch this PC's real scheduled task
               CUM_NO_REVIVE="1", CUM_NO_TASKCHECK="1", CUM_RELEASE_PUBKEY=TEST_PUBKEY,
               CUM_RELEASE_KEY=os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "test-release-key.pem"))
    for k in ("CUM_UPDATER_ROOT", "CUM_UPDATER_COPY"):
        env.pop(k, None)
    srv_env = dict(env, CUM_DB=os.path.join(scratch, "qa.db"), CUM_TOKEN=TOKEN, CUM_RELEASE_DIR=rel, CUM_AUTH="off",
                   CUM_HOST="127.0.0.1", CUM_PORT=str(port))
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "server", "app.py")], env=srv_env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def run(*args, cwd=agent):
        return subprocess.run([sys.executable] + list(args), cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=300)

    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/api/health", timeout=2)
                break
            except Exception:
                time.sleep(0.2)

        # 1. the shareable package is current
        old = version_of(agent)
        new = bump(old)
        step("package in dist/ matches agent/ (release.py was run after the last agent change)",
             all(open(os.path.join(ROOT, "agent", f), "rb").read() == open(os.path.join(agent, "agent", f), "rb").read()
                 for f in os.listdir(os.path.join(ROOT, "agent")) if f.endswith(".py")))
        zpath = os.path.join(ROOT, "dist", "claude-usage-agent.zip")
        with zipfile.ZipFile(zpath) as z:
            stale = [n for n in z.namelist() if n.startswith("claude-usage-agent/agent/") and n.endswith(".py")
                     and z.read(n) != open(os.path.join(ROOT, "agent", n.rsplit("/", 1)[1]), "rb").read()]
        step("dist/claude-usage-agent.zip matches agent/", not stale, str(stale))

        # 2. nothing published yet
        r = run(os.path.join("agent", "shipper.py"), "--once")
        shown0 = open(notices, encoding="utf-8").read().splitlines() if os.path.exists(notices) else []
        step("no release yet: shipper runs, no update notification",
             r.returncode == 0 and not [x for x in shown0 if "is available" in x], r.stderr[-300:] + str(shown0))
        r = run(os.path.join("agent", "updater.py"), "update")
        step("no release yet: update fails cleanly, nothing changed",
             r.returncode == 1 and version_of(agent) == old and "Nothing was changed" in r.stderr, r.stderr[-300:])

        # 3. release.py on a scratch copy of the project
        proj = os.path.join(scratch, "project")
        os.makedirs(os.path.join(proj, "server"))
        shutil.copy(os.path.join(ROOT, "release.py"), proj)
        shutil.copytree(os.path.join(ROOT, "agent"), os.path.join(proj, "agent"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(os.path.join(ROOT, "server", "pricing.py"), os.path.join(proj, "server"))
        shutil.copytree(PKG, os.path.join(proj, "dist", "claude-usage-agent"),
                        ignore=shutil.ignore_patterns("state", "__pycache__", "logs"))
        with open(os.path.join(proj, "dist", "claude-usage-agent", "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"server": base, "token": TOKEN}, fh)            # no real token in scratch
        ship = os.path.join(proj, "agent", "shipper.py")
        good_src = open(ship, "rb").read()
        with open(ship, "ab") as fh:
            fh.write(b"\ndef broken(:\n")
        r = run(os.path.join(proj, "release.py"), "--bump", "patch", "--build-only", cwd=proj)
        step("release.py refuses a package that doesn't compile, version put back",
             r.returncode == 1 and "NOT released" in r.stderr and version_of(proj) == old, r.stderr[-300:])
        with open(ship, "wb") as fh:
            fh.write(good_src)
        saved_key = env.pop("CUM_RELEASE_KEY")
        r = run(os.path.join(proj, "release.py"), "--bump", "patch", "--notes", "qa", "--to-dir", rel, cwd=proj)
        env["CUM_RELEASE_KEY"] = saved_key
        step("release.py refuses to publish without the release key (agents install only signed releases)",
             r.returncode == 1 and "release key" in r.stderr and version_of(proj) == old, r.stderr[-300:])
        r = run(os.path.join(proj, "release.py"), "--bump", "patch", "--notes", "qa", "--to-dir", rel, cwd=proj)
        m = json.load(open(os.path.join(rel, "manifest.json"), encoding="utf-8")) if r.returncode == 0 else {}
        step("release.py builds %s into the release folder" % new,
             r.returncode == 0 and m.get("version") == new and version_of(proj) == new, r.stderr[-300:])
        good = open(os.path.join(rel, "claude-usage-agent.zip"), "rb").read()
        with zipfile.ZipFile(io.BytesIO(good)) as z:
            names = z.namelist()
        step("package has no state/ or caches, has Update.cmd",
             not [n for n in names if "/state/" in n or "__pycache__" in n] and
             "claude-usage-agent/Update.cmd" in names)

        # 4. shipper: reports the agent, notices the update once
        r = run(os.path.join("agent", "shipper.py"), "--once")
        run(os.path.join("agent", "shipper.py"), "--once")
        step("shipper runs against the scratch server", r.returncode == 0, r.stderr[-300:])
        st = json.load(open(os.path.join(agent, "state", "update.json"), encoding="utf-8"))
        lines = open(notices, encoding="utf-8").read().splitlines() if os.path.exists(notices) else []
        # silent (3.3.8): the update is noticed, but nothing pops up on the laptop
        step("update to %s noticed, no pop-up shown (silent)" % new,
             not lines and st.get("notified_version") == new, str(lines))
        d = qa_laptop(base)
        step("server sees the laptop with agent %s and update available" % old,
             len(d) == 1 and d[0]["agent"]["version"] == old and d[0]["agent"]["update_available"], str(d)[:300])

        # 5. tampered package
        publish(rel, good, new, sha="0" * 64)
        r = run(os.path.join("agent", "updater.py"), "update")
        step("tampered package refused", r.returncode == 1 and version_of(agent) == old and "SHA-256" in r.stderr,
             r.stderr[-300:])

        # 5b. (2026-10-30) only packages signed with the release key install: a server that
        # was taken over can't push code to the laptops
        publish(rel, good, new, sig=None)
        r = run(os.path.join("agent", "updater.py"), "update")
        step("unsigned package refused (agents install only signed releases)",
             r.returncode == 1 and version_of(agent) == old and "isn't signed" in r.stderr, r.stderr[-300:])
        other = test_sign(b"something else")                    # a valid signature, of other bytes
        publish(rel, good, new, sig=other)
        r = run(os.path.join("agent", "updater.py"), "update")
        step("package with someone else's signature refused", r.returncode == 1 and version_of(agent) == old
             and "isn't signed" in r.stderr, r.stderr[-300:])

        # 6. broken package
        publish(rel, make_package(agent, new, break_it=True), new)
        r = run(os.path.join("agent", "updater.py"), "update")
        step("broken package refused, old version kept",
             r.returncode == 1 and version_of(agent) == old and not os.path.exists(os.path.join(agent, "state", "update-" + new)),
             r.stdout[-200:] + r.stderr[-300:])

        # 7. installs, then won't start: rolled back
        orig = {f: open(os.path.join(agent, "agent", f), "rb").read() for f in os.listdir(os.path.join(agent, "agent"))
                if f.endswith(".py")}
        publish(rel, make_package(agent, new, wont_start=True), new)
        r = run(os.path.join("agent", "updater.py"), "update")
        same = all(open(os.path.join(agent, "agent", f), "rb").read() == b for f, b in orig.items())
        step("build that won't start rolled back to the old files",
             r.returncode == 1 and "restoring" in r.stdout and version_of(agent) == old and same,
             r.stdout[-200:] + r.stderr[-300:])
        r = run(os.path.join("agent", "shipper.py"), "--version")
        step("old agent still runs after the rollback", old in r.stdout, r.stdout + r.stderr)

        # 8. good package (the one release.py built)
        publish(rel, good, new)
        r = run(os.path.join("agent", "updater.py"), "update")
        step("good package installed (%s -> %s)" % (old, new), r.returncode == 0 and version_of(agent) == new,
             r.stdout[-200:] + r.stderr[-300:])
        step("config.json kept", open(os.path.join(agent, "config.json"), "rb").read() == cfg_before)
        step("device identity kept", any(f.startswith("shipper") for f in os.listdir(os.path.join(agent, "state"))))
        step("backup of %s kept" % old, os.path.isdir(os.path.join(agent, "state", "backup-" + old)))
        r = run(os.path.join("agent", "shipper.py"), "--version")
        step("new agent starts", new in r.stdout, r.stdout + r.stderr)
        run(os.path.join("agent", "shipper.py"), "--once")
        d = qa_laptop(base)
        step("server sees %s, no update pending, still one laptop" % new,
             len(d) == 1 and d[0]["agent"]["version"] == new and not d[0]["agent"]["update_available"], str(d)[:300])
        st = json.load(open(os.path.join(agent, "state", "update.json"), encoding="utf-8"))
        step("update recorded", st.get("installed_version") == new and not st.get("last_error"), str(st)[:300])
        step("status line and hook installed in the fake home only",
             os.path.exists(os.path.join(home, ".claude", "settings.json")))

        # 9. nothing newer
        r = run(os.path.join("agent", "updater.py"), "update")
        step("second update: already up to date", r.returncode == 0 and "Already up to date" in r.stdout, r.stdout)

        # 11. agent 3.2+: newer versions install by themselves
        cur = version_of(agent)
        if not newer_than(cur, "3.1.99"):
            step("automatic updates need agent 3.2+ in the package", False, cur)
        else:
            with open(os.path.join(agent, "config.json"), "w", encoding="utf-8") as fh:
                json.dump({"server": base, "token": TOKEN, "label": "qa-laptop"}, fh)     # auto_update: default on
            nxt = bump(cur)
            publish(rel, make_package(agent, nxt), nxt)
            r = run(os.path.join("agent", "shipper.py"), "--once")
            lines = open(notices, encoding="utf-8").read().splitlines() if os.path.exists(notices) else []
            step("auto: %s installed by the scheduled run itself" % nxt, version_of(agent) == nxt and "installed" in r.stdout,
                 r.stdout[-300:] + r.stderr[-200:])
            step("auto: installed silently, no pop-up", not lines, lines[-3:])
            r = run(os.path.join("agent", "shipper.py"), "--once")
            d = qa_laptop(base)
            step("auto: server sees %s right after" % nxt, d and d[0]["agent"]["version"] == nxt, str(d)[:200])
            bad = bump(nxt)
            publish(rel, make_package(agent, bad, break_it=True), bad)
            outs = [run(os.path.join("agent", "shipper.py"), "--once").stdout for _ in range(4)]
            lines = open(notices, encoding="utf-8").read().splitlines() if os.path.exists(notices) else []
            st = json.load(open(os.path.join(agent, "state", "update.json"), encoding="utf-8"))
            step("auto: a broken %s is tried 3 times, then left alone" % bad,
                 version_of(agent) == nxt and (st.get("auto") or {}).get("tries") == 3
                 and "could not be installed" in outs[3], [o[-160:] for o in outs])
            step("auto: a failed update stays silent (no pop-up), laptop keeps working",
                 not lines
                 and run(os.path.join("agent", "shipper.py"), "--version").stdout.strip().endswith(nxt), lines[-3:])

        # 10. real settings untouched
        after = os.path.getmtime(real_settings) if os.path.exists(real_settings) else None
        step("real ~/.claude/settings.json untouched", before == after)
    finally:
        srv.terminate()
        srv.wait(timeout=20)
        if not keep:
            shutil.rmtree(scratch, ignore_errors=True)
        else:
            print("kept", scratch)

    print("\n%d/%d steps passed" % (sum(RESULTS), len(RESULTS)))
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
