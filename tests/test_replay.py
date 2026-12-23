"""Decision replay: autosub rules, scoring, and comparison alignment."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import decision_replay as D  # noqa: E402
import squad as S  # noqa: E402

GK, DEF, MID, FWD = S.GK, S.DEF, S.MID, S.FWD


def p(pid, pos, proj=0.0):
    return {"id": pid, "pos": pos, "proj": proj, "club": pid, "cost": 50}


class TestAutosubs(unittest.TestCase):
    """FPL's substitution rules, which is where a human got it wrong this week."""

    def xi(self):
        # 5 DEF / 3 MID / 2 FWD -- a legal 5-3-2
        return [p(1, GK), p(10, DEF), p(11, DEF), p(12, DEF), p(13, DEF),
                p(14, DEF), p(20, MID), p(21, MID), p(22, MID),
                p(30, FWD), p(31, FWD)]

    @staticmethod
    def minutes(xi, bench, pts=2):
        """Everyone played unless a test says otherwise."""
        return {q["id"]: (pts, 90) for q in xi + bench}

    def test_forward_can_cover_a_midfielder_with_five_defenders(self):
        """5-2-3 is legal (1 GK, 3+ DEF, 2+ MID, 1+ FWD), so the first sub on
        the bench comes on even though it is a forward. This test used to pin
        the opposite, which was wrong."""
        xi = self.xi()
        bench = [p(40, GK), p(32, FWD), p(23, MID)]
        actual = self.minutes(xi, bench)
        actual[20] = (0, 0)                     # a midfielder did not play
        out = D.apply_autosubs(xi, bench, actual)
        self.assertIn(32, [q["id"] for q in out])
        self.assertNotIn(23, [q["id"] for q in out])

    def test_two_midfielders_is_the_floor(self):
        """From 5-2-3 a missing midfielder can only be replaced by a midfielder."""
        xi = [p(1, GK), p(10, DEF), p(11, DEF), p(12, DEF), p(13, DEF),
              p(14, DEF), p(20, MID), p(21, MID),
              p(30, FWD), p(31, FWD), p(32, FWD)]
        bench = [p(40, GK), p(15, DEF), p(23, MID)]
        actual = self.minutes(xi, bench)
        actual[20] = (0, 0)
        out = D.apply_autosubs(xi, bench, actual)
        self.assertIn(23, [q["id"] for q in out])
        self.assertNotIn(15, [q["id"] for q in out])

    def test_first_eligible_sub_in_bench_order_wins(self):
        xi = self.xi()
        bench = [p(40, GK), p(23, MID), p(24, MID)]
        actual = self.minutes(xi, bench)
        actual[20] = (0, 0)
        out = D.apply_autosubs(xi, bench, actual)
        self.assertIn(23, [q["id"] for q in out])
        self.assertNotIn(24, [q["id"] for q in out])

    def test_a_bench_player_cannot_be_used_twice(self):
        xi = self.xi()
        bench = [p(40, GK), p(23, MID)]
        actual = self.minutes(xi, bench)
        actual[20] = (0, 0)
        actual[21] = (0, 0)
        out = D.apply_autosubs(xi, bench, actual)
        ids = [q["id"] for q in out]
        self.assertEqual(ids.count(23), 1)
        self.assertEqual(len(out), 11)

    def test_only_a_keeper_replaces_a_keeper(self):
        xi = self.xi()
        bench = [p(40, GK), p(23, MID)]
        actual = self.minutes(xi, bench)
        actual[1] = (0, 0)                      # the starting keeper did not play
        out = D.apply_autosubs(xi, bench, actual)
        self.assertIn(40, [q["id"] for q in out])
        self.assertNotIn(23, [q["id"] for q in out])

    def test_non_playing_bench_players_stay_off(self):
        xi = self.xi()
        bench = [p(40, GK), p(23, MID)]
        actual = self.minutes(xi, bench)
        actual[20] = (0, 0)
        actual[23] = (0, 0)                     # bench player also blanked
        out = D.apply_autosubs(xi, bench, actual)
        self.assertEqual([q["id"] for q in out], [q["id"] for q in xi])


