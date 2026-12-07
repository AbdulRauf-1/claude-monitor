"""Automatic readings from the Claude desktop app's plan-usage samples
(scenarios A15/B8): the agent side (agent/planusage.py) and the server's
window inference (server/planusage.py).

Run:  python -m unittest tests.test_planusage -v
"""

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
UTC = timezone.utc


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


spu = _load("server_planusage", os.path.join(ROOT, "server", "planusage.py"))
apu = _load("agent_planusage", os.path.join(ROOT, "agent", "planusage.py"))
T0 = datetime(2026, 10, 13, 13, 0, tzinfo=UTC)        # a weekly reset


def every(start, n, step=timedelta(minutes=15)):
    return [start + i * step for i in range(n)]


class TestDesktopDataFolder(unittest.TestCase):
    """The desktop app's data folder moves with app updates (2026-10-20:
    Packages/Claude_*/LocalCache/Roaming/Claude -> Local/Claude-Data/claude_*).
    The agent must find it wherever it is, or every desktop feature stops."""

    def make(self, *parts, sessions=True):
        d = os.path.join(self.home, *parts)
        os.makedirs(os.path.join(d, "claude-code-sessions") if sessions else d, exist_ok=True)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"lastKnownAccountUuid": "acct-x"}, fh)
        return d

    def setUp(self):
        from unittest import mock
        self.home = tempfile.mkdtemp()
        env = {"USERPROFILE": self.home, "HOME": self.home,
               "LOCALAPPDATA": os.path.join(self.home, "AppData", "Local"),
               "APPDATA": os.path.join(self.home, "AppData", "Roaming")}
        self.p = mock.patch.dict(os.environ, env)
        self.p.start()
        self.sl = _load("agent_statusline", os.path.join(ROOT, "agent", "statusline.py"))

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def test_new_claude_data_folder_is_found(self):
        old = os.path.join(self.home, "AppData", "Local", "Packages", "Claude_abc", "LocalCache", "Roaming", "Claude")
        os.makedirs(old)
        open(os.path.join(old, "..", "..", "..", ".user-data-left.claude_abc"), "w").close()   # what the update leaves
        new = self.make("AppData", "Local", "Claude-Data", "claude_abc")
        self.assertEqual(os.path.normcase(self.sl.desktop_dir()), os.path.normcase(new))
        self.assertEqual(self.sl.desktop_account_id(), "acct-x")

    def test_a_future_move_is_found_by_searching(self):
        new = self.make("AppData", "Local", "AnthropicClaude", "profile1")   # a name no one knows today
        self.assertEqual(os.path.normcase(self.sl.desktop_dir()), os.path.normcase(new))

    def test_a_config_json_alone_is_not_the_app(self):
        self.make("AppData", "Local", "ClaudeUsageAgent", sessions=False)   # our own install folder
        self.assertIsNone(self.sl.desktop_dir())

    def test_the_agent_reports_where_it_found_it(self):
        from unittest import mock
        new = self.make("AppData", "Local", "Claude-Data", "claude_abc")
        with open(os.path.join(new, "plan-usage-history.json"), "w", encoding="utf-8") as fh:
            json.dump({"samples": []}, fh)
        with mock.patch.object(apu, "_candidates", self.sl.desktop_candidates):
            s = apu.status()
        self.assertTrue(s["app"] and s["file"])
        self.assertEqual(s["where"], "claude-data")


