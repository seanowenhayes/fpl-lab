"""Squad mechanics and the optimiser (research/squad.py)."""
from __future__ import annotations

import itertools
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import planner as PL  # noqa: E402
import squad as S  # noqa: E402


def player(pid, pos, proj, cost=50, club=None, name=None):
    return {"id": pid, "pos": pos, "proj": proj, "cost": cost,
            "club": club if club is not None else pid % 20,
            "name": name or f"p{pid}"}


def squad_15(prices=None, club=None):
    """A legal 15 with every position filled; prices default to 50 each."""
    prices = prices or {}
    out, pid = [], 0
    for pos, n in S.SQUAD_SHAPE.items():
        for _ in range(n):
            out.append(player(pid, pos, 5.0, prices.get(pid, 50),
                              club if club is not None else pid % 10))
            pid += 1
    return out


class TestBestXi(unittest.TestCase):
    def test_only_legal_formations(self):
        sq = squad_15()
        for i, p in enumerate(sq):
            p["proj"] = 4.0 + (i % 7) * 0.7
        xi = S.best_xi(sq)
        counts = [sum(1 for p in xi.xi if p["pos"] == pos) for pos in (S.DEF, S.MID, S.FWD)]
        self.assertIn(tuple(counts), S.FORMATIONS)
        self.assertEqual(len(xi.xi), 11)
        self.assertEqual(len(xi.bench), 4)
        self.assertEqual(sum(1 for p in xi.xi if p["pos"] == S.GK), 1)

    def test_captain_and_vice_are_in_the_xi(self):
        """The bug this module exists to fix: the armband must not sit on the bench."""
        sq = squad_15()
        # make a bench forward (the 3rd forward slot) the best player on paper
        fwds = [p for p in sq if p["pos"] == S.FWD]
        for p in fwds:
            p["proj"] = 1.0
        fwds[-1]["proj"] = 20.0
        xi = S.best_xi(sq)
        # the 20.0 forward must be selected and captained, not left on the bench
        self.assertEqual(xi.captain["id"], fwds[-1]["id"])
        self.assertIn(xi.captain["id"], {p["id"] for p in xi.xi})
        self.assertNotEqual(xi.vice["id"], xi.captain["id"])
        self.assertIn(xi.vice["id"], {p["id"] for p in xi.xi})
        self.assertIn(xi.captain["id"], {p["id"] for p in xi.xi})

    def test_captain_double_and_triple(self):
        sq = squad_15()
        base = S.best_xi(sq, captain_multiplier=2)
        triple = S.best_xi(sq, captain_multiplier=3)
        self.assertAlmostEqual(triple.score - base.score, base.captain["proj"])

    def test_bench_boost_adds_bench_points(self):
        sq = squad_15()
        plain = S.best_xi(sq)
        boosted = S.best_xi(sq, bench_boost=True)
        self.assertAlmostEqual(boosted.score - plain.score,
                               sum(p["proj"] for p in plain.bench))

    def test_incomplete_squad_scores_zero(self):
        self.assertEqual(S.xi_score([]), 0.0)
        self.assertIsNone(S.best_xi([player(1, S.MID, 5.0)]))


class TestValidity(unittest.TestCase):
    def test_shape_and_budget(self):
        sq = squad_15()
        self.assertTrue(S.is_valid_squad(sq, budget=1500))
        self.assertFalse(S.is_valid_squad(sq, budget=100))
        self.assertFalse(S.is_valid_squad(sq[:14]))


