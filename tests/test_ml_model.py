"""The learned models' inputs: nothing from the future, and the DC adjustment."""
from __future__ import annotations

import importlib.util
import os
import sqlite3
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import ml_model as M  # noqa: E402

FIELDS = [s for s in M.STATS if s != "points"]


def season(rows, name="2025-26"):
    """A Season from (code, gw, fixture, pos, minutes, points, dc) rows."""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE player_gw_hist (season, element_code, gw, fixture_id, pos, "
                f"value, selected, defensive_contribution, total_points, {', '.join(FIELDS)})")
    zeros = [0] * (len(FIELDS) - 1)
    con.executemany(
        f"INSERT INTO player_gw_hist VALUES ({','.join('?' * (9 + len(FIELDS)))})",
        [(name, code, gw, fid, pos, 50 + gw, 100, dc, points, minutes, *zeros)
         for code, gw, fid, pos, minutes, points, dc in rows])
    got = M.Season(con, name)
    con.close()
    return got


DEF = {"id": 1, "element_type": 2}
PAST = [(1, 1, 11, "DEF", 90, 8, 12), (1, 2, 21, "DEF", 90, 2, 3)]


class TestInputs(unittest.TestCase):
    def test_the_target_match_does_not_change_the_inputs(self):
        a = season(PAST + [(1, 3, 31, "DEF", 90, 15, 20)]).players([DEF], 3)[1]
        b = season(PAST + [(1, 3, 31, "DEF", 0, 0, 0)]).players([DEF], 3)[1]
        np.testing.assert_array_equal(a, b)
        self.assertEqual(len(a), len(M.PLAYER))

    def test_recent_minutes_and_price(self):
        got = dict(zip(M.PLAYER, season(
            PAST + [(1, 3, 31, "DEF", 0, 0, 0), (1, 4, 41, "DEF", 90, 9, 0)])
            .players([DEF], 4)[1]))
        self.assertEqual((got["min_last"], got["min_last3"]), (0, 60))
        self.assertEqual(got["weeks_since_played"], 1)
        self.assertEqual(got["price"], 54, "the price at the deadline itself")


class TestLiveSeason(unittest.TestCase):
    def test_doubles_are_split_and_blanks_left_out(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE elements (id, team_id)")
        con.execute("INSERT INTO elements VALUES (1, 7)")
        con.execute("CREATE TABLE player_gw (element_id, gw, team_id, "
                    f"defensive_contribution, total_points, {', '.join(FIELDS)})")
        con.execute("CREATE TABLE player_gw_hist (season, element_code, total_points, "
                    "minutes)")
        con.execute("INSERT INTO player_gw_hist VALUES ('2025-26', 900, 60, 1800)")
        zeros = [0] * (len(FIELDS) - 1)
        con.executemany(
            f"INSERT INTO player_gw VALUES ({','.join('?' * (5 + len(FIELDS)))})",
            [(1, 1, 7, 0, 2, 90, *zeros),
             (1, 2, 7, 0, 0, 0, *zeros),           # no match that week
             (1, 3, 7, 0, 10, 180, *zeros)])       # two
        boot = {"elements": [{"id": 1, "code": 900, "element_type": 2, "now_cost": 45,
                              "selected_by_percent": "12.0"}]}
        got = M.LiveSeason(con, boot, [
            {"event": 1, "team_h": 7, "team_a": 8}, {"event": 3, "team_h": 7, "team_a": 8},
            {"event": 3, "team_h": 9, "team_a": 7}], "2026-27")
        row = dict(zip(M.PLAYER, got.players([DEF], 4)[1]))
        self.assertEqual(got.before(1, 4)[:, 4].tolist(), [90, 90, 90])
        self.assertEqual((row["form3"], row["price"], row["owned"]), (4, 45, 0.12))
        self.assertEqual(row["prev_points_90"], 3)


class TestDefensiveContributions(unittest.TestCase):
    def test_taken_out_of_the_target_only_when_they_score(self):
        self.assertEqual(season(PAST).points, {(1, 11): 6, (1, 21): 2})
        self.assertEqual(season(PAST, "2024-25").points, {(1, 11): 8, (1, 21): 2})

    def test_added_back_as_an_expected_rate(self):
        # one hit in two games, his position's rate too
        self.assertAlmostEqual(season(PAST).dc_points([DEF], 3)[1], 1.0)
        self.assertEqual(season(PAST, "2024-25").dc_points([DEF], 3)[1], 0.0)


class TestGather(unittest.TestCase):
    def test_a_double_gameweek_adds_up_and_nothing_is_negative(self):
        self.assertEqual(M.gather([(1, 5), (1, 5), (2, 5), (1, 6)], [2.0, 3.0, -0.5, 1.0]),
                         {5: {1: 5.0, 2: 0.0}, 6: {1: 1.0}})


@unittest.skipUnless(importlib.util.find_spec("sklearn"), "scikit-learn not installed")
class TestModels(unittest.TestCase):
    def test_each_learns_a_simple_rule_with_gaps_in_the_data(self):
        rng = np.random.default_rng(1)
        X = rng.normal(size=(3000, len(M.ALL)))
        y = 2.0 * X[:, 0]
        X[::7, 3] = np.nan
        for name in M.MODELS:
            with self.subTest(name):
                p = M.Fitted(name, "stats", X, y).predict(X)
                self.assertGreater(np.corrcoef(p, y)[0, 1], 0.95)


if __name__ == "__main__":
    unittest.main()
