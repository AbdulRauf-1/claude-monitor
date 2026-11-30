"""The full QA, start to finish.

    python tests/qa_all.py

Every step runs on scratch copies (throwaway servers on free local ports, fake
laptops in fake home folders); nothing touches a real server or this computer's
own agent. Needs Python 3.8+, Node.js (page checks) and openssl (update flow). Stops at the first failing step (fix it, then run the whole
thing again). Exit code 0 only when every step passes.
"""

import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
STEP_LIMIT = 30 * 60          # no step takes more than ~10 minutes; one that runs 30 is stuck
STEPS = [
    ("compile", [PY, "-W", "error", "-m", "compileall", "-q", "server", "agent", "release.py"], None),
    ("app scripts", ["node", "--check", "server/app/app.js"], None),
    ("private page script", ["node", "--check", "server/app/me.js"], None),
    ("sign-in page script", ["node", "--check", "server/app/login.js"], None),
    ("phase 1-4: unit, use cases, updater, API", [PY, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"], "OK"),
    ("phase 1: engine soak (30 weeks)", [PY, "tests/soak.py", "30"], None),
    ("phase 1: use-case soak (30 weeks)", [PY, "tests/soak_usecases.py", "30"], None),
    ("phase 3: every page rendered, key messages", [PY, "tests/qa_pages.py"], "page checks passed"),
    ("phase 2: update flow", [PY, "tests/qa_update_flow.py"], "steps passed"),
    ("phase 3-4: end-to-end scenarios", [PY, "tests/qa_e2e.py"], "checks passed"),
]


def soak_ok(text):
    rows = [l for l in text.splitlines() if "/30" in l]
    return bool(rows) and all(" 30/30 " in (l + " ") for l in rows)


def count(name, out):
    """How many checks a step ran (shown on its line, added up at the end)."""
    m = re.search(r"Ran (\d+) tests?", out)
    if m:
        return int(m.group(1))
    m = re.findall(r"(\d+)/(\d+) (?:page checks|steps|checks) passed", out)
    if m:
        return int(m[-1][1])
    if "soak" in name:
        return len([l for l in out.splitlines() if "/30" in l]) * 30
    return 1


def main():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    total = 0
    for name, cmd, _ in STEPS:
        t = time.time()
        try:
            r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=STEP_LIMIT)
        except subprocess.TimeoutExpired as exc:
            # a step that hangs fails instead of stalling the QA (2026-11-05: the unit tests once
            # waited 40 minutes for something; rerun alone they took 64 s)
            out = ((exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")) +                 ((exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
            print("FAIL  %-45s hung for %d min, stopped" % (name, STEP_LIMIT // 60), flush=True)
            print(out[-3000:])
            print("\nQA stopped: fix this, then run the whole QA again.")
            return 1
        out = r.stdout + r.stderr
        ok = r.returncode == 0 and ("soak" not in name or soak_ok(out))
        n = count(name, out)
        total += n if ok else 0
        print("%s  %-45s %5d checks %5.0fs" % ("PASS" if ok else "FAIL", name, n, time.time() - t), flush=True)
        if not ok:
            print("\n".join(l for l in out.splitlines() if "127.0.0.1 -" not in l)[-3000:])
            print("\nQA stopped: fix this, then run the whole QA again.")
            return 1
    print("\nFull QA passed, start to finish: %d checks in %d steps." % (total, len(STEPS)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