class TestLooseWeeklyReset(unittest.TestCase):
    """0c0c0c03 (wade-pc-office), 2026-10-21: its desktop app writes a few
    samples a day, so no weekly reset was ever seen within 6 h and every
    weekly reading was thrown away - no plan, no %. Loose drops, laid on one
    week, place the reset."""

    S = [("2026-10-12T17:26", 0), ("2026-10-12T19:56", 11), ("2026-10-12T21:03", 14), ("2026-10-13T07:31", 14),
         ("2026-10-13T17:01", 0), ("2026-10-13T20:13", 12), ("2026-10-15T21:47", 19), ("2026-10-16T07:24", 35),
         ("2026-10-16T09:39", 44), ("2026-10-17T04:41", 58), ("2026-10-18T02:26", 71), ("2026-10-20T17:35", 2),
         ("2026-10-20T20:40", 15)]

    def samples(self):
        return [(datetime.strptime(t, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC), float(p)) for t, p in self.S]

    def test_loose_drops_place_the_reset(self):
        lo, hi = spu.loose_reset(self.samples())
        self.assertEqual((lo.strftime("%m-%d %H:%M"), hi.strftime("%m-%d %H:%M")), ("10-20 07:31", "10-20 17:01"))

    def test_weekly_readings_are_kept_and_marked_approximate(self):
        rows = [("acct", t, None, p) for t, p in self.samples()]
        out = [r for r in spu.readings(rows, {}, {}, {}) if r[1] == "weekly"]
        self.assertGreaterEqual(len(out), 10)
        self.assertTrue(all(r[5] for r in out))                       # approx
        by = {r[2].strftime("%m-%d %H:%M"): r[4] for r in out}
        self.assertEqual(by["10-12 21:03"], by["10-13 07:31"])          # same week before the reset
        self.assertEqual(by["10-13 20:13"], by["10-18 02:26"])          # same week after it
        self.assertNotEqual(by["10-18 02:26"], by["10-20 20:40"])       # the next reset in between

    def test_drops_that_disagree_leave_it_unknown(self):
        s = [(datetime(2026, 10, 1, 8, tzinfo=UTC), 50.0), (datetime(2026, 10, 1, 10, tzinfo=UTC), 1.0),
             (datetime(2026, 10, 5, 8, tzinfo=UTC), 60.0), (datetime(2026, 10, 5, 10, tzinfo=UTC), 2.0)]   # 4 days apart
        self.assertIsNone(spu.loose_reset(s))


class TestTrayOpened(unittest.TestCase):
    """The desktop app polls the % only for a day after its tray icon was
    opened; the agent reports when that was (one value from its config)."""

    def test_reads_only_the_tray_time(self):
        from unittest import mock
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as fh:
            json.dump({"planUsageLastTrayOpenAt": 1792386270201, "lastKnownAccountUuid": "x", "other": {"a": 1}}, fh)
        with mock.patch.object(apu, "_candidates", return_value=[d, os.path.join(d, "missing")]):
            self.assertEqual(apu.tray_opened(), 1792386270201)
            self.assertEqual(apu.status()["tray_open"], "2026-10-19T05:04:30.201Z")
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as fh:
            fh.write("not json")
        with mock.patch.object(apu, "_candidates", return_value=[d]):
            self.assertIsNone(apu.tray_opened())
            self.assertNotIn("tray_open", apu.status())
        shutil.rmtree(d, ignore_errors=True)


