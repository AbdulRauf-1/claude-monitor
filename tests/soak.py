"""Run the key scenarios over many random weeks and report how often the
engine lands within tolerance. Not a unit test (slow); run before releases:

    python tests/soak.py [seeds]
"""

import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim  # noqa: E402
import engine  # noqa: E402


def dev_pct(r, acct, dev, kind="weekly"):
    w = r["accounts"][acct][kind]
    d = next((x for x in w["devices"] if x["device_id"] == dev), None)
    return d["percent"] if d else None


def shared(seed):
    """Your laptop + 5 untracked people, typed readings 3x/day; a solo Pro
    laptop in a terminal elsewhere in the fleet supplies the budget."""
    f = sim.Fleet(seed=seed, days=4)
    f.account("shared", "max20")
    f.user("mine", [("shared", None)], hours=(10, 18), rate=4)
    for i, hrs in enumerate([(9, 17), (11, 20), (14, 23), (8, 12), (18, 24)]):
        f.user("o%d" % i, [("shared", None)], tracked=False, hours=hrs, rate=4)
    f.type_readings("shared", hours=(9, 13, 18))
    f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2, hours=(19, 23))
    r = f.run().compute()
    return dev_pct(r, "shared", "mine"), f.true_percent("shared", "weekly", f.end, "mine"), r["accounts"]["shared"]["weekly"]["confidence"]


def shared_no_terminal_anywhere(seed):
    """Same, but nobody uses a terminal: the budget must come from a fully
    tracked account with typed readings (two colleagues who both run the agent)."""
    f = sim.Fleet(seed=seed, days=4)
    f.account("shared", "max20")
    f.user("mine", [("shared", None)], hours=(10, 18), rate=4)
    for i, hrs in enumerate([(9, 17), (11, 20), (14, 23), (8, 12), (18, 24)]):
        f.user("o%d" % i, [("shared", None)], tracked=False, hours=hrs, rate=4)
    f.type_readings("shared", hours=(9, 13, 18))
    f.account("team", "max5")
    f.user("t1", [("team", None)], hours=(9, 17), rate=4)
    f.user("t2", [("team", None)], hours=(12, 21), rate=3)
    f.type_readings("team", hours=(9, 13, 18, 22))
    r = f.run().compute()
    return dev_pct(r, "shared", "mine"), f.true_percent("shared", "weekly", f.end, "mine"), r["accounts"]["shared"]["weekly"]["confidence"]


def detect(seed):
    """Unreported Max 5x, fully tracked, one user in a terminal."""
    f = sim.Fleet(seed=seed, days=4)
    f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=4)
    f.account("five", "max5", reported=False)
    # (use scaled with Max's size: 5x Pro since 2026-11-26, 3.5x before - the same use moved
    # the % 30% less, so 4 days gave fewer steps than this scenario is meant to have)
    k = engine.mult("weekly", "max5") / 3.5
    f.user("a", [("five", None)], hours=(9, 17), rate=4 * k, terminal=True)
    f.user("b", [("five", None)], hours=(12, 21), rate=3 * k, opus_share=0.3)
    r = f.run().compute()
    t = r["tiers"]["five"]
    return (t.tier == "max5"), dev_pct(r, "five", "b"), f.true_percent("five", "weekly", f.end, "b"), t.confidence


def switching(seed):
    f = sim.Fleet(seed=seed, days=4)
    switch = f.start + timedelta(days=2, hours=1)
    f.account("indigo", "max20").account("cobalt", "max20")
    f.user("me", [("indigo", None), ("cobalt", switch)], hours=(9, 19), rate=5)
    f.user("x", [("indigo", None)], tracked=False, hours=(10, 20), rate=3)
    f.user("y", [("cobalt", None)], tracked=False, hours=(13, 23), rate=3)
    f.type_readings("indigo", hours=(9, 14, 19)).type_readings("cobalt", hours=(9, 14, 19))
    f.account("pro1", "pro").user("prolap", [("pro1", None)], terminal=True, rate=2, hours=(20, 24))
    r = f.run().compute()
    return [(dev_pct(r, a, "me"), f.true_percent(a, "weekly", f.end, "me")) for a in ("indigo", "cobalt")]