class TestScoring(unittest.TestCase):
    def test_captain_points_are_doubled(self):
        xi = [p(1, GK), p(20, MID)]
        actual = {1: (6, 90), 20: (9, 90)}
        total, _ = D.score_xi(xi, [], 20, None, actual)
        self.assertEqual(total, 6 + 9 + 9)

    def test_vice_takes_the_armband_if_the_captain_does_not_play(self):
        xi = [p(1, GK), p(20, MID), p(21, MID)]
        actual = {1: (2, 90), 20: (0, 0), 21: (8, 90)}
        total, _ = D.score_xi(xi, [], 20, 21, actual)
        self.assertEqual(total, 2 + 0 + 8 + 8)

    def test_a_blanking_captain_costs_no_double(self):
        xi = [p(1, GK), p(20, MID)]
        actual = {1: (2, 90), 20: (0, 0)}
        total, _ = D.score_xi(xi, [], 20, None, actual)
        self.assertEqual(total, 2)


class TestPrices(unittest.TestCase):
    def test_price_at_uses_the_latest_known_value(self):
        hist = {7: {1: 50.0, 3: 55.0}}
        self.assertEqual(D.price_at(hist, 7, 1), 50.0)
        self.assertEqual(D.price_at(hist, 7, 2), 50.0)   # carried forward
        self.assertEqual(D.price_at(hist, 7, 3), 55.0)
        self.assertEqual(D.price_at(hist, 7, 9), 55.0)
        self.assertEqual(D.price_at(hist, 7, 0), 50.0)   # before the first row
        self.assertIsNone(D.price_at(hist, 999, 1))


class TestTransferStep(unittest.TestCase):
    def setUp(self):
        # a minimal legal 15, each club distinct, all affordable
        self.pos = {}
        self.club = {}
        self.price = {}
        ids = []
        for i, (pos, n) in enumerate(((GK, 2), (DEF, 5), (MID, 5), (FWD, 3))):
            for k in range(n):
                pid = 100 * (i + 1) + k
                ids.append(pid)
                self.pos[pid] = pos
                self.club[pid] = pid
                self.price[pid] = 40.0
        self.squad = ids
        self.proj = {i: 2.0 for i in ids}
        # an obvious upgrade at every position
        for i in ids:
            self.proj[i] = 2.0
        self.upgrade = 999
        self.pos[self.upgrade] = MID
        self.club[self.upgrade] = self.upgrade
        self.price[self.upgrade] = 45.0

    def test_a_clear_upgrade_is_taken(self):
        self.proj[self.upgrade] = 9.0
        move = D.transfer_step(self.squad, 100.0, {i: 40.0 for i in self.squad},
                               self.proj, self.pos, self.club, self.price, 1.5)
        self.assertIsNotNone(move)
        self.assertEqual(move["in"], self.upgrade)
        self.assertGreaterEqual(move["gain"], 1.5)
        self.assertGreaterEqual(move["bank"], 0)

    def test_a_move_stays_within_the_position(self):
        """The best move used to be able to sell a keeper for a midfielder."""
        self.proj[self.upgrade] = 9.0
        for i in self.squad:                    # selling a keeper costs least
            self.proj[i] = 0.5 if self.pos[i] == GK else 6.0
        move = D.transfer_step(self.squad, 100.0, {i: 40.0 for i in self.squad},
                               self.proj, self.pos, self.club, self.price, 0.5)
        self.assertEqual(self.pos[move["out"]], self.pos[move["in"]])

    def test_an_illegal_squad_stops_the_replay(self):
        with self.assertRaises(RuntimeError):
            D.check_squad(self.squad[1:] + [self.upgrade], 0, self.pos, self.club, set())

    def test_a_marginal_upgrade_is_rejected(self):
        self.proj[self.upgrade] = 2.5           # +0.5, below the threshold
        move = D.transfer_step(self.squad, 100.0, {i: 40.0 for i in self.squad},
                               self.proj, self.pos, self.club, self.price, 1.5)
        self.assertIsNone(move)

    def test_a_player_you_cannot_afford_is_not_bought(self):
        self.proj[self.upgrade] = 9.0
        self.price[self.upgrade] = 500.0
        move = D.transfer_step(self.squad, 0.0, {i: 40.0 for i in self.squad},
                               self.proj, self.pos, self.club, self.price, 1.5)
        self.assertIsNone(move)

    def test_a_fourth_player_from_one_club_is_not_bought(self):
        self.proj[self.upgrade] = 9.0
        # give three squad members the upgrade's club
        for i in self.squad[:3]:
            self.club[i] = self.upgrade
        outs = set(self.squad[:3])
        move = D.transfer_step(self.squad, 100.0, {i: 40.0 for i in self.squad},
                               self.proj, self.pos, self.club, self.price, 1.5)
        # any legal move must sell one of the three to make room
        if move is not None and move["in"] == self.upgrade:
            self.assertIn(move["out"], outs)