class TestWeeklyWindows(unittest.TestCase):

    def test_known_reset_rolls_week_to_week(self):
        a = spu.weekly_anchor([], [T0 + timedelta(days=7)])
        self.assertEqual(spu.weekly_reset_for(T0 + timedelta(days=3), a), T0 + timedelta(days=7))
        self.assertEqual(spu.weekly_reset_for(T0 + timedelta(days=9), a), T0 + timedelta(days=14))
        self.assertEqual(spu.weekly_reset_for(T0 - timedelta(days=2), a), T0)

    def test_reset_found_from_a_drop_in_the_samples(self):
        s = [(T0 - timedelta(minutes=10), 93.0), (T0 + timedelta(minutes=5), 0.0), (T0 + timedelta(hours=2), 3.0)]
        a = spu.weekly_anchor(s, [])
        self.assertLess(abs(a - T0), timedelta(minutes=10))

    def test_drop_seen_across_a_long_gap_is_not_used(self):
        s = [(T0 - timedelta(hours=20), 93.0), (T0 + timedelta(hours=5), 2.0)]
        self.assertIsNone(spu.weekly_anchor(s, []))

    def test_no_reset_known_or_seen_means_no_weekly_readings(self):
        rows = [("a", t, 10.0, 40.0 + i) for i, t in enumerate(every(T0 + timedelta(days=2), 8))]
        self.assertFalse([r for r in spu.readings(rows, {}, {}, {}) if r[1] == "weekly"])

    def test_one_reset_off_the_schedule_keeps_the_schedule(self):
        """(v4.68, 2026-12-07) a reset someone redeemed (Claude's reset option) puts the week back to 0% and keeps its
        reset day and hour (the admin): one drop off the schedule doesn't move it - before v4.68 it did"""
        known = [T0]                                    # resets are Tuesdays 13:00
        early = T0 + timedelta(days=10, hours=5)        # a reset redeemed on a Friday 18:00
        s = [(early - timedelta(minutes=10), 70.0), (early + timedelta(minutes=5), 1.0)]
        self.assertEqual(spu.weekly_anchor(s, known), T0)
        # with no reset known, the regular drop seen first stays the schedule, not the redeem after it
        reg = T0 + timedelta(days=7)
        s2 = [(reg - timedelta(minutes=20), 80.0), (reg + timedelta(minutes=10), 1.0)] + s
        self.assertLess(abs(spu.weekly_anchor(s2, []) - reg), timedelta(minutes=30))

    def test_the_schedule_moves_when_two_drops_agree_on_a_new_time(self):
        known = [T0]
        moved = T0 + timedelta(days=10, hours=5)
        s = []
        for k in (0, 1):                                # the new time seen in two weeks running
            t = moved + k * timedelta(days=7)
            s += [(t - timedelta(minutes=10), 70.0), (t + timedelta(minutes=5), 1.0)]
        self.assertLess(abs(spu.weekly_anchor(s, known) - (moved + timedelta(days=7))), timedelta(minutes=10))

    def test_loose_drops_most_agree_on_win_over_a_redeemed_one(self):
        """sparse samples: three weekly drops on Tuesday afternoons and one redeemed on a Friday - the Tuesday span
        (before v4.68 the odd one made the reset unknown)"""
        s = []
        for k in range(3):
            t = T0 + k * timedelta(days=7)
            s += [(t - timedelta(hours=10), 80.0), (t + timedelta(hours=9), 4.0)]
        odd = T0 + timedelta(days=17, hours=5)
        s += [(odd - timedelta(hours=8), 60.0), (odd + timedelta(hours=8), 3.0)]
        span = spu.loose_reset(sorted(s))
        self.assertIsNotNone(span)
        self.assertTrue(spu.fits_week(T0, *span))
        self.assertFalse(spu.fits_week(odd, *span))


