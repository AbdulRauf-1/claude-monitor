"""Read-only look at the live numbers, optionally with a plan set on accounts.

Run ON THE SERVER as root (it copies the live DB with the backup API into a
private temp folder, never touches the original):

    python3 what_if_plan.py /var/lib/claude-usage-monitor/usage.db [account_prefix=tier ...]

e.g. `9db5f2d4=pro c7fa3518=pro`. Prints each account's plan, weekly / 5-hour
figure, budget and laptops, then deletes the copy.
"""
import os
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.environ.get("CUM_SERVER", "/opt/claude-usage-monitor/server"))
os.environ.setdefault("CUM_RELEASE_DIR", "/nonexistent")
import store  # noqa: E402


def main():
    src, sets = sys.argv[1], dict(a.split("=", 1) for a in sys.argv[2:])
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "copy.db")
        s, d = sqlite3.connect("file:%s?mode=ro" % src, uri=True), sqlite3.connect(path)
        s.backup(d)
        s.close()
        for pre, tier in sets.items():
            d.execute("update accounts set tier_override=? where account_id like ?",
                      (None if tier == "none" else tier, pre + "%"))
        d.commit()
        d.row_factory = sqlite3.Row
        st = store.build(d, store.datetime.now(store.timezone.utc))
        f = st["fits"]
        print("fleet budget weekly $%s (%s, floor %s, raised by %s)  5h $%s"
              % (f["weekly"]["budget"], f["weekly"]["confidence"], f["weekly"]["floor"],
                 f["weekly"]["raised_by"], f["5h"]["budget"]))
        names = {x["device_id"]: x["label"] for x in st["devices"]}
        for a in st["accounts"]:
            w, h = a["weekly"], a.get("five_now") or {}
            print("\n== %s (%s) plan=%s via %s at_least=%s override=%s"
                  % (a["name"], a["account_id"][:8], a["tier"], a["tier_source"], a["tier_at_least"],
                     a["tier_override"]))
            print("   weekly: %s" % {k: v for k, v in w.items() if k not in ("devices", "readings")})
            print("   5h: %s" % {k: h.get(k) for k in ("reported", "account_now", "budget", "budget_own")})
            for x in w.get("devices") or []:
                print("     laptop %-20s %s" % (names.get(x.get("device_id"), x.get("device_id")), x))
            for r in a["readings"][:6]:
                print("     reading", r["kind"], r["at"], r["percent"], r["source"], r["doubtful"] or "")
        for h in (st["health"].get("items") or []):
            print("health:", h)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