class TestOptimiser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = random.Random(11)
        cls.pool = []
        for pos, n in ((S.GK, 40), (S.DEF, 120), (S.MID, 130), (S.FWD, 80)):
            for _ in range(n):
                cls.pool.append(player(
                    len(cls.pool), pos,
                    round(rng.uniform(0.5, 9.0), 2),
                    rng.choice([40, 45, 50, 55, 60, 70, 85, 110, 130]),
                    rng.randrange(20),
                ))

    def test_returns_a_legal_squad_inside_budget(self):
        sq, score = S.optimise_squad(self.pool, budget=1000, iterations=4000, seed=3)
        self.assertEqual(len(sq), 15)
        self.assertTrue(S.is_valid_squad(sq, budget=1000))
        self.assertEqual(len({p["id"] for p in sq}), 15, "duplicate players")
        self.assertGreater(score, 0)

    def test_beats_a_greedy_xi_only_pick(self):
        sq, score = S.optimise_squad(self.pool, budget=1000, iterations=6000, seed=3)
        # a naive greedy legal XI is a lower bound on the optimum
        greedy_xi, clubs, spent = [], {}, 0
        for pos, n in ((S.GK, 1), (S.DEF, 3), (S.MID, 4), (S.FWD, 3)):
            taken = 0
            for p in sorted((q for q in self.pool if q["pos"] == pos),
                            key=lambda q: -q["proj"]):
                if taken == n:
                    break
                if clubs.get(p["club"], 0) >= 3 or spent + p["cost"] > 1000:
                    continue
                greedy_xi.append(p)
                clubs[p["club"]] = clubs.get(p["club"], 0) + 1
                spent += p["cost"]
                taken += 1
        self.assertEqual(len(greedy_xi), 11)
        self.assertGreaterEqual(score, S.best_xi(greedy_xi).score)

    def test_fixed_players_and_change_limit(self):
        sq, _ = S.optimise_squad(self.pool, budget=1000, iterations=3000, seed=3)
        fixed = [p["id"] for p in sq]
        same, score = S.optimise_squad(self.pool, budget=1000, fixed=fixed,
                                       max_changes=0, iterations=2000, seed=5)
        self.assertEqual({p["id"] for p in same}, set(fixed),
                         "max_changes=0 must keep the squad")
        self.assertTrue(S.is_valid_squad(same, budget=1000))

    def test_impossible_budget_does_not_crash(self):
        sq, score = S.optimise_squad(self.pool, budget=100, iterations=500, seed=3)
        self.assertIn(len(sq), (0, 15))
        if sq:
            self.assertTrue(S.is_valid_squad(sq, budget=100))

    def test_tight_budget_still_fills_15(self):
        """Regression: the feasibility check must cost the open slots, not the
        cheapest player in any position (a 4.0m GK cannot fill a DEF slot)."""
        players = []
        for pos, n, cost in ((S.GK, 4, 40), (S.DEF, 8, 80), (S.MID, 8, 80), (S.FWD, 5, 80)):
            for _ in range(n):
                players.append(player(len(players), pos, 9.0 if cost == 80 else 1.0,
                                      cost=cost))
        budget = 2 * 40 + 13 * 80          # exactly the cheapest legal 15
        sq, _ = S.optimise_squad(players, budget=budget, iterations=0)
        self.assertEqual(len(sq), 15)
        self.assertTrue(S.is_valid_squad(sq, budget=budget))


class TestOptimiserAlwaysFindsALegalSquad(unittest.TestCase):
    def test_stars_first_can_strand_the_cheap_slots(self):
        """Every cheap player is at club 0, so buying stars first leaves slots
        that only club 0 can fill, and it has room for three. A legal squad
        exists (three at 40, twelve at 50 = 720), so it must be found."""
        players, pid = [], 0
        for pos, n in S.SQUAD_SHAPE.items():
            for k in range(n + 3):
                for cost, proj, club in ((40, 0.1, 0), (50, 1.0, 100 + pid),
                                         (120, 9.0, 200 + pid)):
                    pid += 1
                    players.append({"id": pid, "pos": pos, "club": club,
                                    "cost": cost, "proj": proj})
        squad, _ = S.optimise_squad(players, budget=725, iterations=200)
        self.assertTrue(S.is_valid_squad(squad, 725))


class TestBestSquad(unittest.TestCase):
    """The exact solver behind the Wildcard and Free Hit (planner.best_squad)."""

    def pool(self, seed, sizes, clubs):
        rng = random.Random(seed)
        out = []
        for pos, n in sizes.items():
            for _ in range(n):
                out.append(player(len(out) + 1, pos, round(rng.uniform(0.5, 9.0), 2),
                                  rng.choice([40, 45, 50, 60, 75, 110]),
                                  rng.randrange(clubs)))
        return out

    def test_matches_trying_every_squad(self):
        sizes = {S.GK: 3, S.DEF: 6, S.MID: 6, S.FWD: 4}
        for seed in range(4):
            pool = self.pool(seed, sizes, 12)
            groups = [list(itertools.combinations([p for p in pool if p["pos"] == pos], n))
                      for pos, n in S.SQUAD_SHAPE.items()]
            legal = [sq for sq in (sum(g, ()) for g in itertools.product(*groups))
                     if S.is_valid_squad(sq, 950)]
            for weight in (0.0, 0.15):
                got = PL.best_squad(pool, 950, bench_weight=weight)
                with self.subTest(seed=seed, weight=weight):
                    self.assertGreater(len(legal), 1, "nothing to choose between")
                    self.assertTrue(S.is_valid_squad(got, 950))
                    self.assertAlmostEqual(
                        S.xi_score(got, bench_weight=weight),
                        max(S.xi_score(sq, bench_weight=weight) for sq in legal))

    def test_never_loses_to_the_random_search(self):
        pool = self.pool(5, {S.GK: 30, S.DEF: 90, S.MID: 90, S.FWD: 50}, 20)
        exact = S.xi_score(PL.best_squad(pool, 1000))
        for seed in range(3):
            _, score = S.optimise_squad(pool, 1000, iterations=3000, seed=seed)
            self.assertGreaterEqual(exact, score - 1e-9)

    def test_no_affordable_squad(self):
        pool = self.pool(5, {S.GK: 5, S.DEF: 10, S.MID: 10, S.FWD: 8}, 20)
        self.assertEqual(PL.best_squad(pool, 500), [])
        self.assertEqual(PL.best_squad([], 1000), [])


if __name__ == "__main__":
    unittest.main()