def dirty(seed):
    """Every account shared with people without the agent, typed readings
    only: no clean measurement exists anywhere. Must be flagged, and may only
    overstate."""
    f = sim.Fleet(seed=seed, days=4)
    f.account("s1", "max20").account("s2", "max20")
    f.user("me", [("s1", None)], hours=(9, 18), rate=4)
    f.user("you", [("s2", None)], hours=(9, 18), rate=4)
    for i in range(4):
        f.user("u%d" % i, [("s1" if i % 2 else "s2", None)], tracked=False, hours=(8 + i, 20 + i), rate=4)
    f.type_readings("s1", hours=(10, 16)).type_readings("s2", hours=(10, 16))
    r = f.run().compute()
    return dev_pct(r, "s1", "me"), f.true_percent("s1", "weekly", f.end, "me"), r["accounts"]["s1"]["weekly"]["confidence"]


def shared_unreported(seed):
    """Max 20x account shared with 5 people without the agent, plan not
    reported. Must never be detected as a smaller plan."""
    f = sim.Fleet(seed=seed, days=4)
    f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=4)
    f.account("cobalt", "max20", reported=False)
    f.user("me", [("cobalt", None)], hours=(9, 18), rate=4)
    for i in range(5):
        f.user("p%d" % i, [("cobalt", None)], tracked=False, hours=(8 + i, 20 + i), rate=4)
    f.type_readings("cobalt", hours=(9, 13, 18))
    r = f.run().compute()
    t = r["tiers"]["cobalt"]
    return t.tier, t.source


def within(got, want, rel=0.10, abs_=0.3):
    return got is not None and abs(got - want) <= max(rel * want, abs_)


def main(n):
    rows = {"shared (terminal elsewhere)": [], "shared (typed only, team tracked)": [],
            "plan detection": [], "switching": [], "dirty (must be low + >= truth)": [],
            "shared, plan unreported (never too small)": []}
    for s in range(1, n + 1):
        g, t, c = shared(s)
        rows["shared (terminal elsewhere)"].append((within(g, t), g / t if t else 0, c))
        g, t, c = shared_no_terminal_anywhere(s)
        rows["shared (typed only, team tracked)"].append((within(g, t, rel=0.15), g / t if t else 0, c))
        ok, g, t, c = detect(s)
        rows["plan detection"].append((ok and g is not None and within(g, t, rel=0.12), (g or 0) / t if t else 0, c))
        sw = switching(s)
        rows["switching"].append((all(within(g, t) for g, t in sw), max(g / t for g, t in sw if t), "-"))
        g, t, c = dirty(s)
        rows["dirty (must be low + >= truth)"].append((c != "high" and g >= 0.95 * t, g / t if t else 0, c))
        tier, src = shared_unreported(s)
        # never DETECTED smaller; (v4.69) when it can't be told it counts as the smallest plan still possible, marked
        # "assumed" (low confidence, never in the shared budget) for a person to pick - the admin's "mark something first"
        rows["shared, plan unreported (never too small)"].append((tier == "max20" or src == "assumed", 1.0,
                                                                  "%s %s" % (tier or "unknown", src)))
    print("%-36s %8s %18s  %s" % ("scenario", "in tol.", "est/true min..max", "confidence"))
    for name, rs in rows.items():
        ratios = [r[1] for r in rs]
        confs = {}
        for r in rs:
            confs[r[2]] = confs.get(r[2], 0) + 1
        print("%-36s %5d/%-3d %8.2f .. %-6.2f  %s" % (name, sum(r[0] for r in rs), len(rs),
                                                    min(ratios), max(ratios), confs))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
