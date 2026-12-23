"""Projection mechanics and the no-leakage guarantee of the backtest."""
from __future__ import annotations

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import backtest as B  # noqa: E402
import backtest_hist as BH  # noqa: E402
import projection as F  # noqa: E402
import odds_vs_fdr as O  # noqa: E402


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

    def test_away_sides_get_their_own_goals_not_their_opponents(self):
        rat = O.Ratings()
        for _ in range(12):                       # ARS win 4-0 home and away
            rat.update("ARS", "CHE", 4, 0)
            rat.update("CHE", "ARS", 0, 4)
        home, away = rat.predict("CHE", "ARS")
        rows = {r[0]: r for r in F.fixture_forecast(
            rat, self.short, [fixture(2, 1)], 5)}
        self.assertEqual(rows[1][1:5], (2, False, away, home))
        self.assertEqual(rows[2][1:5], (1, True, home, away))
        self.assertGreater(rows[1][3], rows[2][3], "the stronger side is away")
        self.assertGreater(rows[1][5], rows[2][5])

    def test_team_totals_add_goals_and_combine_clean_sheets(self):
        rows = F.fixture_forecast(self.rat, self.short, self.fixtures, 5)
        got = F.team_totals(rows)
        self.assertEqual(got[2][:2], (2.0, 3.0))             # away twice, 1.0 v 1.5
        blank = F.math.exp(-1.5)
        self.assertAlmostEqual(got[2][2], 1 - (1 - blank) ** 2)
        self.assertNotIn(4, got)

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

    def test_form_is_blended_per_expected_game_not_per_observed_90(self):
        """Pin the units of the form blend: FPL `form` is points per *game*.

        Rescaling it by the minutes it was actually earned in is the tidier
        decomposition -- the projection is a rate times expected minutes, so a
        rate-space blend applies minutes exactly once -- but it measures worse
        (see FINDINGS.md): points-per-90 runs ~45% higher for players averaging
        under 45 min/GW than for regulars, so rescaling inflates exactly those
        players whose role is in flux. This test fails if someone "fixes" the
        units without re-running the backtest, which is how the regression was
        caught.
        """
        base = self.proj()[10]
        form = 6.0
        out = F.project_with(
            self.rat, self.short,
            # recent minutes deliberately unlike expected minutes
            [dict(self.elements[0], form=form, form_mpg=30.0)],
            self.fixtures, 5, team_games=self.team_games)[0][10]
        self.assertAlmostEqual(
            out, (1 - F.FORM_BLEND) * base + F.FORM_BLEND * form, places=9)


class TestTrace(unittest.TestCase):
    """The steps explain the projection without changing it."""

    def setUp(self):
        self.short = {1: "ARS", 2: "CHE", 3: "EVE", 4: "LIV"}
        self.elements = [
            element(10, 1, F.DEF, form="4.0"), element(11, 1, F.GK, form=None),
            dict(element(20, 2, F.MID, form="6.5"), status="d",
                 chance_of_playing_next_round=75),
            element(21, 2, F.FWD, minutes=200, points=-8, form="0.0"),
            element(30, 3, F.FWD, minutes=0, points=0), element(40, 4, F.MID)]

    def run_both(self, fixtures, games=5):
        args = (FakeRatings(2.1, 0.7), self.short, self.elements, fixtures, 5)
        kw = {"team_games": dict.fromkeys(self.short, games)}
        trace = {}
        plain, traced = (F.project_with(*args, **kw),
                         F.project_with(*args, trace=trace, **kw))
        self.assertEqual(plain, traced)
        self.assertEqual(set(trace), {e["id"] for e in self.elements})
        for i, got in trace.items():
            self.assertAlmostEqual(sum(s["delta"] for s in got["steps"]),
                                   plain[0].get(i, 0.0), places=9)
            self.assertEqual(got["final"], plain[0].get(i, 0.0))
        return trace

    def test_steps_add_up_in_single_double_and_blank_gameweeks(self):
        one = self.run_both([fixture(1, 2), fixture(3, 2)])
        self.assertEqual([s["step"] for s in one[10]["steps"]],
                         ["rate", "minutes", "fixture", "form", "availability"])
        self.assertEqual(one[40]["why_zero"], "blank")
        self.assertEqual(one[30]["why_zero"], "no minutes")
        both = [s for s in one[20]["steps"] if s["step"] == "fixture"]
        self.assertEqual([(s["opponent"], s["home"], s["extra"]) for s in both],
                         [(1, False, False), (3, False, True)])
        self.assertGreater(both[1]["delta"], 1.0, "a second game adds a whole game")
        self.assertEqual(one[20]["steps"][-1]["chance"], 0.75)

    def test_form_is_marked_unused_early_in_the_season(self):
        form = self.run_both([fixture(1, 2)], games=2)[10]["steps"][3]
        self.assertEqual((form["form"], form["delta"]), (None, 0.0))

    def test_a_negative_total_is_raised_to_zero_as_a_step(self):
        self.elements[3]["total_points"] = -60
        got = self.run_both([fixture(1, 2)])[21]
        self.assertEqual((got["steps"][-1]["step"], got["final"]), ("floor", 0.0))

    def test_nobody_plays_in_an_empty_gameweek(self):
        got = self.run_both([])
        self.assertEqual({t["why_zero"] for t in got.values()}, {"blank"})


