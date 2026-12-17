"""Rule fixes from 2026-12: formations, keeper captains, a player's club per
gameweek (research/squad.py, planner.py, build_db.py, projection.py)."""
from __future__ import annotations

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import backtest as B  # noqa: E402
import build_db as BD  # noqa: E402
import planner as PL  # noqa: E402
import projection as F  # noqa: E402
import squad as S  # noqa: E402


def pl(pid, pos, proj):
    return {"id": pid, "pos": pos, "proj": proj, "cost": 50, "club": pid}


class TestFormations(unittest.TestCase):
    def test_the_official_rule_gives_eight_formations(self):
        """1 GK, at least 3 DEF, 2 MID and 1 FWD, within a 5/5/3 squad."""
        want = {(d, m, f) for d in range(3, 6) for m in range(2, 6)
                for f in range(1, 4) if d + m + f == 10}
        self.assertEqual(set(S.FORMATIONS), want)
        self.assertIn((5, 2, 3), S.FORMATIONS)

    def test_selection_leaves_out_5_2_3(self):
        """It lost the decision replay; the model never picks it."""
        squad = ([pl(1, S.GK, 1)] + [pl(10 + i, S.DEF, 6) for i in range(5)]
                 + [pl(20 + i, S.MID, 1) for i in range(5)]
                 + [pl(30 + i, S.FWD, 6) for i in range(3)])
        self.assertNotEqual(S.best_xi(squad).formation, (5, 2, 3))


class TestKeeperCaptain(unittest.TestCase):
    def squad(self):
        return ([pl(1, S.GK, 9.0), pl(2, S.GK, 1.0)]
                + [pl(10 + i, S.DEF, 3.0) for i in range(5)]
                + [pl(20 + i, S.MID, 3.0 + i / 10) for i in range(5)]
                + [pl(30 + i, S.FWD, 3.0) for i in range(3)])

    def test_the_armband_skips_a_keeper(self):
        self.assertFalse(S.CAPTAIN_GK)
        xi = S.best_xi(self.squad())
        self.assertNotEqual(xi.captain["pos"], S.GK)
        self.assertEqual(xi.captain["id"], 24)

    def test_the_switch_still_allows_it(self):
        S.CAPTAIN_GK = True
        try:
            self.assertEqual(S.best_xi(self.squad()).captain["id"], 1)
        finally:
            S.CAPTAIN_GK = False

    def test_the_planner_never_captains_a_keeper(self):
        sq = self.squad()
        players = {p["id"]: {"pos": p["pos"], "club": p["id"], "price": 50}
                   for p in sq}
        proj = {p["id"]: [p["proj"]] * 2 for p in sq}
        res = PL.plan(players, proj, [p["id"] for p in sq], 0, {}, 1, 2,
                      decay=1.0, bench_weight=0.0)
        for wk in res["weeks"]:
            self.assertEqual(wk["captain"], 24)


class TestGameweekClubs(unittest.TestCase):
    """The live endpoint names the fixture, not the player's side."""
    # club 1 plays 2, 3, 4, 5 in GW1-4; club 9 plays 1, 6, 7 in GW5-7
    sides = {11: (1, 2), 12: (3, 1), 13: (1, 4), 14: (5, 1),
             15: (9, 1), 16: (6, 9), 17: (9, 7)}

    def test_a_mover_keeps_his_old_club_even_against_his_new_one(self):
        rows = [(7, gw, [f]) for gw, f in zip(range(1, 8), range(11, 18))]
        # player 7 was at club 1 until GW4 and is at club 9 now. GW5 is club 9
        # v club 1: he had moved by then, which his GW6-7 games say.
        out = BD.gameweek_clubs(rows, self.sides, {7: 9})
        self.assertEqual([out[(7, gw)] for gw in range(1, 5)], [1, 1, 1, 1])
        self.assertEqual([out[(7, gw)] for gw in range(6, 8)], [9, 9])

    def test_an_early_game_against_the_future_club(self):
        sides = {21: (1, 9), 22: (1, 2), 23: (3, 1), 24: (9, 4), 25: (5, 9)}
        rows = [(8, 1, [21]), (8, 2, [22]), (8, 3, [23]), (8, 4, [24]),
                (8, 5, [25])]
        out = BD.gameweek_clubs(rows, sides, {8: 9})
        self.assertEqual(out[(8, 1)], 1)     # not 9, his club today

    def test_a_double_gameweek_is_the_shared_side(self):
        out = BD.gameweek_clubs([(3, 1, [11, 12])], self.sides, {3: 99})
        self.assertEqual(out[(3, 1)], 1)

    def test_a_lone_game_goes_to_the_club_today(self):
        out = BD.gameweek_clubs([(4, 1, [11])], self.sides, {4: 2})
        self.assertEqual(out[(4, 1)], 2)


class TestClubPerGameweekInTheModel(unittest.TestCase):
    """Team xG and the backtest's fixtures follow player_gw.team_id."""

    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript("""
            CREATE TABLE elements (id INTEGER PRIMARY KEY, team_id INTEGER,
                                   element_type INTEGER);
            CREATE TABLE player_gw (element_id INTEGER, gw INTEGER,
                total_points INTEGER, minutes INTEGER, expected_goals REAL,
                team_id INTEGER);
            CREATE TABLE fixtures (id INTEGER PRIMARY KEY, event INTEGER,
                team_h INTEGER, team_a INTEGER, finished INTEGER);
            INSERT INTO elements VALUES (1, 3, 4), (2, 2, 4);
            -- player 1 scored 0.9 xG for club 1 in GW1, then moved to club 3
            INSERT INTO player_gw VALUES (1, 1, 5, 90, 0.9, 1),
                                         (2, 1, 2, 90, 0.4, 2);
            INSERT INTO fixtures VALUES (100, 1, 1, 2, 1);
        """)

    def tearDown(self):
        self.con.close()

    def test_team_xg_credits_the_club_he_played_for(self):
        self.assertEqual(F.team_xg_by_fixture(self.con), {100: (0.9, 0.4)})

    def test_the_backtest_uses_the_club_at_the_time(self):
        snap = {e["id"]: e for e in B.snapshot_before(self.con, 2)}
        self.assertEqual(snap[1]["team"], 1)

    def test_an_old_database_without_the_column_still_works(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE player_gw (element_id INTEGER, gw INTEGER)")
        self.assertEqual(F.gw_club(con), "e.team_id")
        con.close()


if __name__ == "__main__":
    unittest.main()