class TestSeveralMoves(unittest.TestCase):
    def test_a_player_bought_and_sold_again_leaves_only_the_net_move(self):
        """The squad used to keep the middle player too, which made sixteen."""
        squad = list(range(1, 16))
        pos = {i: p for i, p in zip(squad, [GK] * 2 + [DEF] * 5 + [MID] * 5 + [FWD] * 3)}
        pos |= {20: DEF, 21: DEF}
        st = D.PO.State(squad, 0, {}, 5, pos, {i: i for i in pos}, {i: 50 for i in pos}, {})
        steps = iter([{"out": 3, "in": 20, "gain": 1.0, "bank": 0},
                      {"out": 20, "in": 21, "gain": 1.0, "bank": 0}, None])
        with mock.patch.object(D, "transfer_step", lambda *a: next(steps)):
            got = D.PO.best_moves(st, {}, lambda gain, free: True, 5)
        self.assertEqual(got, ([(3, 21)], 0))


class TestSaved(unittest.TestCase):
    def results(self):
        def rows(pts):
            return [{"season": s, "gw": g, "pts": pts + g, "subs": 0, "cap_pts": 5.0}
                    for s in "AB" for g in (1, 2)]
        oracle = [{"season": s, "gw": g, "oracle": 150.0, "field": 30.0}
                  for s in "AB" for g in (1, 2)]
        return D.summarise(["A", "B"], rows(50.0), rows(45.0), oracle, holdout="B")

    def test_a_saved_replay_holds_what_was_printed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(D, "SAVED", os.path.join(tmp, "new")):
                path = D.save({"kind": "model", "gap": float("nan"), **self.results()})
            with open(path) as fh:
                got = json.load(fh)
        self.assertIsNone(got["gap"], "NaN is not JSON")
        self.assertEqual(got["total"]["versus"], [5.0, 5.0, 5.0, 1.0])
        self.assertEqual([(s["season"], s["n"], s["model"]) for s in got["seasons"]],
                         [("A", 2, 51.5), ("B", 2, 51.5)])
        self.assertEqual((got["holdout"], got["tuning"]["n"], len(got["weeks"])), ("B", 2, 4))

    def test_replays_with_nothing_in_common_fail(self):
        row = {"season": "A", "gw": 1, "pts": 1.0, "subs": 0, "cap_pts": 1.0}
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(D.report(D.summarise(["A"], [row], [{**row, "gw": 2}], [])), 1)

    def test_policies_are_compared_with_the_first(self):
        got = {"a": {("A", 1): [50, 1, 0], ("B", 1): [40, 0, 0]},
               "b": {("A", 1): [53, 2, 1], ("B", 1): [41, 0, 0]}}
        base, other = D.summarise_policies(got, "a", "B")
        self.assertEqual((base["all"], base["tune"], base["hold"]), (45, 50, 40))
        self.assertEqual(base["versus"], {})
        self.assertEqual({k: v[0] for k, v in other["versus"].items()},
                         {"all": 2, "tune": 3, "hold": 1})
        self.assertEqual((other["moves"], other["hits"]), (1, 0.5))


class TestReportAlignment(unittest.TestCase):
    def test_replays_covering_different_weeks_are_compared_on_the_intersection(self):
        """The two replays can skip different weeks; zipping would misalign them."""
        model = [{"season": "S", "gw": 1, "pts": 50.0, "subs": 0, "cap_pts": 6.0},
                 {"season": "S", "gw": 2, "pts": 60.0, "subs": 0, "cap_pts": 6.0}]
        last3 = [{"season": "S", "gw": 2, "pts": 40.0, "subs": 0, "cap_pts": 5.0}]
        oracle = [{"season": "S", "gw": g, "oracle": 150.0, "field": 30.0}
                  for g in (1, 2)]
        err = io.StringIO()
        out = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            rc = D.report(D.summarise(["S"], model, last3, oracle))
        self.assertEqual(rc, 0)
        self.assertIn("different gameweeks", err.getvalue())
        # only GW2 is shared, so last-3's 40.0 must pair with model's 60.0
        self.assertIn("+20.00", out.getvalue())