class TestPrevSeasonPrior(unittest.TestCase):
    """Shrinking toward last season instead of the positional mean."""

    proj = TestProjection.proj

    def setUp(self):
        TestProjection.setUp(self)
        self.keep = F.PREV_PRIOR
        # 10 and 11 are identical this season (9 pts/90, the positional mean);
        # 10 scored 18/90 last season
        self.prior = {10: (600, 3000)}

    def tearDown(self):
        F.PREV_PRIOR = self.keep

    def test_off_by_default_and_a_no_op_when_off(self):
        F.PREV_PRIOR = False
        self.assertEqual(self.proj(prior_totals=self.prior), self.proj())

    def test_a_strong_last_season_lifts_only_that_player(self):
        F.PREV_PRIOR = True
        out = self.proj(prior_totals=self.prior)
        self.assertGreater(out[10], out[11])
        F.PREV_PRIOR = False
        self.assertAlmostEqual(out[11], self.proj()[11], places=9)

    def test_target_is_last_season_shrunk_to_the_positional_mean(self):
        F.PREV_PRIOR = True
        pm = 4.0
        self.assertEqual(F.shrink_target(pm, None), pm)
        self.assertEqual(F.shrink_target(pm, (10, 0)), pm)
        # 3000 minutes = 33.3 90s: mostly his own 9/90, a little of the 4.0
        t = F.shrink_target(pm, (300, 3000))
        self.assertTrue(pm < t < 9.0)
        self.assertAlmostEqual(t, (300 + F.PREV_PRIOR_K * pm)
                               / (3000 / 90 + F.PREV_PRIOR_K))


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
        # half_life=0 isolates *which* fixtures are counted from how they are
        # weighted; the decay itself is covered by TestRatingDecay.
        rat = B.ratings_before(self.con, short, 4, half_life=0)
        self.assertEqual(rat.n, 3)
        self.assertEqual(rat.teams["ARS"], [7.0, 1.0, 3])


