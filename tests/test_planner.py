"""Multi-gameweek planner: free-transfer banking, hits, money and legality."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import planner as PL  # noqa: E402
import squad as S  # noqa: E402

SHAPE = [S.GK] * 2 + [S.DEF] * 5 + [S.MID] * 5 + [S.FWD] * 3


def world(upgrades, gain, horizon, price=50, upgrade_price=50, weeks=None):
    """Fifteen players scoring 2/week plus ``upgrades`` MIDs scoring 2+gain."""
    players, proj = {}, {}
    squad = list(range(1, 16))
    for i, pos in zip(squad, SHAPE):
        players[i] = {"pos": pos, "club": i, "price": price}
        proj[i] = [2.0] * horizon
    for j in range(upgrades):
        i = 100 + j
        players[i] = {"pos": S.MID, "club": i, "price": upgrade_price}
        proj[i] = [2.0 + (gain if weeks is None or t in weeks else 0.0)
                   for t in range(horizon)]
    return players, proj, squad


def transfers(result):
    return sum(len(w["in"]) for w in result["weeks"])


class TestVerdict(unittest.TestCase):
    def line(self, week, ft, max_hits=0):
        el = {1: {"element_type": 3}, 2: {"element_type": 3}}
        return PL.verdict({"in": [], "out": [], "hits": 0, **week}, ft, max_hits, str, el)

    def test_one_instruction_for_every_case(self):
        self.assertEqual(self.line({"in": [2], "out": [1]}, 1), "1 -> 2 (free)")
        self.assertEqual(self.line({"in": [2], "out": [1], "hits": 1}, 0, 1),
                         "1 -> 2 for -4")
        self.assertIn("hits are off", self.line({}, 0))
        self.assertIn("Bank it (3 free", self.line({}, 2))
        self.assertIn("Bank it (5 free", self.line({}, 5))


class TestPlanner(unittest.TestCase):
    def solve(self, players, proj, squad, ft0, horizon, bank=0, **kw):
        kw.setdefault("decay", 1.0)
        kw.setdefault("bench_weight", 0.0)
        return PL.plan(players, proj, squad, bank, {}, ft0, horizon,
                       time_limit=20, **kw)

    def test_hold_makes_no_moves_and_keeps_a_legal_xi(self):
        players, proj, squad = world(2, 5.0, 2)
        res = self.solve(players, proj, squad, 1, 2, allow_transfers=False)
        self.assertEqual(transfers(res), 0)
        for wk in res["weeks"]:
            self.assertEqual(sorted(wk["squad"]), squad)
            counts = [sum(players[i]["pos"] == p for i in wk["xi"])
                      for p in (S.DEF, S.MID, S.FWD)]
            self.assertIn(tuple(counts), S.FORMATIONS)
            self.assertIn(wk["captain"], wk["xi"])

    def test_a_hit_is_taken_only_when_two_upgrades_beat_it(self):
        # one gameweek, one free transfer, two +5 upgrades. The first is also
        # captain (+10); the second adds +5, which beats the -4
        players, proj, squad = world(2, 5.0, 1)
        res = self.solve(players, proj, squad, 1, 1)
        self.assertEqual((transfers(res), res["weeks"][0]["hits"]), (2, 1))
        # +1.5 each: the second move is worth less than the -4
        players, proj, squad = world(2, 1.5, 1)
        res = self.solve(players, proj, squad, 1, 1)
        self.assertEqual((transfers(res), res["weeks"][0]["hits"]), (1, 0))

    def test_free_transfers_regenerate_and_bank(self):
        # three upgrades that only pay in week 2; one FT now, one more next week:
        # two free moves in total, and a third is not worth a hit at +2.5
        players, proj, squad = world(3, 2.5, 2, weeks={1})
        res = self.solve(players, proj, squad, 1, 2)
        self.assertEqual(transfers(res), 2)
        self.assertEqual(sum(w["hits"] for w in res["weeks"]), 0)
        # with two banked FTs the same holds at once, and the bank caps at 5
        self.assertLessEqual(max(w["ft"] for w in res["weeks"]), PL.FT_CAP)

    def test_budget_binds(self):
        # the upgrade costs 1.0m more than anyone you could sell, bank 0.5m
        players, proj, squad = world(1, 10.0, 1, upgrade_price=60)
        res = self.solve(players, proj, squad, 1, 1, bank=5)
        self.assertEqual(transfers(res), 0)
        res = self.solve(players, proj, squad, 1, 1, bank=10)
        self.assertEqual(transfers(res), 1)


if __name__ == "__main__":
    unittest.main()
