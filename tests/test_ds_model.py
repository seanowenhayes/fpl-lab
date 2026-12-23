"""DS model mechanics and the no-leakage guarantee of its backtest."""
from __future__ import annotations

import contextlib
import io
import os
import sqlite3
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import ds_model as D  # noqa: E402

PG_COLS = """
    element_id INTEGER, gw INTEGER, minutes INTEGER, starts INTEGER,
    total_points INTEGER, goals_scored INTEGER, assists INTEGER,
    clean_sheets INTEGER, goals_conceded INTEGER, saves INTEGER,
    bonus INTEGER, bps INTEGER, expected_goals REAL, expected_assists REAL,
    defensive_contribution INTEGER, yellow_cards INTEGER, red_cards INTEGER,
    penalties_missed INTEGER
"""


def pg_row(eid, gw, minutes=90, points=6, goals=0, xg=0.4):
    return (eid, gw, minutes, int(minutes >= 60), points, goals, 0, 0, 1, 0,
            2, 10, xg, 0.1, 2, 0, 0, 0)


class TestAggregateNoLeakage(unittest.TestCase):
    """The replay must cut player rates at the target deadline."""

    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute(f"CREATE TABLE player_gw ({PG_COLS})")
        rows = [pg_row(1, gw, points=2, goals=0) for gw in (1, 2, 3)]
        rows.append(pg_row(1, 4, minutes=999, points=99, goals=9, xg=9.9))
        self.con.executemany("INSERT INTO player_gw VALUES "
                             "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        self.con.commit()

    def tearDown(self):
        self.con.close()

    def test_future_gameweek_is_not_summed(self):
        g = D.aggregate_player_stats(self.con, before_gw=4).set_index("element_id")
        self.assertEqual(g.loc[1, "mins"], 270)
        self.assertEqual(g.loc[1, "goals"], 0)
        self.assertAlmostEqual(g.loc[1, "xg"], 1.2)

    def test_team_games_count_only_finished_prior_fixtures(self):
        self.con.executescript("""
            CREATE TABLE fixtures (id INTEGER PRIMARY KEY, event INTEGER,
                                   team_h INTEGER, team_a INTEGER,
                                   finished INTEGER);
        """)
        self.con.executemany("INSERT INTO fixtures VALUES (?,?,?,?,?)",
                             [(1, 1, 1, 2, 1), (2, 2, 1, 2, 1),
                              (3, 3, 1, 2, 0), (4, 4, 1, 2, 1)])
        self.assertEqual(D.team_games_played(self.con, before_gw=4), {1: 2, 2: 2})


class TestAvailability(unittest.TestCase):
    """Backtests assume everyone is fit; the live path honours the injury flag."""

    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript(f"""
            CREATE TABLE elements (
                id INTEGER PRIMARY KEY, code INTEGER, team_id INTEGER,
                element_type INTEGER, web_name TEXT, now_cost INTEGER,
                total_points INTEGER, form REAL, selected_by_percent REAL,
                status TEXT, news TEXT, chance_of_playing_next_round INTEGER,
                penalties_order INTEGER);
            CREATE TABLE teams (id INTEGER PRIMARY KEY, short_name TEXT);
            CREATE TABLE player_gw ({PG_COLS});
            CREATE TABLE player_gw_hist (
                season TEXT, element_code INTEGER, gw INTEGER, fixture_id INTEGER,
                minutes INTEGER, starts INTEGER, total_points INTEGER,
                goals_scored INTEGER, assists INTEGER, clean_sheets INTEGER,
                goals_conceded INTEGER, saves INTEGER, bonus INTEGER, bps INTEGER,
                expected_goals REAL, expected_assists REAL,
                defensive_contribution INTEGER, yellow_cards INTEGER,
                red_cards INTEGER, penalties_missed INTEGER);
            CREATE TABLE fixtures (id INTEGER PRIMARY KEY, event INTEGER,
                                   team_h INTEGER, team_a INTEGER,
                                   team_h_score INTEGER, team_a_score INTEGER,
                                   finished INTEGER);
        """)
        self.con.executemany("INSERT INTO teams VALUES (?,?)",
                             [(1, "ARS"), (2, "CHE")])
        self.con.executemany(
            "INSERT INTO elements VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(1, 101, 1, 3, "Injured", 80, 20, 4.0, 10.0, "i", "knock", 0, 1),
             (2, 102, 1, 3, "Fit", 80, 20, 4.0, 10.0, "a", None, None, 2)])
        rows = [pg_row(eid, gw) for eid in (1, 2) for gw in (1, 2, 3)]
        self.con.executemany("INSERT INTO player_gw VALUES "
                             "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        self.con.executemany(
            "INSERT INTO fixtures VALUES (?,?,?,?,?,?,?)",
            [(gw, gw, 1, 2, 2, 1, 1) for gw in (1, 2, 3)])
        self.con.commit()

    def tearDown(self):
        self.con.close()

    def test_injured_player_is_zeroed_live_but_not_in_backtest(self):
        live = D.build_player_table(self.con, before_gw=4).set_index("id")
        self.assertEqual(live.loc[1, "exp_min"], 0.0)
        self.assertGreater(live.loc[2, "exp_min"], 0.0)

        replay = D.build_player_table(self.con, before_gw=4,
                                      assume_fit=True).set_index("id")
        self.assertGreater(replay.loc[1, "exp_min"], 0.0)
        self.assertAlmostEqual(replay.loc[1, "exp_min"],
                               replay.loc[2, "exp_min"], places=9)

    def test_defensive_contributions_pay_only_from_the_season_with_the_rule(self):
        def chance(year):
            self.con.executescript(f"""
                DROP TABLE IF EXISTS events;
                CREATE TABLE events (deadline_time TEXT);
                INSERT INTO events VALUES ('{year}-08-15T17:30:00Z');""")
            return D.build_player_table(self.con, before_gw=4).set_index("id").loc[
                2, "dc_prob"]
        self.assertEqual(chance(2024), 0.0)
        self.assertGreater(chance(2025), 0.0)