class TestOutOfLineSamples(unittest.TestCase):
    """2026-11-12, claude-zinc: Farley's laptop, switching to her own account,
    filed one of its readings (week 18%) between the account's 32% and 33%. The
    drop was taken as a weekly reset at that moment and every message of the
    week before it vanished from the account."""

    def zinco(self):
        t = T0 + timedelta(days=2)
        return [("z", t, "syed", 8.0, 32.0), ("z", t + timedelta(minutes=7), "farley", 78.0, 18.0),
                ("z", t + timedelta(minutes=15), "syed", 13.0, 33.0), ("z", t + timedelta(minutes=30), "syed", 13.0, 33.0),
                ("f", t + timedelta(minutes=16), "farley", 100.0, 22.0)]

    def test_a_drop_the_next_sample_is_back_from_is_no_reset(self):
        rs = [(t, fh, sd) for _a, t, _d, fh, sd in self.zinco() if _a == "z"]
        kept = spu.blips(rs)
        self.assertEqual([sd for _, _, sd in kept], [32.0, 33.0, 33.0])
        rows = [(a, t, fh, sd) for a, t, _d, fh, sd in self.zinco()]
        self.assertFalse([r for r in spu.readings(rows, {}, {}, {}) if r[0] == "z" and r[1] == "weekly"],
                         "no reset may come out of it")

    def test_a_jump_the_next_sample_is_back_down_from_is_left_out(self):
        t = T0 + timedelta(days=2)
        rs = [(t, 5.0, 30.0), (t + timedelta(minutes=5), 90.0, 61.0), (t + timedelta(minutes=20), 6.0, 30.0)]
        self.assertEqual([sd for _, _, sd in spu.blips(rs)], [30.0, 30.0])

    def test_a_real_reset_stays_a_reset(self):
        t = T0 - timedelta(minutes=10)
        rs = [(t, 30.0, 93.0), (T0 + timedelta(minutes=5), 0.0, 1.0), (T0 + timedelta(minutes=20), 2.0, 1.0), (T0 + timedelta(hours=2), 9.0, 4.0)]
        self.assertEqual(len(spu.blips(rs)), 4)
        # a low week coming back up slowly after its reset is real too
        rs = [(t, 1.0, 6.0), (T0 + timedelta(minutes=5), 2.0, 1.0), (T0 + timedelta(hours=3), 9.0, 6.0)]
        self.assertEqual(len(spu.blips(rs)), 3)

    def test_a_laptop_switching_accounts_is_caught_however_far_the_next_sample(self):
        # the account's next sample only the next morning: too slow for the rate rule,
        # but the laptop sent its own account's sample minutes later
        t = T0 + timedelta(days=2)
        rows = [("z", t, "syed", 8.0, 32.0), ("z", t + timedelta(minutes=7), "farley", 78.0, 18.0),
                ("f", t + timedelta(minutes=16), "farley", 100.0, 22.0), ("z", t + timedelta(hours=14), "syed", 2.0, 34.0)]
        self.assertEqual(spu.foreign(rows), {("z", t + timedelta(minutes=7), "farley")})
        # the same drop from a laptop that didn't switch is left to the other rules
        self.assertEqual(spu.foreign([r for r in rows if r[0] == "z"]), set())


