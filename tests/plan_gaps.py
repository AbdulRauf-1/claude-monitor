"""Read-only: each account's measured budget steps on a copy of the live DB.

Run ON THE SERVER: python3 plan_gaps.py /var/lib/claude-usage-monitor/usage.db
Prints, per account and window kind, every step / span between its readings
(rise, tracked $, the budget it implies) - the raw evidence behind the plans.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.environ.get("CUM_SERVER", "/opt/claude-usage-monitor/server"))
os.environ.setdefault("CUM_RELEASE_DIR", "/nonexistent")
import engine  # noqa: E402
import store  # noqa: E402


def main():
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "copy.db")
        s, d = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True), sqlite3.connect(path)
        s.backup(d)
        s.close()
        d.row_factory = sqlite3.Row
        accounts, info, events, readings, *_ = store.load(d)
        usage = engine.Usage(events)
        win = engine.windows(readings)
        by = defaultdict(list)
        for g in engine.gaps(win, usage, approx_step=engine.DETECT_APPROX_STEP):
            by[(g.account_id, g.kind)].append(g)
        for (aid, kind), gs in sorted(by.items(), key=lambda kv: (store.account_name(info, kv[0][0]), kv[0][1])):
            print("== %s %s" % (store.account_name(info, aid), kind))
            for g in sorted(gs, key=lambda g: g.start):
                print("   %s %s -> %s  +%5.1f pts  $%8.1f  budget %8.0f (floor %8.0f)%s"
                      % ("step" if g.step else "span", g.start.strftime("%m-%d %H:%M"), g.end.strftime("%m-%d %H:%M"),
                         g.d_percent, g.units, g.budget_ratio, g.budget_floor, "  from start" if g.from_start else ""))
        print("now", datetime.now(timezone.utc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
