"""Live-tool bugs: availability by gameweek, chip windows, hit break-even."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import build_db as B  # noqa: E402
import chips as C  # noqa: E402
import journal as J  # noqa: E402
import projection as P  # noqa: E402
import transfers as T  # noqa: E402

EVENTS = [{"id": 17, "is_next": True, "deadline_time": "2026-12-26T11:00:00Z"},
          {"id": 18, "is_next": False, "deadline_time": "2026-12-29T18:00:00Z"},
          {"id": 19, "is_next": False, "deadline_time": "2027-01-01T18:30:00Z"},
          {"id": 21, "is_next": False, "deadline_time": "2027-01-16T11:00:00Z"}]


def flagged(chance, news, status="i"):
    return {"chance_of_playing_next_round": chance, "news": news, "status": status}


class TestAvailabilityByGameweek(unittest.TestCase):
    def avail(self, e):
        return [P.availability(e, P.gameweek_clock(EVENTS, gw))
                for gw in (17, 18, 19, 21)]

    def test_a_suspension_ends_on_its_date(self):
        self.assertEqual(self.avail(flagged(0, "Suspended until 30 Dec", "s")),
                         [0.0, 0.0, 1.0, 1.0])

    def test_a_return_date_in_january_is_next_year(self):
        self.assertEqual(self.avail(flagged(0, "Ankle injury - Expected back 16 Jan")),
                         [0.0, 0.0, 0.0, 1.0])

    def test_a_percentage_is_about_next_week_only(self):
        self.assertEqual(self.avail(flagged(75, "Knock - 75% chance of playing", "d")),
                         [0.75, 1.0, 1.0, 1.0])

    def test_no_date_means_no_return(self):
        self.assertEqual(self.avail(flagged(0, "Knee injury - Unknown return date")),
                         [0.0] * 4)

    def test_a_departed_player_never_returns(self):
        self.assertEqual(self.avail(flagged(
            0, "Has joined Al Hilal - Expected back 1 Jan", "u")), [0.0] * 4)

    def test_without_a_clock_nothing_changes(self):
        self.assertEqual(P.availability(flagged(25, "Suspended until 30 Dec")), 0.25)


BOOT = [{"name": n, "start_event": a, "stop_event": b}
        for n in ("wildcard", "freehit", "bboost", "3xc") for a, b in ((1, 19), (20, 38))]


class TestChipSets(unittest.TestCase):
    first_half = {"bboost": "played@2", "3xc": "played@16",
                  "wildcard": "played@6", "freehit": "available"}

    def test_the_first_set_reads_as_before(self):
        self.assertEqual(C.in_gameweek(self.first_half, BOOT, 17), self.first_half)

    def test_a_new_set_is_unplayed_whatever_happened_to_the_first(self):
        self.assertEqual(set(C.in_gameweek(self.first_half, BOOT, 20).values()),
                         {"available"})

    def test_two_entries_of_one_chip_do_not_overwrite_each_other(self):
        rows = C.from_payload([
            {"name": "3xc", "status_for_entry": "played", "played_by_entry": [16]},
            {"name": "3xc", "status_for_entry": "played", "played_by_entry": [24]}])
        self.assertEqual(C.in_gameweek(rows, BOOT, 17)["3xc"], "played@16")
        self.assertEqual(C.in_gameweek(rows, BOOT, 26)["3xc"], "played@24")

    def test_explicit_windows_are_used(self):
        rows = C.from_payload([
            {"name": "3xc", "status_for_entry": "unavailable", "played_by_entry": [],
             "start_event": 20, "stop_event": 38},
            {"name": "3xc", "status_for_entry": "available", "played_by_entry": [],
             "start_event": 1, "stop_event": 19}])
        self.assertEqual(C.in_gameweek(rows, BOOT, 17)["3xc"], "available")
        self.assertTrue(C.in_gameweek(rows, BOOT, 20)["3xc"].startswith("blocked"))

    def test_the_window_end_follows_the_set(self):
        self.assertEqual(C.window_end(BOOT, 17), 19)
        self.assertEqual(C.window_end(BOOT, 20), 38)


class TestSquadWithoutSnapshot(unittest.TestCase):
    """A fresh clone has no snapshot, so the squad comes from the public picks."""

    def test_entry_defaults_to_the_config_file(self):
        asked = []

        def get(path):
            asked.append(path)
            if path == "/bootstrap-static/":
                return {"events": [{"id": 1, "finished": True}, {"id": 2, "finished": False}]}
            if path.endswith("/transfers/"):
                return []
            return {"entry_history": {"bank": 5}, "picks": [{"element": 9}]}

        with tempfile.TemporaryDirectory() as d:
            config = os.path.join(d, ".fpl.json")
            with open(config, "w") as fh:
                fh.write('{"entry_id": 77}')
            with mock.patch.object(P, "SNAPSHOT", os.path.join(d, "none.json")), \
                    mock.patch.object(P, "ENTRY_FILE", config), \
                    mock.patch.object(P, "get", get):
                squad, bank, _paid, meta = P.load_squad(None)
        self.assertIn("/entry/77/event/1/picks/", asked)
        self.assertEqual((squad, bank), ([9], 5))
        self.assertIsNone(meta["ft"])


class TestBreakEven(unittest.TestCase):
    def test_the_hit_is_divided_by_the_gain_before_the_hit(self):
        """-8 for +2.40/GW is repaid in 3.3 gameweeks, not 8 / 0.40 = 20."""
        self.assertAlmostEqual(T.break_even(2, 2.40), 8 / 2.40)

    def test_no_gain_never_repays(self):
        self.assertEqual(T.break_even(1, 0.0), float("inf"))


class TestOddsRefresh(unittest.TestCase):
    def fetch(self, code, age_days, fail=False):
        with tempfile.TemporaryDirectory() as d:
            fp = os.path.join(d, f"{code}_E0.csv")
            with open(fp, "w") as fh:
                fh.write("old" * 500)
            then = time.time() - age_days * 86400
            os.utime(fp, (then, then))
            resp = mock.MagicMock()
            resp.__enter__.return_value.read.return_value = b"new" * 500
            opener = mock.Mock(side_effect=OSError if fail else None,
                               return_value=resp)
            with mock.patch.object(B, "CACHE", d), \
                    mock.patch.object(B.urllib.request, "urlopen", opener):
                B.fetch_odds(code)
            with open(fp) as fh:
                return fh.read(3)

    def test_only_the_current_season_goes_stale(self):
        self.assertEqual(self.fetch(B.ODDS_SEASONS[-1], 3), "new")
        self.assertEqual(self.fetch(B.ODDS_SEASONS[-1], 0), "old")
        self.assertEqual(self.fetch(B.ODDS_SEASONS[0], 300), "old")

    def test_a_failed_refresh_keeps_the_old_file(self):
        self.assertEqual(self.fetch(B.ODDS_SEASONS[-1], 3, fail=True), "old")


class Row(dict):
    """An API record: any field a test does not care about is 0."""

    def __missing__(self, key):
        return 0


class TestRebuildUsesXg(unittest.TestCase):
    def test_stored_projections_match_the_live_ones(self):
        """The rebuild projects before it commits, so it must read its own xG.
        Without that it fitted goals instead, and fpl.db disagreed with every tool."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db, journal = (os.path.join(tmp.name, n) for n in ("fpl.db", "journal.db"))
        teams = [Row(id=i, code=i, short_name=f"C{i}", name=f"C{i}", form="")
                 for i in (1, 2)]
        elements = [Row(id=i, code=i, team=t, element_type=pos, minutes=360, status="a",
                        total_points=20, form="3.0", web_name=str(i), news="",
                        chance_of_playing_next_round=None)
                    for i, (t, pos) in enumerate([(1, 2), (1, 4), (2, 2), (2, 4)], 1)]
        events = [Row(id=g, name="", finished=g < 5, is_next=g == 5, is_current=g == 4,
                      deadline_time=f"2026-09-{g:02d}T11:00:00Z") for g in range(1, 6)]
        fixtures = [Row(id=g, event=g, team_h=1, team_a=2, finished=g < 5,
                        team_h_score=0, team_a_score=3, kickoff_time="")
                    for g in range(1, 6)]
        live = {"elements": [{"id": i, "stats": {"minutes": 90, "expected_goals": xg},
                              "explain": []} for i, xg in
                             ((1, "0.5"), (2, "2.0"), (3, "0.1"), (4, "0.2"))]}
        boot = {"teams": teams, "elements": elements, "events": events, "chips": []}

        def get(path, *a, **kw):
            return boot if "bootstrap" in path else live if "live" in path else fixtures
        with mock.patch.object(B, "DB", db), mock.patch.object(P, "DB", db), \
                mock.patch.object(J, "JOURNAL", journal), \
                mock.patch.object(B, "get", get), \
                mock.patch.object(B, "fetch_odds", side_effect=OSError), \
                mock.patch.object(B, "SNAPSHOT", os.path.join(tmp.name, "none")):
            B.build(verbose=False)
            want = P.project(boot, fixtures, 5)[0]
            goals = P.project(boot, fixtures, 5, xg={})[0]
        con = sqlite3.connect(db)
        self.addCleanup(con.close)
        got = dict(con.execute("SELECT element_id, proj FROM player_proj"))
        self.assertEqual(got, want)
        self.assertNotEqual(got, goals)


if __name__ == "__main__":
    unittest.main()