class TestFiveHourWindows(unittest.TestCase):

    def test_drop_starts_a_new_window_at_the_first_message(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        s = [(d.replace(hour=8, minute=59), 40.0), (d.replace(hour=9, minute=29), 1.0), (d.replace(hour=10), 9.0)]
        ev = [d.replace(hour=9, minute=21)]
        out = spu.five_hour_windows(s, [], ev)
        self.assertEqual(out[1][2], d.replace(hour=14, minute=21))
        self.assertEqual(out[2][2], out[1][2])

    def test_without_a_message_the_middle_of_the_gap(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        s = [(d.replace(hour=8, minute=59), 40.0), (d.replace(hour=9, minute=29), 1.0)]
        out = spu.five_hour_windows(s, [], [])
        self.assertEqual(out[1][2], d.replace(hour=14, minute=14))

    def test_known_reset_wins(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        s = [(t, 10.0 + i) for i, t in enumerate(every(d.replace(hour=10), 4))]
        out = spu.five_hour_windows(s, [d.replace(hour=14, minute=20)], [])
        self.assertTrue(all(r[2] == d.replace(hour=14, minute=20) for r in out))

    def test_window_runs_out_and_the_next_one_starts(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        s = [(d.replace(hour=1), 5.0), (d.replace(hour=3), 20.0), (d.replace(hour=7), 30.0)]
        out = spu.five_hour_windows(s, [], [d.replace(hour=1)])
        self.assertEqual(out[0][2], d.replace(hour=6))
        self.assertGreater(out[2][2], d.replace(hour=7))
        self.assertLessEqual(out[2][2] - timedelta(hours=5), d.replace(hour=7))

    def test_zero_means_no_window(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        self.assertEqual(spu.five_hour_windows([(d, 0.0)], [], []), [])

    def test_thin_keeps_only_changes(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        r = d + timedelta(days=3)
        rows = [(t, 40.0, r) for t in every(d, 6)] + [(d + timedelta(hours=2), 41.0, r)]
        out = spu.thin(sorted(rows))
        self.assertEqual([x[1] for x in out], [40.0, 41.0])
        self.assertEqual(out[-1][0], d + timedelta(hours=2))


class TestInferredWindowsDontTeachTheBudget(unittest.TestCase):
    """A 5-hour window worked out from samples has no exact start: no
    "from the start" measurement, and only steps an hour or less apart."""

    def test_known_or_inferred_is_flagged(self):
        d = datetime(2026, 10, 17, tzinfo=UTC)
        s = [(d.replace(hour=10), 10.0), (d.replace(hour=16), 3.0)]
        out = spu.five_hour_windows(s, [d.replace(hour=14)], [])
        self.assertEqual([r[3] for r in out], [False, True])

    def test_engine_uses_only_close_steps_of_inferred_windows(self):
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import engine
        d = datetime(2026, 10, 17, 9, tzinfo=UTC)
        r5 = d + timedelta(hours=5)
        rs = [engine.Reading("a", "5h", d + timedelta(minutes=m), p, r5, True, True)
              for m, p in ((30, 4.0), (45, 7.0), (180, 20.0))]
        ev = [engine.Event("pc", "a", d + timedelta(minutes=m), 10.0) for m in range(0, 180, 5)]
        g = engine.gaps(engine.windows(rs), engine.Usage(ev))
        self.assertFalse([x for x in g if x.from_start])
        self.assertTrue(all(x.end - x.start <= timedelta(hours=1) for x in g))
        self.assertEqual(len(g), 1)

    def test_doctor_lists_only_typed_readings_that_dont_fit(self):
        sys.path.insert(0, os.path.join(ROOT, "server"))
        import doctor
        x = {"account_id": "a", "account": "a", "kind": "5h", "at": "2026-10-17T10:00:00Z", "percent": 2.0,
             "reason": "lower", "id": None, "source": "desktop"}
        st = {"accounts": [], "devices": [], "unlinked": [], "fits": {}, "doubtful": [x]}
        self.assertEqual(doctor.data_checks(st, datetime(2026, 10, 17, 12, tzinfo=UTC)), [])
        st["doubtful"] = [dict(x, source="typed", id=5)]
        self.assertEqual(len(doctor.data_checks(st, datetime(2026, 10, 17, 12, tzinfo=UTC))), 1)


class TestHowAnAccountIsKnown(unittest.TestCase):
    """agent statusline.account_source: certain ("session", "log") or a guess."""

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "agent"))
        import statusline
        self.f = statusline.account_source
        self.hist = [{"id": "A", "src": "cli", "at": "2026-10-10T00:00:00Z"},
                     {"id": "B", "src": "desktop", "at": "2026-10-12T00:00:00Z"}]

    def test_desktop_session_filed_under_one_account_is_certain(self):
        self.assertEqual(self.f("s1", "2026-09-01T00:00:00Z", self.hist, {"s1": {"B"}}), ("B", "session"))

    def test_an_old_session_kept_open_after_a_switch_counts_for_the_account_signed_in_then(self):
        # Upton, 2026-10-30: a session started on indigo, used after switching to cyan
        hist = self.hist + [{"id": "C", "src": "desktop", "at": "2026-10-20T00:00:00Z"}]
        self.assertEqual(self.f("s1", "2026-10-26T13:00:00Z", hist, {"s1": {"B"}}), ("C", "log"))
        self.assertEqual(self.f("s1", "2026-10-15T13:00:00Z", hist, {"s1": {"B"}}), ("B", "log"))
        import statusline
        self.assertEqual(statusline.account_for("s1", "2026-10-26T13:00:00Z", hist, {"s1": {"B"}}), "C")

    def test_session_under_several_accounts_uses_the_log(self):
        self.assertEqual(self.f("s2", "2026-10-13T00:00:00Z", self.hist, {"s2": {"A", "B"}}), ("B", "log"))
        self.assertEqual(self.f("s2", "2026-09-01T00:00:00Z", self.hist, {"s2": {"A", "B"}})[1], "guess")

    def test_terminal_message_covered_by_the_log_is_certain_older_is_a_guess(self):
        self.assertEqual(self.f("t", "2026-10-11T00:00:00Z", self.hist, {}), ("A", "log"))
        self.assertEqual(self.f("t", "2026-09-01T00:00:00Z", self.hist, {}), ("A", "guess"))

    def test_no_log_at_all(self):
        self.assertEqual(self.f("t", "2026-10-11T00:00:00Z", [], {}), (None, "guess"))


class TestReadingOfAnAccountJustLeft(unittest.TestCase):
    """(v4.67, 2026-12-04) Alan Ravi Cherie's laptop moved from indigo (98%) to zinc; its next sample -
    zinc's 60% - was filed under indigo. Nobody used indigo after that, so no later indigo sample showed
    it was out of line: indigo showed a made-up new week at 60% until someone used it again."""

    def setUp(self):
        import db as sdb
        self.sdb = sdb
        self.dir = tempfile.mkdtemp()
        self.old = sdb.DB_PATH
        sdb.DB_PATH = os.path.join(self.dir, "t.db")
        sdb.init()
        self.c = sdb.connect()
        self.t = datetime(2026, 12, 4, 15, 22, tzinfo=UTC)

    def tearDown(self):
        self.c.close()
        self.sdb.DB_PATH = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def msgs(self, dev, acct, *minutes):
        self.sdb.insert_events(self.c, dev, [{"msg_id": "%s-%s-%d" % (dev, acct, m), "ts": self.sdb.iso(self.t + timedelta(minutes=m)),
                                              "usd": 0.5, "account_id": acct, "entrypoint": "claude-desktop", "acct_src": "log"}
                                             for m in minutes])
        self.c.commit()

    def rows(self, sd):
        t = self.t
        return [("indigo", t - timedelta(hours=9), "alan", 10.0, 94.0), ("indigo", t - timedelta(hours=3), "alan", 0.0, 98.0),
                ("indigo", t, "alan", 15.0, sd)]

    def test_the_sample_after_the_switch_is_left_out_even_with_nobody_on_the_account_after(self):
        self.msgs("alan", "indigo", -29, -40)
        self.msgs("alan", "zinco", 3, 10, 15, 25)              # 15:25 on: zinc
        self.assertEqual(spu.switched(self.c, self.rows(60.0)), {("indigo", self.t, "alan")})

    def test_a_real_reset_with_the_laptop_still_on_the_account_stays(self):
        self.msgs("alan", "indigo", 3, 10, 15)
        self.assertEqual(spu.switched(self.c, self.rows(2.0)), set())

    def test_a_small_drop_that_could_be_a_new_week_stays_unless_it_matches_the_other_account(self):
        self.msgs("alan", "zinco", 3, 10, 15)
        self.assertEqual(spu.switched(self.c, self.rows(8.0)), set())          # could be indigo's new week
        rows = self.rows(8.0) + [("zinco", self.t + timedelta(minutes=50), "alan", 3.0, 9.0)]
        rows.sort(key=lambda r: r[1])
        self.assertEqual(spu.switched(self.c, rows), {("indigo", self.t, "alan")})   # it is zinc's 8-9%

    def test_a_jump_up_stays(self):
        """Hadley's slate really hit 100% and then he moved to cobalt (at 89%)"""
        self.msgs("alan", "zinco", 3, 10, 15)
        self.assertEqual(spu.switched(self.c, self.rows(100.0)), set())

    def test_the_account_keeps_its_last_real_reading(self):
        self.msgs("alan", "zinco", 3, 10, 15)
        for aid, t, dev, fh, sd in self.rows(60.0):
            self.c.execute("INSERT INTO plan_usage(account_id, device_id, t, five_hour, seven_day, received_at) VALUES(?,?,?,?,?,?)",
                           (aid, dev, self.sdb.iso(t), fh, sd, self.sdb.iso(t)))
        self.c.commit()
        kept = [r for r in spu.load(self.c) if r[0] == "indigo"]
        self.assertEqual([r[4] for r in kept], [94.0, 98.0])


class TestAgentReadsTheDesktopApp(unittest.TestCase):

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="cum-pu-")
        self.d = os.path.join(self.home, "Claude")
        os.makedirs(os.path.join(self.d, "claude-code-sessions", "acct-a", "org-a"))
        os.makedirs(os.path.join(self.d, "claude-code-sessions", "acct-b", "org-shared"))
        os.makedirs(os.path.join(self.d, "claude-code-sessions", "acct-c", "org-shared"))
        ms = int(datetime(2026, 10, 17, 12, tzinfo=UTC).timestamp() * 1000)
        self.ms = ms
        data = {"version": 2, "samples": [
            {"t": ms, "org": "org-a", "u": {"fh": 10, "sd": 40}},
            {"t": ms + 900000, "org": "org-shared", "u": {"fh": 12, "sd": 41}},
            {"t": ms + 1800000, "org": "org-unknown", "u": {"fh": 1, "sd": 2}},
            {"t": ms + 2700000, "org": "org-a", "u": {"fh": 15, "xu": 0}},
            {"t": "bad"}]}
        with open(os.path.join(self.d, "plan-usage-history.json"), "w") as fh:
            json.dump(data, fh)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def test_samples_mapped_to_accounts(self):
        hist = [{"src": "desktop", "id": "acct-c", "at": "2026-10-17T11:00:00Z"}]
        ss = apu.samples(hist, d=self.d)
        self.assertEqual([(s["account_id"], s["seven_day"], s["five_hour"]) for s in ss],
                         [("acct-a", 40.0, 10.0), ("acct-c", 41.0, 12.0), ("acct-a", None, 15.0)])
        self.assertTrue(ss[0]["t"].startswith("2026-10-17T12:00:00"))

    def test_an_account_new_on_this_laptop_sharing_the_org_gets_its_own_sample(self):
        """(3.3.18) the org is on file under acct-a only, but the desktop app was signed in to acct-new (its first
        session here, no folder yet): the two share the org and the sample is acct-new's (Alan, 2026-12-04)"""
        hist = [{"src": "desktop", "id": "acct-new", "at": "2026-10-17T11:00:00Z"}]
        ss = apu.samples(hist, d=self.d)
        self.assertEqual([s["account_id"] for s in ss if s["seven_day"] == 40.0], ["acct-new"])

    def test_org_of_several_accounts_without_a_log_is_skipped(self):
        why = {}
        ss = apu.samples([], d=self.d, why=why)
        self.assertEqual([s["account_id"] for s in ss], ["acct-a", "acct-a"])
        self.assertEqual(why, {"shared_org": 1, "unknown_org": 1})         # told to the admin

    def session(self, acct, org, start, end, name="local_1.json"):
        with open(os.path.join(self.d, "claude-code-sessions", acct, org, name), "w") as fh:
            json.dump({"cliSessionId": name, "createdAt": start, "lastActivityAt": end, "title": "x"}, fh)

    def test_org_of_several_accounts_before_the_log_uses_the_session_going_then(self):
        # Aston, 2026-10-28: entries from before the install, his org filed under
        # two accounts - the account whose desktop session was going then
        h = 3600000
        self.session("acct-b", "org-shared", self.ms - 5 * h, self.ms - 2 * h)       # ended before the sample
        self.session("acct-c", "org-shared", self.ms, self.ms + 2 * h)              # going at the sample
        later = [{"src": "desktop", "id": "acct-b", "at": "2026-10-18T00:00:00Z"}]  # log starts later
        self.assertEqual([s["account_id"] for s in apu.samples(later, d=self.d)], ["acct-a", "acct-c", "acct-a"])
        # both accounts' sessions going then: still can't tell, skipped
        self.session("acct-b", "org-shared", self.ms - h, self.ms + 3 * h, "local_2.json")
        why = {}
        self.assertEqual([s["account_id"] for s in apu.samples(later, d=self.d, why=why)], ["acct-a", "acct-a"])
        self.assertEqual(why.get("shared_org"), 1)
        # the log, where it covers the time, still decides
        log = [{"src": "desktop", "id": "acct-b", "at": "2026-10-17T11:00:00Z"}]
        self.assertEqual([s["account_id"] for s in apu.samples(log, d=self.d)], ["acct-a", "acct-b", "acct-a"])

    def test_ship_sends_only_new_and_survives_an_old_server(self):
        meta = {}
        sent = []

        def post(url, payload, token):
            sent.append(payload)
            return {"ok": True}

        get = lambda c, k, d=None: meta.get(k, d)
        put = lambda c, k, v: meta.__setitem__(k, v)
        orig = apu.app_dir
        apu.app_dir = lambda: self.d
        try:
            r = apu.ship(None, "http://x", "tok", "dev", "lab", "pf", post, get, put)
            self.assertIn("2 sample(s)", r)
            self.assertEqual(len(sent[0]["samples"]), 2)
            self.assertEqual(json.loads(meta["plan_usage_skipped"]), {"shared_org": 1, "unknown_org": 1})   # status() reports it
            self.assertIsNone(apu.ship(None, "http://x", "tok", "dev", "lab", "pf", post, get, put))

            def old(url, payload, token):
                raise urllib.error.HTTPError(url, 404, "no", {}, None)
            meta.clear()
            r = apu.ship(None, "http://x", "tok", "dev", "lab", "pf", old, get, put)
            self.assertIn("404", r)
            self.assertNotIn("plan_usage_ms", meta)                # kept for later
        finally:
            apu.app_dir = orig

    def test_no_desktop_app_means_nothing(self):
        self.assertEqual(apu.samples([], d=os.path.join(self.home, "nothing")), [])



class TestFableReset(unittest.TestCase):
    """(v4.68) a Fable reset someone redeemed: a Fable reading lower than the week's high starts the week again"""

    def test_a_lower_reading_after_the_limit_clears_it(self):
        import importlib
        sys.path.insert(0, os.path.join(ROOT, "server"))
        fable = importlib.import_module("fable")
        t0 = datetime(2026, 12, 1, 13, tzinfo=UTC)
        use = [(t0 + timedelta(hours=h), 10.0, "lap") for h in (2, 5, 9, 30, 31)]
        rd = [{"at": t0 + timedelta(hours=10), "percent": 100.0, "device": "lap", "resets_at": None, "source": "notice"},
              {"at": t0 + timedelta(hours=29), "percent": 5.0, "device": None, "resets_at": None, "source": "typed"}]
        w = fable._week(use, {("lap", "fable"): 5}, rd, t0, t0 + timedelta(days=7), True, True, set(), "_removed")
        self.assertFalse(w["limit"])
        self.assertEqual((w["reset_from"], w["reported"]), (100.0, 5.0))
        self.assertTrue(w["reset_at"].startswith("2026-12-02T18"))
        self.assertGreater(w["account"], 5.0)                              # the use after the reset counts on top
        self.assertLess(w["account"], 100.0)


if __name__ == "__main__":
    unittest.main()