class FakeTeamModel:
    league_avg = 1.4

    def lambdas(self, home, away):
        return 1.5, 1.0


def player_row(pid, team_id, pos=3):
    return {"id": pid, "team_id": team_id, "pos": pos, "exp_min": 90.0,
            "pany": 1.0, "p60": 1.0, "goal_rate": 0.2, "assist_rate": 0.1,
            "bonus_rate": 0.1, "saves_rate": 0.0, "dc_prob": 0.5,
            "yellow_rate": 0.1, "red_rate": 0.0, "pensmiss_rate": 0.0,
            "pen_pts": 0.0}


class TestProjection(unittest.TestCase):
    def test_blank_team_projects_zero_and_double_gameweek_doubles(self):
        players = pd.DataFrame([player_row(10, 1), player_row(20, 3)])
        one = pd.DataFrame([{"event": 5, "team_h": 1, "team_a": 2}])
        two = pd.DataFrame([{"event": 5, "team_h": 1, "team_a": 2},
                            {"event": 5, "team_h": 1, "team_a": 2}])
        single, _ = D.project_players(players, FakeTeamModel(), one, [5])
        double, _ = D.project_players(players, FakeTeamModel(), two, [5])
        self.assertGreater(single[10][5], 0.0)
        self.assertAlmostEqual(double[10][5], 2 * single[10][5], places=9)
        self.assertEqual(single[20][5], 0.0)


class TestSimulationCoherence(unittest.TestCase):
    """Each Monte Carlo draw must be a match that could actually happen."""

    FIX = [(5, 2, True)]

    def draws(self, row, n=40000, seed=1):
        import numpy as np
        return D.simulate_draws(row, FakeTeamModel(), self.FIX, n,
                                np.random.default_rng(seed))

    def test_mean_matches_analytical_projection_for_a_rotation_player(self):
        # plays 60% of the time, starts 40%: exp_min = 90*.4 + 25*.2 = 41
        row = dict(player_row(10, 1), pany=0.6, p60=0.4, exp_min=41.0)
        fx = pd.DataFrame([{"event": 5, "team_h": 1, "team_a": 2}])
        proj, _ = D.project_players(pd.DataFrame([row]), FakeTeamModel(), fx, [5])
        self.assertAlmostEqual(self.draws(row).mean(), proj[10][5], delta=0.05)

    def test_player_who_does_not_play_scores_nothing(self):
        import numpy as np
        row = dict(player_row(10, 1), pany=0.5, p60=0.5, exp_min=45.0,
                   yellow_rate=0.0, red_rate=0.0, pen_pts=0.0)
        t = self.draws(row)
        # half the draws he does not play; none of those may carry points
        self.assertAlmostEqual(float(np.mean(t == 0)), 0.5, delta=0.05)
        self.assertTrue(np.all(t >= 0))

    def test_defender_cannot_keep_a_clean_sheet_and_concede(self):
        import numpy as np
        row = dict(player_row(10, 1, pos=2), goal_rate=0.0, assist_rate=0.0,
                   bonus_rate=0.0, dc_prob=0.0, yellow_rate=0.0)
        t = self.draws(row)
        # always starts: 2 appearance + 4 CS = 6, else 2 - floor(conceded/2).
        # An independent CS draw would produce 5 (CS and conceded two).
        self.assertTrue(set(np.unique(t)) <= {6.0, 2.0, 1.0, 0.0, -1.0, -2.0, -3.0})
        self.assertAlmostEqual(float(np.mean(t == 6)), np.exp(-1.0), delta=0.01)


class TestSeasons(unittest.TestCase):
    def test_previous_seasons_exclude_the_one_in_progress(self):
        con = sqlite3.connect(":memory:")
        con.executescript("""
            CREATE TABLE events (id INTEGER, deadline_time TEXT);
            INSERT INTO events VALUES (1, '2026-08-21T17:30:00Z');
            CREATE TABLE player_gw_hist (season TEXT);
            INSERT INTO player_gw_hist VALUES ('2024-25'), ('2025-26'), ('2026-27');
        """)
        try:
            self.assertEqual(D.current_season(con), "2026-27")
            self.assertEqual(D.previous_seasons(con, 2), ["2025-26", "2024-25"])
        finally:
            con.close()


class TestBacktestCli(unittest.TestCase):
    def test_missing_history_says_how_to_fix_it(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE player_gw (gw INTEGER)")
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = D.backtest(con)
        finally:
            con.close()
        self.assertEqual(rc, 1)
        self.assertIn("ingest_history", err.getvalue())


if __name__ == "__main__":
    unittest.main()