class TestHoldout(unittest.TestCase):
    def test_auto_holds_out_the_latest_season_only_when_there_is_another(self):
        BH = D.BH
        self.assertEqual(BH.resolve_holdout("auto", ["2024-25", "2023-24"]), "2024-25")
        self.assertIsNone(BH.resolve_holdout("auto", ["2024-25"]))
        self.assertIsNone(BH.resolve_holdout("none", ["2023-24", "2024-25"]))
        self.assertIsNone(BH.resolve_holdout("1999-00", ["2023-24", "2024-25"]))

    def test_report_separates_holdout_from_in_sample(self):
        model = [{"season": s, "gw": 1, "pts": pts, "subs": 0, "cap_pts": 5.0}
                 for s, pts in (("A", 60.0), ("B", 50.0))]
        last3 = [{"season": s, "gw": 1, "pts": 45.0, "subs": 0, "cap_pts": 5.0}
                 for s in ("A", "B")]
        oracle = [{"season": s, "gw": 1, "oracle": 150.0, "field": 30.0}
                  for s in ("A", "B")]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            D.report(D.summarise(["A", "B"], model, last3, oracle, holdout="B"))
        text = out.getvalue()
        self.assertIn("in-sample delta : +15.00", text)
        self.assertIn("holdout delta   : +5.00", text)


class TestDoubleGameweeks(unittest.TestCase):
    def test_actuals_sum_both_matches(self):
        """A dict keyed on (gw, player) kept one match of a double gameweek."""
        rows = [(7, 25, 6, 90, 1, "MID"), (7, 25, 9, 80, 1, "MID"),
                (8, 25, 2, 90, 1, "DEF")]
        self.assertEqual(D.BH.actuals_by_gw(rows),
                         {25: {7: (15, 170), 8: (2, 90)}})


class TestBlankGameweeks(unittest.TestCase):
    def case(self):
        fx = [{"event": 9, "team_h": 1, "team_a": 2, "finished": False},
              {"event": 10, "team_h": 1, "team_a": 3, "finished": False}]
        els = [{"id": i, "team": i, "element_type": MID, "total_points": 40,
                "minutes": 720, "form": 5.0, "status": "a",
                "chance_of_playing_next_round": None} for i in (1, 2, 3)]
        from odds_vs_fdr import Ratings
        return {"key": "blank-test", "season": "S", "gw": 9, "rat": Ratings(),
                "short": {1: "A", 2: "B", 3: "C"}, "elements": els, "fixtures": fx,
                "team_games": {1: 8, 2: 8, 3: 8}, "form": {1: 5.0, 2: 5.0, 3: 5.0}}

    def test_no_fixture_means_no_points_even_in_form(self):
        got = D.BH.project(self.case())
        self.assertEqual(got[3], 0.0)
        self.assertGreater(got[1], 0.0)

    def test_the_backtest_blend_is_the_shipped_blend(self):
        case = self.case()
        for gw in (9, 10):
            live, *_ = D.F.project_with(case["rat"], case["short"], case["elements"],
                                        case["fixtures"], gw, team_games=case["team_games"])
            got = D.BH.project(case, gw=gw)
            for i in live:
                self.assertAlmostEqual(got[i], live[i])


class TestClubAndPositionAtTheTime(unittest.TestCase):
    """The replay used to read both from the last season loaded."""

    def test_the_club_moves_with_the_player_and_the_position_does_not(self):
        pos, club = {}, {}
        D.follow_roster(pos, club, {1: (10, MID)})
        D.follow_roster(pos, club, {1: (20, FWD), 2: (10, DEF)})
        self.assertEqual(club, {1: 20, 2: 10})
        self.assertEqual(pos, {1: MID, 2: DEF})

    def test_each_season_starts_from_its_own_roster(self):
        """Season B lists player 1 elsewhere; season A must not see that."""
        seen = []
        real = D.follow_roster

        def spy(pos_of, club_of, roster):
            real(pos_of, club_of, roster)
            seen.append(dict(club_of))
        case = {"gw": 4, "elements": [], "actual": {}}
        cases = [dict(case, season="A", roster={1: (10, MID)}),
                 dict(case, season="B", roster={2: (20, MID)})]
        D.follow_roster = spy
        try:
            for season in ("A", "B"):
                with self.assertRaises((RuntimeError, ValueError)):
                    D.replay(cases, {season: {1: {4: 50}, 2: {4: 50}}},
                             [season], lambda c: {}, None)
        finally:
            D.follow_roster = real
        self.assertEqual(seen, [{1: 10}, {2: 20}])

if __name__ == "__main__":
    unittest.main()
