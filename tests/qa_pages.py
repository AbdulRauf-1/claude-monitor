"""Every page rendered from real state, checked for errors and key messages.

    python tests/qa_pages.py                    # demo data (scratch database)
    python tests/qa_pages.py <state.json> [me.json] [--expect-stale]

Builds the demo database (tests/make_demo_db.py), makes one reading old
(so the "old reading" path is exercised), computes the app's state and one
laptop's private page with server/store.py, and runs tests/render_pages.js
on them. Exit code 0 when every check passes.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main():
    if len(sys.argv) > 1 and not sys.argv[1].startswith("--"):
        return subprocess.call(["node", os.path.join(HERE, "render_pages.js")] + sys.argv[1:])
    tmp = tempfile.mkdtemp(prefix="cum-pages-")
    try:
        db_path = os.path.join(tmp, "demo.db")
        os.environ["CUM_DB"] = db_path
        os.environ["CUM_RELEASE_DIR"] = os.path.join(tmp, "rel")
        sys.path.insert(0, HERE)
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import make_demo_db
        make_demo_db.build(db_path, os.path.join(tmp, "rel"))
        import db
        import store
        conn = db.connect()
        # an old typed reading on the shared account: the "update it" path
        now = datetime.now(timezone.utc)
        # (whatever the time of day: drop cobalt's typed readings of the last
        # 15 hours, so the newest one left is at least 15 hours old)
        with conn:
            conn.execute("DELETE FROM limit_snapshots WHERE account_id='cobalt' AND device_id='dashboard-entry' "
                         "AND kind='weekly' AND captured_at > ?", (db.iso(now - timedelta(hours=15)),))
        state = store.build(conn, now)
        sp = os.path.join(tmp, "state.json")
        json.dump(state, open(sp, "w", encoding="utf-8"), default=str)
        # a private page for the laptop that uses two accounts
        import secrets
        tok = secrets.token_urlsafe(24)
        with conn:
            conn.execute("INSERT INTO share_links(token, device_id, created_at) VALUES(?,?,?)", (tok, "DESKTOP", db.now_iso()))
        store.invalidate()
        me = store.me(conn, tok)
        mp = os.path.join(tmp, "me.json")
        json.dump(me, open(mp, "w", encoding="utf-8"), default=str)
        # the History page: the demo's week copied into the three weeks before
        # it (the oldest filed before the laptops had the monitor), on top of
        # the same live numbers as the other pages
        import history
        rows = conn.execute("SELECT * FROM usage_events WHERE ts >= ?", (db.iso(now - timedelta(days=7)),)).fetchall()
        with conn:
            for k, scale in ((1, 0.8), (2, 1.1), (3, 0.6)):
                for r in rows:
                    t = db.parse(r["ts"]) - timedelta(days=7 * k)
                    conn.execute("INSERT INTO usage_events(msg_id, device_id, account_id, session_id, project, cwd, ts, model, "
                                 "input_tokens, cache_write, cache_read, output_tokens, raw_total, weighted, usd, acct_src) "
                                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,?)",
                                 ("%s-w%d" % (r["msg_id"], k), r["device_id"], r["account_id"], r["session_id"], r["project"],
                                  r["cwd"], t.strftime("%Y-%m-%dT%H:%M:%S.000Z"), r["model"], r["input_tokens"], r["cache_write"],
                                  r["cache_read"], r["output_tokens"], (r["usd"] or 0) * scale, "guess" if k == 3 else "log"))
        hp = os.path.join(tmp, "history.json")
        json.dump(history.compute(conn, state, now, 300), open(hp, "w", encoding="utf-8"), default=str)
        conn.close()
        return subprocess.call(["node", os.path.join(HERE, "render_pages.js"), sp, mp, "--expect-stale", "--history=" + hp])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
