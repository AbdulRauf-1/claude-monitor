"""Build a demo database that exercises every state the app must show.

    python tests/make_demo_db.py <path/to/demo.db> [release_dir]

Accounts: indigo (Max 20x, reported, shared), cobalt (Max 20x, plan not
reported, shared with 5 people without the agent), team-pro (Pro, over its
limit with extra usage), side-five (Max 5x, plan unknown, typed only),
empty (no usage, no reading). Laptops: DESKTOP (switches indigo -> cobalt),
alan-laptop, sara-mac, silent-pc (stopped 2 days ago), old-agent-pc (agent
2.x), plus terminal laptop ref-term (gives the fleet a clean budget).
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))


def build(path, release_dir=None, now=None):
    if os.path.exists(path):
        os.remove(path)
    os.environ["CUM_DB"] = path
    import db
    db.DB_PATH = path
    import sim
    now = now or datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = now - timedelta(days=4)
    # the Pro week as before the per-limit multiples, so teampro (Pro) passes its limit
    f = sim.Fleet(seed=42, days=4, start=start, b_week=80.0)
    switch = now - timedelta(hours=30)
    f.account("indigo", "max20", week_offset_h=30)
    f.account("cobalt", "max20", reported=False, week_offset_h=10)
    f.account("teampro", "pro", extra_usage=True, week_offset_h=20)
    f.account("sidefive", "max5", reported=False, week_offset_h=40)
    f.account("empty", "max5", reported=False)
    f.user("DESKTOP", [("indigo", None), ("cobalt", switch)], hours=(8, 20), rate=5)
    f.user("alan", [("teampro", None)], hours=(9, 17), rate=8)
    f.user("sara", [("teampro", None)], hours=(13, 22), rate=6, opus_share=0.4)
    f.user("silent", [("indigo", None)], hours=(9, 18), rate=3)
    f.user("oldpc", [("sidefive", None)], hours=(10, 19), rate=3)
    f.user("refterm", [("indigo", None)], hours=(19, 23), rate=2, terminal=True)
    for i, hrs in enumerate([(9, 17), (11, 20), (14, 23), (8, 12), (18, 24)]):
        f.user("cobalt-other-%d" % i, [("cobalt", None)], tracked=False, hours=hrs, rate=3)
    f.user("indigo-web", [("indigo", None)], tracked=False, hours=(10, 16), rate=1)
    f.type_readings("cobalt", hours=(9, 13, 18)).type_readings("teampro", hours=(9, 13, 18, 21))
    f.type_readings("sidefive", hours=(10, 17)).type_readings("indigo", hours=(9, 18))
    f.run()
    # the silent laptop stopped reporting two days ago
    f.events = [e for e in f.events if not (e[1] == "silent" and e[0] > now - timedelta(days=2))]

    db.init()
    c = db.connect()
    emails = {"indigo": "indigo@example.com", "cobalt": None, "teampro": "team@example.com",
              "sidefive": None, "empty": "spare@example.com"}
    tiers = {"indigo": "default_claude_max_20x", "teampro": "default_claude_pro"}
    with c:
        for aid in f.accounts:
            c.execute("INSERT INTO accounts(account_id,email,plan,first_seen,last_seen) VALUES(?,?,?,?,?)",
                      (aid, emails[aid], tiers.get(aid), db.iso(start), db.iso(now)))
    labels = {"DESKTOP": ("DESKTOP-A1TESTC", "Windows 11", "3.0.0"), "alan": ("alan-laptop", "Windows 11", "3.0.0"),
              "sara": ("sara-mac", "Darwin 25.0", "3.0.0"), "silent": ("silent-pc", "Windows 10", "3.0.0"),
              "oldpc": ("old-agent-pc", "Windows 10", None), "refterm": ("ref-term", "Linux 6.8", "3.0.0")}
    current = {"DESKTOP": "cobalt", "alan": "teampro", "sara": "teampro", "silent": "indigo",
               "oldpc": None, "refterm": "indigo"}
    with c:
        for dev, (label, plat, ver) in labels.items():
            last = now - timedelta(days=2) if dev == "silent" else now - timedelta(minutes=7)
            c.execute("INSERT INTO devices(device_id,label,platform,first_seen,last_seen,account_id,agent_version,"
                      "agent_os,agent_python,capture_at,capture_limits) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (dev, label, plat, db.iso(start), db.iso(last), current[dev], ver,
                       plat if ver else None, "3.12.10" if ver else None,
                       db.iso(last) if dev == "refterm" else None, 1 if dev == "refterm" else None))
    # a model per message: each laptop has its own mix (for the model charts)
    import random
    rng = random.Random(7)
    mix = {"DESKTOP": (0.7, 0.25), "alan": (0.5, 0.4), "sara": (0.4, 0.5), "silent": (0.9, 0.1),
           "oldpc": (0.2, 0.6), "refterm": (0.6, 0.3)}
    rows = []
    for i, (ts, dev, acct, units, tracked, _) in enumerate(f.events):
        if tracked:
            opus, sonnet = mix.get(dev, (0.8, 0.2))
            x = rng.random()
            model = "claude-opus-4-1-20250805" if x < opus else (
                "claude-sonnet-4-5-20250929" if x < opus + sonnet else "claude-haiku-4-5-20251001")
            rows.append(("m%d" % i, dev, acct, ts, units, model,
                         int(units * 900), int(units * 9000), int(units * 160)))
    with c:
        c.executemany(
            "INSERT INTO usage_events(msg_id,device_id,account_id,session_id,project,cwd,ts,model,input_tokens,"
            "cache_write,cache_read,output_tokens,raw_total,weighted,usd) "
            "VALUES(?,?,?,'s','proj',?,?,?,10,?,?,?,0,0,?)",
            [(m, d, a, "C:/code/" + ("api" if hash(m) % 2 else "web"),
              ts.strftime("%Y-%m-%dT%H:%M:%S.000Z"), mo, cw, cr, out, u)
             for m, d, a, ts, u, mo, cw, cr, out in rows])
    for r in f.readings:
        dev = "dashboard-entry" if r.whole else "refterm"
        label = "Weekly - all models" if r.kind == "weekly" else "5-hour limit"
        db.insert_snapshot(c, dev, db.iso(r.at), None,
                           [{"label": label, "percentUsed": r.percent, "resetsAt": db.iso(r.resets_at)}], r.account_id)
    c.close()
    if release_dir:
        os.makedirs(release_dir, exist_ok=True)
        with open(os.path.join(release_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": "3.1.0", "sha256": "0" * 64, "size": 0, "notes": "demo release",
                       "released_at": db.iso(now - timedelta(hours=5))}, fh)
    return f


if __name__ == "__main__":
    build(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print("demo database written to", sys.argv[1])
