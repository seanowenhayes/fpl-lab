"""Projection mechanics and the no-leakage guarantee of the backtest."""
from __future__ import annotations

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import backtest as B  # noqa: E402
import fernandes_2for1 as F  # noqa: E402


class FakeRatings:
    """predict() returns fixed goal expectancies, so the maths is checkable."""

    def __init__(self, home_goals=1.5, away_goals=1.0):
        self.hg, self.ag = home_goals, away_goals

    def predict(self, home, away):
        return self.hg, self.ag


def fixture(home, away, event=5):
    return {"event": event, "team_h": home, "team_a": away,
            "team_h_score": None, "team_a_score": None, "finished": False}


def element(eid, team, pos, minutes=900, points=90, form=None):
    return {"id": eid, "team": team, "element_type": pos, "minutes": minutes,
            "total_points": points, "status": "a",
            "chance_of_playing_next_round": None, "form": form}


class TestProjection(unittest.TestCase):
    def setUp(self):
        self.short = {1: "ARS", 2: "CHE", 3: "EVE"}
        self.rat = FakeRatings()
        self.fixtures = [fixture(1, 2), fixture(3, 2)]
        self.elements = [
            element(10, 1, F.DEF), element(11, 1, F.DEF),
            element(20, 3, F.MID), element(21, 3, F.MID),
        ]
        self.team_games = {1: 5, 2: 5, 3: 5}

    def proj(self, **kw):
        out, *_ = F.project_with(self.rat, self.short, self.elements, self.fixtures,
                                 5, team_games=self.team_games, **kw)
        return out

    def test_single_fixture_is_positive_for_players_with_a_game(self):
        proj = self.proj()
        self.assertGreater(proj[10], 0)
        self.assertGreater(proj[20], 0)

    def test_double_gameweek_doubles_the_base(self):
        """A team playing twice must project roughly twice one fixture's points."""
        single = self.proj()
        doubled = F.project_with(
            self.rat, self.short, self.elements,
            self.fixtures + [fixture(1, 3)], 5, team_games=self.team_games)[0]
        # ARS (team 1) now has two fixtures; their players should gain
        ratio = doubled[10] / single[10]
        self.assertGreater(ratio, 1.5)

    def test_blank_team_projects_zero(self):
        proj = F.project_with(self.rat, self.short, self.elements,
                              [fixture(1, 2)], 5, team_games=self.team_games)[0]
        self.assertEqual(proj[20], 0.0)

    def test_doubtful_player_is_scaled_by_chance_of_playing(self):
        fit = self.proj()
        doubtful = dict(self.elements[0])
        doubtful["status"] = "d"
        doubtful["chance_of_playing_next_round"] = 75
        out = F.project_with(self.rat, self.short,
                             [doubtful] + self.elements[1:],
                             self.fixtures, 5, team_games=self.team_games)[0]
        self.assertAlmostEqual(out[10] / fit[10], 0.75, places=6)

    def test_form_blend_pulls_projection_toward_recent_form(self):
        base = self.proj()[10]
        with_form = F.project_with(
            self.rat, self.short,
            [dict(self.elements[0], form=base * 0.0)] + self.elements[1:],
            self.fixtures, 5, team_games=self.team_games)[0][10]
        # form 0 must lower the projection by exactly the blend weight
        self.assertAlmostEqual(with_form / base, 1.0 - F.FORM_BLEND, places=6)

    def test_no_blend_before_three_team_games(self):
        e = [dict(self.elements[0], form=0.0)] + self.elements[1:]
        out = F.project_with(self.rat, self.short, e, self.fixtures, 5,
                             team_games={1: 2, 2: 2, 3: 2})[0]
        self.assertGreater(out[10], 0.0, "early season must not be halved by form=0")


class TestNoLeakage(unittest.TestCase):
    """The backtest must never see the gameweek it is predicting."""

    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript("""
            CREATE TABLE elements (id INTEGER PRIMARY KEY, team_id INTEGER,
                                   element_type INTEGER);
            CREATE TABLE player_gw (element_id INTEGER, gw INTEGER,
                                    total_points INTEGER, minutes INTEGER);
            CREATE TABLE fixtures (id INTEGER PRIMARY KEY, event INTEGER,
                                   team_h INTEGER, team_a INTEGER,
                                   team_h_score INTEGER, team_a_score INTEGER,
                                   finished INTEGER);
        """)
        self.con.executemany("INSERT INTO elements VALUES (?,?,?)",
                             [(1, 1, 3), (2, 1, 3), (3, 2, 2)])
        # three finished gameweeks, then the target gameweek 4
        rows = [(1, 1, 2, 90), (1, 2, 3, 90), (1, 3, 4, 90),
                (2, 1, 0, 0), (2, 2, 0, 0), (2, 3, 0, 0),
                (3, 1, 6, 90), (3, 2, 6, 90), (3, 3, 6, 90),
                (1, 4, 99, 90)]          # the future: must never be summed
        self.con.executemany("INSERT INTO player_gw VALUES (?,?,?,?)", rows)
        self.con.executemany(
            "INSERT INTO fixtures VALUES (?,?,?,?,?,?,?)",
            [(1, 1, 1, 2, 2, 0, 1), (2, 2, 1, 2, 3, 1, 1),
             (3, 3, 2, 1, 0, 2, 1), (4, 4, 1, 2, None, None, 0)])

    def tearDown(self):
        self.con.close()

    def test_snapshot_excludes_the_target_gameweek(self):
        snap = {e["id"]: e for e in B.snapshot_before(self.con, 4)}
        self.assertEqual(snap[1]["total_points"], 2 + 3 + 4)
        self.assertEqual(snap[1]["minutes"], 270)
        self.assertNotIn(99, [e["total_points"] for e in snap.values()])

    def test_form_uses_only_prior_gameweeks(self):
        snap = {e["id"]: e for e in B.snapshot_before(self.con, 4)}
        self.assertAlmostEqual(snap[1]["form"], (2 + 3 + 4) / 3)
        self.assertAlmostEqual(snap[3]["form"], 6.0)

    def test_team_games_count_only_finished_prior_fixtures(self):
        self.assertEqual(B.team_games_before(self.con, 4), {1: 3, 2: 3})

    def test_actuals_are_the_target_gameweek_only(self):
        self.assertEqual(B.actuals(self.con, 4), {1: (99, 90)})

    def test_ratings_use_only_prior_finished_fixtures(self):
        short = {1: "ARS", 2: "CHE"}
        rat = B.ratings_before(self.con, short, 4)
        self.assertEqual(rat.n, 3)
        self.assertEqual(rat.teams["ARS"], [7.0, 1.0, 3])


class TestStats(unittest.TestCase):
    def test_ranks_share_ties(self):
        self.assertEqual(B.ranks([5, 5, 9]), [1.5, 1.5, 3.0])

    def test_spearman_sign(self):
        self.assertAlmostEqual(B.spearman([1, 2, 3, 4], [1, 2, 3, 4]), 1.0)
        self.assertAlmostEqual(B.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
        self.assertLess(B.spearman([1, 2, 3, 4], [2, 1, 4, 3]), 1.0)


if __name__ == "__main__":
    unittest.main()
