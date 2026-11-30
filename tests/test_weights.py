"""How much each model version counts toward Claude's limits (2026-11-09):
version names old and new, weights learned back from Claude's own readings,
and a model that isn't Claude counting nothing.

Run:  python -m unittest tests.test_weights -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
import db  # noqa: E402
import store  # noqa: E402
import weights  # noqa: E402

UTC = timezone.utc
NOW = datetime.now(UTC).replace(microsecond=0)


class TestVersions(unittest.TestCase):

    def test_every_model_name_finds_its_version(self):
        cases = {
            "claude-opus-4-1-20250805": "opus-4-1", "claude-opus-4-20250514": "opus-4", "claude-opus-4-6": "opus-4-6",
            "claude-opus-5": "opus-5", "claude-opus-5-5": "opus-5-5", "claude-sonnet-4-5-20250929": "sonnet-4-5",
            "claude-sonnet-5-5": "sonnet-5-5", "claude-haiku-4-5-20251001": "haiku-4-5", "claude-haiku-5-5": "haiku-5-5",
            "claude-fable-5-1": "fable-5-1", "claude-fable-5": "fable-5", "claude-mythos-5-1": "mythos-5-1",
            # 2026-11-11: every version, new ones too (Fable 5.2 had counted as its family)
            "claude-fable-5-2": "fable-5-2", "claude-mythos-5-2": "mythos-5-2", "claude-opus-6": "opus-6",
            "claude-opus-5-1": "opus-5-1", "claude-sonnet-6-1": "sonnet-6-1", "claude-nova-1": "nova-1",
            # the old naming, platform ids and suffixes
            "claude-3-5-sonnet-20241022": "sonnet-3-5", "claude-3-haiku-20240307": "haiku-3",
            "claude-opus-5-5[1m]": "opus-5-5", "us.anthropic.claude-opus-5-5-v1:0": "opus-5-5",
            "anthropic.claude-fable-5-2": "fable-5-2", "claude-sonnet-4-5@20250929": "sonnet-4-5", "claude-opus-5-5-fast": "opus-5-5",
            # not Claude: counts nothing toward a Claude account
            "gemma4:31b": None, "gpt-5": None,
            # no model name (older agents): counted as the price table does
            "": "claude", None: "claude", "unknown": "claude", "claude": "claude",
        }
        for m, want in cases.items():
            self.assertEqual(weights.version(m), want, m)

    def test_weights_apply_only_to_claude(self):
        w = {"opus-4-6": 2.0}
        self.assertEqual(weights.weight("claude-opus-4-6", w), 2.0)
        self.assertEqual(weights.weight("claude-sonnet-5-5", w), 1.0)      # nothing learned in its family: as the table
        self.assertEqual(weights.weight("gemma4:31b", w), 0.0)

    def test_a_new_version_counts_like_its_nearest_learned_relative(self):
        w = {"fable-5-1": 1.6, "opus-5": 1.0, "opus-5-5": 1.1, "opus-4-6": 1.9, "sonnet-5": 2.6, "sonnet-5-5": 1.2}
        self.assertEqual(weights.weight("claude-fable-5-2", w), 1.6)       # the newest Fable before it
        self.assertEqual(weights.weight("claude-fable-5", w), 1.6)         # none before: the oldest after
        self.assertEqual(weights.weight("claude-mythos-5-2", w), 1.6)      # Mythos = Fable (same capabilities, prices)
        self.assertEqual(weights.weight("claude-opus-6", w), 1.1)          # a future Opus: like Opus 5.5
        self.assertEqual(weights.weight("claude-opus-4-8", w), 1.9)        # between: the one before it
        self.assertEqual(weights.weight("claude-sonnet-6", w), 1.2)
        self.assertEqual(weights.weight("claude-haiku-6", w), 1.0)         # no Haiku learned: as the table
        w["mythos-5-2"] = 0.9
        self.assertEqual(weights.weight("claude-mythos-5-2", w), 0.9)      # once learned, its own


class Base(unittest.TestCase):
    """Two accounts, desktop samples every hour; Claude's % rises by Opus 5 $ +
    3 x Opus 4.6 $ (per account scale) - the weights must find the 3."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.dir, "w.db")
        db.init()
        self.c = db.connect()
        weights.reset()
        store.invalidate()

    def tearDown(self):
        self.c.close()
        db.DB_PATH = self.old
        weights.reset()
        store.invalidate()
        shutil.rmtree(self.dir, ignore_errors=True)

    def fill(self, true_w=3.0, hours=60):
        rows, samples = [], []
        start = NOW - timedelta(hours=hours + 1)
        with self.c:
            for aid, plan in (("a1", "default_claude_ai"), ("a2", "default_claude_ai")):
                self.c.execute("INSERT INTO accounts(account_id, email, plan, first_seen, last_seen) VALUES(?,?,?,?,?)",
                               (aid, aid + "@x.test", plan, "2026-09-01T00:00:00Z", db.iso(NOW)))
                self.c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                               ("d-" + aid, "laptop " + aid, "2026-09-01T00:00:00Z", db.iso(NOW), aid))
        for aid, scale in (("a1", 0.05), ("a2", 0.08)):
            pct = 0.0
            for h in range(hours):
                t = start + timedelta(hours=h)
                # alternate which model leads, so the two can be told apart
                o5, o46 = (20.0, 2.0) if (h // 3) % 2 else (4.0, 9.0)
                for k, (m, usd) in enumerate((("claude-opus-5", o5), ("claude-opus-4-6", o46))):
                    rows.append(("%s-%d-%d" % (aid, h, k), "d-" + aid, aid, t + timedelta(minutes=10 + k), m, usd))
                pct += scale * (o5 + true_w * o46)
                samples.append((aid, "d-" + aid, t + timedelta(minutes=55), min(pct, 99.0)))
        with self.c:
            self.c.executemany(
                "INSERT INTO usage_events(msg_id, device_id, account_id, session_id, project, cwd, ts, model, input_tokens, cache_write, "
                "cache_read, output_tokens, raw_total, weighted, usd, acct_src) VALUES(?,?,?,'s','p','c',?,?,1,1,1,1,0,0,?,'log')",
                [(m, d, a, t.strftime("%Y-%m-%dT%H:%M:%S.000Z"), model, usd) for m, d, a, t, model, usd in rows])
            self.c.executemany("INSERT INTO plan_usage(account_id, device_id, t, five_hour, seven_day, received_at) VALUES(?,?,?,?,?,?)",
                               [(a, d, db.iso(t), 0.0, round(p, 1), db.iso(NOW)) for a, d, t, p in samples])


class TestLearning(Base):

    def test_a_version_that_counts_three_times_is_found(self):
        self.fill(3.0)
        out = weights.learn(self.c, NOW)
        self.assertGreater(out["total_steps"], 50)
        self.assertAlmostEqual(out["raw"]["opus-4-6"], 3.0, delta=0.35)
        self.assertGreater(out["weights"]["opus-4-6"], 2.5)               # well backed: little shrinking
        self.assertEqual(out["weights"]["opus-5"], 1.0)

    def test_a_new_version_with_few_readings_starts_from_its_relative(self):
        # Opus 4.6 well learned at ~3; "Opus 4.7" in a few steps but never a quarter of one: no steps of
        # its own, so it counts like Opus 4.6 - not 1
        self.fill(3.0)
        rows = []
        for i in range(3):
            t = NOW - timedelta(hours=2 + i, minutes=-20)
            rows.append(("n47-%d" % i, "d-a1", "a1", t.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "claude-opus-4-7", 0.5))
        with self.c:
            self.c.executemany(
                "INSERT INTO usage_events(msg_id, device_id, account_id, session_id, project, cwd, ts, model, input_tokens, cache_write, "
                "cache_read, output_tokens, raw_total, weighted, usd, acct_src) VALUES(?,?,?,'s','p','c',?,?,1,1,1,1,0,0,?,'log')", rows)
        out = weights.learn(self.c, NOW)
        self.assertEqual(out["steps"].get("opus-4-7"), 0)
        self.assertAlmostEqual(out["weights"]["opus-4-7"], out["weights"]["opus-4-6"], delta=0.35)
        self.assertGreater(out["weights"]["opus-4-7"], 2.0)

    def test_thin_evidence_stays_near_one(self):
        self.fill(3.0, hours=8)                                          # only a few steps
        out = weights.learn(self.c, NOW)
        self.assertLess(out.get("weights", {}).get("opus-4-6", 1.0), 2.0)

    def test_the_heavier_version_gets_more_of_the_account(self):
        # the same $ on each laptop, one on Opus 4.6: with the weights its % is larger
        self.fill(3.0)
        with self.c:
            self.c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                           ("alan", "Alan", "2026-09-01T00:00:00Z", db.iso(NOW), "a1"))
            self.c.execute("INSERT INTO devices(device_id, label, first_seen, last_seen, account_id) VALUES(?,?,?,?,?)",
                           ("rafe", "Rafe", "2026-09-01T00:00:00Z", db.iso(NOW), "a1"))
            for i, (dev, m) in enumerate((("alan", "claude-opus-4-6"), ("rafe", "claude-opus-5"))):
                self.c.execute("INSERT INTO usage_events(msg_id, device_id, account_id, session_id, project, cwd, ts, model, input_tokens, "
                               "cache_write, cache_read, output_tokens, raw_total, weighted, usd, acct_src) "
                               "VALUES(?,?,?,'s','p','c',?,?,1,1,1,1,0,0,50.0,'log')",
                               ("same-%d" % i, dev, "a1", (NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), m))
        s = store.build(self.c, NOW)
        a = next(x for x in s["accounts"] if x["account_id"] == "a1")
        d = {x["device_id"]: x for x in a["weekly"]["devices"]}
        self.assertGreater(d["alan"]["units"], 2.0 * d["rafe"]["units"])
        ms = {m["model"]: m for m in a["models"]}
        self.assertTrue(all(m["usd"] >= 0 for m in ms.values()))
        self.assertAlmostEqual(sum(m["share"] for m in ms.values()), 1.0, places=6)

    def test_a_model_that_isnt_claude_counts_nothing(self):
        self.fill(1.0, hours=10)
        with self.c:
            self.c.execute("INSERT INTO usage_events(msg_id, device_id, account_id, session_id, project, cwd, ts, model, input_tokens, "
                           "cache_write, cache_read, output_tokens, raw_total, weighted, usd, acct_src) "
                           "VALUES('g1','d-a1','a1','s','p','c',?,'gemma4:31b',1,1,1,1,0,0,500.0,'log')",
                           ((NOW - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),))
        s = store.build(self.c, NOW)
        a = next(x for x in s["accounts"] if x["account_id"] == "a1")
        self.assertLess(a["weekly"]["tracked_units"], 400.0)


if __name__ == "__main__":
    unittest.main()