class TestStats(unittest.TestCase):
    def test_ranks_share_ties(self):
        self.assertEqual(B.ranks([5, 5, 9]), [1.5, 1.5, 3.0])

    def test_spearman_sign(self):
        self.assertAlmostEqual(B.spearman([1, 2, 3, 4], [1, 2, 3, 4]), 1.0)
        self.assertAlmostEqual(B.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
        self.assertLess(B.spearman([1, 2, 3, 4], [2, 1, 4, 3]), 1.0)


class TestHistoryNoLeakage(unittest.TestCase):
    """The six-season replay must never see the gameweek, or season, it predicts."""

    SEASONS = ("2024-25", "2025-26")

    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript("""
            CREATE TABLE teams_hist (season TEXT, team_code INTEGER,
                                     short_name TEXT, name TEXT);
            CREATE TABLE fixtures_hist (season TEXT, fixture_id INTEGER,
                                        gw INTEGER, team_h_code INTEGER,
                                        team_a_code INTEGER, h_short TEXT,
                                        a_short TEXT, team_h_score INTEGER,
                                        team_a_score INTEGER, finished INTEGER);
            CREATE TABLE player_gw_hist (season TEXT, gw INTEGER,
                                         fixture_id INTEGER, element_code INTEGER,
                                         player TEXT, pos TEXT, team_code INTEGER,
                                         team TEXT, opp_code INTEGER, opp TEXT,
                                         was_home INTEGER, total_points INTEGER,
                                         minutes INTEGER);
        """)
        self.con.executemany(
            "INSERT INTO teams_hist VALUES (?,?,?,?)",
            [(s, 3, "ARS", "Arsenal") for s in self.SEASONS]
            + [(s, 7, "AVL", "Aston Villa") for s in self.SEASONS])

        fixes, rows = [], []
        for s in self.SEASONS:
            for gw in (1, 2, 3, 4):
                fid = gw if s == "2024-25" else 100 + gw
                done = gw < 4
                fixes.append((s, fid, gw, 3, 7, "ARS", "AVL",
                              2 if done else None, 1 if done else None,
                              int(done)))
                for i in range(60):            # 30 a side, enough to replay
                    team = 3 if i < 30 else 7
                    opp = 7 if team == 3 else 3
                    # the target gameweek carries a poison value
                    tp = 999 if (s == "2024-25" and gw == 4) else 2
                    rows.append((s, gw, fid, 1000 + i, f"P{i}", "MID",
                                 team, "ARS" if team == 3 else "AVL",
                                 opp, "AVL" if team == 3 else "ARS",
                                 int(team == 3), tp, 90))
        self.con.executemany("INSERT INTO fixtures_hist VALUES "
                             "(?,?,?,?,?,?,?,?,?,?)", fixes)
        self.con.executemany("INSERT INTO player_gw_hist VALUES "
                             "(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        # one January transfer, so the latest prior row decides the club
        self.con.execute("UPDATE player_gw_hist SET team_code = 7, team = 'AVL' "
                         "WHERE season = '2024-25' AND gw = 3 "
                         "AND element_code = 1000")
        self.con.commit()

    def tearDown(self):
        self.con.close()

    def cases(self, seasons):
        return BH.build_cases(self.con, list(seasons), min_history=3, verbose=False)

    def test_target_gameweek_points_are_not_summed(self):
        cases = self.cases(["2024-25"])
        self.assertEqual([c["gw"] for c in cases], [4])
        self.assertNotIn(999, [e["total_points"] for e in cases[0]["elements"]])
        self.assertEqual(sum(e["total_points"] for e in cases[0]["elements"]),
                         60 * 6)

    def test_previous_season_does_not_leak_into_this_one(self):
        cases = self.cases(["2025-26"])
        self.assertEqual([c["gw"] for c in cases], [4])
        # 3 prior gameweeks of this season only -- 2 a week, not 6
        self.assertEqual(sum(e["total_points"] for e in cases[0]["elements"]),
                         60 * 6)
        self.assertEqual(len(cases), 1)

    def test_prior_is_the_previous_season_only(self):
        first, = self.cases(["2024-25"])
        self.assertEqual(first["prior"], {})
        second, = self.cases(["2025-26"])
        # the whole of 2024-25 (a finished season, GW4 included), none of 2025-26
        self.assertEqual(second["prior"][1001], (2 * 3 + 999, 360))

    def test_any_params_field_reaches_the_projection_cache_key(self):
        # ATT_ELASTICITY was never in the hand-written key; with the key derived
        # from F.Params it cannot be left out
        case, = self.cases(["2025-26"])
        keep = F.ATT_ELASTICITY
        try:
            F.ATT_ELASTICITY = 0.0
            flat = dict(BH.raw_projections(case, F.SHRINK_K, F.MIN_PRIOR))
            F.ATT_ELASTICITY = 1.0
            steep = dict(BH.raw_projections(case, F.SHRINK_K, F.MIN_PRIOR))
        finally:
            F.ATT_ELASTICITY = keep
        self.assertNotEqual(flat, steep)

    def test_explicit_params_match_the_module_defaults(self):
        case, = self.cases(["2025-26"])
        args = (case["rat"], case["short"], case["elements"], case["fixtures"],
                case["gw"])
        implicit, *_ = F.project_with(*args, team_games=case["team_games"])
        explicit, *_ = F.project_with(*args, team_games=case["team_games"],
                                      params=F.current_params())
        self.assertEqual(implicit, explicit)
        changed, *_ = F.project_with(*args, team_games=case["team_games"],
                                     params=F.current_params(min_prior=80.0))
        self.assertNotEqual(implicit, changed)

    def test_prev_prior_flag_reaches_the_projection_cache_key(self):
        case, = self.cases(["2025-26"])
        keep = F.PREV_PRIOR
        try:
            F.PREV_PRIOR = False
            off = dict(BH.raw_projections(case, F.SHRINK_K, F.MIN_PRIOR))
            F.PREV_PRIOR = True
            on = dict(BH.raw_projections(case, F.SHRINK_K, F.MIN_PRIOR))
        finally:
            F.PREV_PRIOR = keep
        self.assertNotEqual(off, on)

    def test_team_comes_from_the_latest_prior_gameweek(self):
        case = self.cases(["2024-25"])[0]
        moved = next(e for e in case["elements"] if e["id"] == 1000)
        self.assertEqual(moved["team"], 7)

    def test_min_history_is_respected(self):
        self.assertEqual(len(self.cases(["2024-25"])), 1)
        self.assertEqual(len(BH.build_cases(self.con, ["2024-25"],
                                            min_history=1, verbose=False)), 3)

    def test_form_uses_only_prior_gameweeks(self):
        case = self.cases(["2024-25"])[0]
        self.assertAlmostEqual(case["form"][1000], 2.0)

    def test_blend_outside_project_with_matches_the_model(self):
        """The sweep blends form itself; that shortcut must equal the real path."""
        case = self.cases(["2024-25"])[0]
        keep = F.FORM_BLEND
        try:
            F.FORM_BLEND = 0.42
            real, *_ = F.project_with(case["rat"], case["short"],
                                      case["elements"], case["fixtures"],
                                      case["gw"], team_games=case["team_games"])
        finally:
            F.FORM_BLEND = keep
        mine = BH.project(case, form_blend=0.42)
        for eid, v in real.items():
            self.assertAlmostEqual(mine[eid], v, places=9)


class TestTeamXG(unittest.TestCase):
    """Team xG must be summed per player, and never doubled for a DGW."""

    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.executescript("""
            CREATE TABLE elements (id INTEGER PRIMARY KEY, team_id INTEGER);
            CREATE TABLE player_gw (element_id INTEGER, gw INTEGER,
                                    expected_goals REAL);
            CREATE TABLE fixtures (id INTEGER PRIMARY KEY, event INTEGER,
                                   team_h INTEGER, team_a INTEGER, finished INTEGER);
        """)
        # gw1: ARS(1) v CHE(2), one fixture. gw2: ARS plays twice (DGW).
        self.con.executemany("INSERT INTO fixtures VALUES (?,?,?,?,?)",
                             [(10, 1, 1, 2, 1), (20, 2, 1, 2, 1),
                              (21, 2, 1, 3, 1)])
        self.con.executemany("INSERT INTO elements VALUES (?,?)",
                             [(100, 1), (101, 1), (200, 2)])
        self.con.executemany("INSERT INTO player_gw VALUES (?,?,?)",
                             [(100, 1, 1.5), (101, 1, 0.5), (200, 1, 0.8),
                              (100, 2, 2.0), (200, 2, 1.0)])
        self.con.commit()

    def tearDown(self):
        self.con.close()

    def test_xg_is_summed_per_team_and_split_by_fixture(self):
        xg = F.team_xg_by_fixture(self.con)
        self.assertEqual(xg[10], (2.0, 0.8))

    def test_double_gameweek_is_skipped_not_doubled(self):
        xg = F.team_xg_by_fixture(self.con)
        self.assertNotIn(20, xg)
        self.assertNotIn(21, xg)

    def test_build_ratings_prefers_xg_and_falls_back_to_goals(self):
        boot = {"teams": [{"id": 1, "short_name": "ARS"},
                          {"id": 2, "short_name": "CHE"}]}
        fixtures = [{"id": 10, "event": 1, "team_h": 1, "team_a": 2,
                     "team_h_score": 3, "team_a_score": 0,
                     "finished": True, "kickoff_time": None}]
        goals_rat, _ = F.build_ratings(boot, fixtures, xg={})
        xg_rat, _ = F.build_ratings(boot, fixtures, xg={10: (2.0, 0.8)})
        self.assertEqual(goals_rat.teams["ARS"], [3.0, 0.0, 1])
        self.assertEqual(xg_rat.teams["ARS"], [2.0, 0.8, 1])


def test_use_xg_default_is_on():
    """A guard against the live path silently reverting to goals."""
    assert F.USE_XG is True


class TestRatingDecay(unittest.TestCase):
    """Within-season time decay: recent matches must weigh more than old ones."""

    def test_default_half_life_is_the_shipped_value(self):
        """Live and backtest must agree by construction.

        Both paths construct a bare ``Ratings()``, so the decay has to be the
        class default -- if it were passed explicitly by only one caller, the
        backtest would stop measuring the shipped model.

        ``None`` (expanding window) is the shipped value: decay is implemented
        and measured but not enabled, because it buys a played-MAE improvement
        without moving top-10 or captaincy materially while degrading the
        clean-sheet probabilities the same fit produces. See odds_vs_fdr.
        """
        self.assertEqual(O.Ratings().half_life, O.DEFAULT_HALF_LIFE)
        self.assertIsNone(O.DEFAULT_HALF_LIFE)

    def test_effective_sample_saturates(self):
        """Decay caps memory at 1/(1-f) matches instead of growing all season."""
        for hl, expect in ((8.0, 1 / (1 - 0.5 ** (1 / 8.0))),
                           (3.0, 1 / (1 - 0.5 ** (1 / 3.0)))):
            rat = O.Ratings(half_life=hl)
            for _ in range(500):
                rat.update("A", "B", 1, 1)
            self.assertAlmostEqual(rat.teams["A"][2], expect, places=6)

    def test_no_decay_is_still_available(self):
        rat = O.Ratings(half_life=None)
        for _ in range(20):
            rat.update("A", "B", 2, 1)
        self.assertEqual(rat.teams["A"], [40.0, 20.0, 20.0])
        rat = O.Ratings(half_life=0)
        for _ in range(20):
            rat.update("A", "B", 2, 1)
        self.assertEqual(rat.teams["A"], [40.0, 20.0, 20.0])

    def test_recent_matches_dominate_older_ones(self):
        """Ten good games then ten bad ones must not average out."""
        att = {}
        for hl in (None, 8.0, 3.0):
            rat = O.Ratings(half_life=hl)
            for _ in range(10):
                rat.update("GOOD", "X", 3, 0)
            for _ in range(10):
                rat.update("GOOD", "X", 0, 3)
            att[hl] = rat._rates("GOOD")[0]
        self.assertAlmostEqual(att[None], 1.0, places=6)
        self.assertLess(att[8.0], att[None])
        self.assertLess(att[3.0], att[8.0])

    def test_decay_happens_before_the_new_match_is_added(self):
        """The match just played must carry full weight, not 0.5**(1/h)."""
        rat = O.Ratings(half_life=8.0)
        rat.update("A", "B", 4, 0)
        self.assertEqual(rat.teams["A"], [4.0, 0.0, 1.0])

    def test_season_boundary_still_halves_the_counts(self):
        rat = O.Ratings(half_life=None)
        for _ in range(4):
            rat.update("A", "B", 1, 1)
        rat.decay()
        self.assertEqual(rat.teams["A"], [2.0, 2.0, 2.0])

    def test_ratings_parameters_reach_the_projection_cache_key(self):
        """A sweep must not reuse another ratings configuration's projections.

        Leaving k out of the key made a four-value k sweep return four identical
        columns, all of them the first k -- silently, with no error.
        """
        con = sqlite3.connect(":memory:")
        try:
            con.executescript("""
                CREATE TABLE player_gw_hist (season TEXT, element_code INTEGER,
                    gw INTEGER, total_points INTEGER, minutes INTEGER,
                    team_code INTEGER, pos TEXT);
                CREATE TABLE fixtures_hist (season TEXT, fixture_id INTEGER,
                    gw INTEGER, team_h_code INTEGER, team_a_code INTEGER,
                    team_h_score INTEGER, team_a_score INTEGER, finished INTEGER);
                CREATE TABLE teams_hist (season TEXT, team_code INTEGER,
                    short_name TEXT);
            """)
            con.executemany("INSERT INTO teams_hist VALUES (?,?,?)",
                            [("2024-25", 1, "ARS"), ("2024-25", 2, "CHE")])
            con.executemany("INSERT INTO fixtures_hist VALUES (?,?,?,?,?,?,?,?)",
                            [("2024-25", i + 1, i + 1, 1, 2, 2, 0, 1)
                             for i in range(3)])
            con.executemany(
                "INSERT INTO player_gw_hist VALUES (?,?,?,?,?,?,?)",
                [("2024-25", e, g, 5, 90, t, "MID")
                 for e, t in ((100, 1), (101, 2)) for g in (1, 2, 3)])
            a = BH.build_cases(con, ["2024-25"], min_history=1,
                               verbose=False, ratings_k=4.0)
            b = BH.build_cases(con, ["2024-25"], min_history=1,
                               verbose=False, ratings_k=16.0)
            self.assertEqual(len(a), len(b))
            self.assertEqual(len({c["key"] for c in a} & {c["key"] for c in b}), 0)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
