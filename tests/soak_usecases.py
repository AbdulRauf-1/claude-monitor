"""The use cases from test_usecases.py over many random weeks.

    python tests/soak_usecases.py [seeds]
"""

import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim  # noqa: E402
import engine  # noqa: E402


def dev(r, acct, d, kind="weekly"):
    return next((x for x in r["accounts"][acct][kind]["devices"] if x["device_id"] == d), None)


def within(got, want, rel=0.10, abs_=0.3):
    return got is not None and abs(got - want) <= max(rel * abs(want), abs_)


def ref(f):
    return f.account("ref", "max20").user("reflap", [("ref", None)], terminal=True, rate=3)


def two_at_once(seed):
    f = sim.Fleet(seed=seed, days=4)
    f.account("indigo", "max20").account("cobalt", "max20")
    f.user("lap", [("cobalt", None)], hours=(9, 18), rate=4)
    f.user("lap", [("indigo", None)], hours=(9, 18), rate=2, terminal=True)
    f.user("other", [("cobalt", None)], tracked=False, hours=(10, 20), rate=3)
    f.type_readings("cobalt", hours=(9, 13, 18))
    ref(f)
    r = f.run().compute()
    ok = all(within(dev(r, a, "lap")["percent"], f.true_percent(a, "weekly", f.end, "lap")) for a in ("indigo", "cobalt"))
    return ok, "-"


def who_used(seed):
    f = sim.Fleet(seed=seed, days=4)
    f.account("team", "max20")
    f.user("alan", [("team", None)], hours=(9, 17), rate=5)
    f.user("sara", [("team", None)], hours=(12, 20), rate=3, opus_share=0.5)
    f.user("oscar", [("team", None)], hours=(18, 23), rate=2)
    f.user("ghost", [("team", None)], tracked=False, hours=(10, 22), rate=3)
    f.type_readings("team", hours=(9, 13, 18, 22))
    ref(f)
    r = f.run().compute()
    tot = f.true_percent("team", "weekly", f.end)
    ok = True
    for d in ("alan", "sara", "oscar"):
        t = f.true_percent("team", "weekly", f.end, d)
        x = dev(r, "team", d)
        ok &= within(x["percent"], t) and within(x["share_of_account"], t / tot, rel=0.15, abs_=0.03)
    return ok, "-"


def blocked(seed):
    f = sim.Fleet(seed=seed, days=4, b_week=40.0)
    f.account("small", "pro").user("lap", [("small", None)], hours=(9, 18), rate=5)
    f.type_readings("small", hours=(9, 12, 15, 18))
    ref(f)
    r = f.run().compute()
    w = r["accounts"]["small"]["weekly"]
    hit_true = f.limit_hit_at("small") is not None
    ok = (w["over_limit"] == hit_true) and within(dev(r, "small", "lap")["percent"],
                                                  f.true_percent("small", "weekly", f.end, "lap"))
    return ok, "hit" if hit_true else "not hit"


def beyond(seed):
    f = sim.Fleet(seed=seed, days=4, b_week=80.0)          # a small Pro week, so it is passed
    f.account("small", "pro", extra_usage=True)
    f.user("lap1", [("small", None)], hours=(9, 18), rate=5)
    f.user("lap2", [("small", None)], hours=(13, 22), rate=4)
    f.type_readings("small", hours=(9, 12, 15, 18, 21))
    ref(f)
    r = f.run().compute()
    w = r["accounts"]["small"]["weekly"]
    hit = f.limit_hit_at("small")
    if hit is None:
        return (not w["over_limit"]), "not hit"
    ok = w["over_limit"] and abs((w["limit_hit_at"] - hit).total_seconds()) < 3600
    for d in ("lap1", "lap2"):
        ok &= within(dev(r, "small", d)["beyond_percent"], f.true_percent("small", "weekly", f.end, d, since=hit),
                     rel=0.25, abs_=1.0)
        # share of everything used, past 100% included
        tot = f.true_percent("small", "weekly", f.end)
        ok &= within(dev(r, "small", d)["share_of_account"], f.true_percent("small", "weekly", f.end, d) / tot,
                     rel=0.15, abs_=0.03)
    # a limit reached is 100%, never more (the admin, 2026-10-30); the use past it is in beyond_percent
    ok &= w["account_now_at_least"] == 100.0 and all(d["percent"] <= 100.0 for d in w["devices"])
    return ok, "hit"


def early_reset(seed):
    f = sim.Fleet(seed=seed, days=4)
    reset = f.start + timedelta(days=2, hours=2)
    f.account("a", "pro", early_reset=reset)
    f.user("lap", [("a", None)], hours=(9, 22), rate=5)
    f.user("ghost", [("a", None)], tracked=False, hours=(10, 20), rate=3)
    f.type_readings("a", hours=(9, 13, 18))
    ref(f)
    r = f.run().compute()
    w = r["accounts"]["a"]["weekly"]
    ok = w["early_reset"] and within(dev(r, "a", "lap")["percent"], f.true_percent("a", "weekly", f.end, "lap"),
                                     rel=0.25, abs_=0.6)
    return ok, "detected" if w["early_reset"] else "missed"


def reset_typos(seed):
    f = sim.Fleet(seed=seed, days=4)
    f.account("a", "max20").user("lap", [("a", None)], hours=(9, 18), rate=5)
    f.type_readings("a", hours=(9, 13, 18), reset_error_min=60)
    ref(f)
    r = f.run().compute()
    n = len([k for k in engine.windows(f.engine_inputs()[2]) if k[0] == "a" and k[1] == "weekly"])
    ok = n == 1 and within(dev(r, "a", "lap")["percent"], f.true_percent("a", "weekly", f.end, "lap"))
    return ok, "%d window(s)" % n


def main(n):
    cases = [("one laptop, two accounts at once", two_at_once), ("who used how much (+share)", who_used),
             ("limit reached, blocked", blocked), ("beyond the limit (extra usage)", beyond),
             ("early reset by Anthropic", early_reset), ("typed reset times off by <=1h", reset_typos)]
    print("%-36s %8s  %s" % ("use case", "passed", "notes"))
    for name, fn in cases:
        res = [fn(s) for s in range(1, n + 1)]
        notes = {}
        for _, note in res:
            notes[note] = notes.get(note, 0) + 1
        print("%-36s %5d/%-3d %s" % (name, sum(1 for ok, _ in res if ok), n, notes))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
