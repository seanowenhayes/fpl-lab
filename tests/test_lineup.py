"""The lineup advisor: the model's XI must score no worse than your picks."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import lineup as L  # noqa: E402
import squad as S  # noqa: E402

GK, DEF, MID, FWD = S.GK, S.DEF, S.MID, S.FWD


def pick(pos, eid, captain=False, vice=False):
    return {"position": pos, "element": eid, "is_captain": captain,
            "is_vice_captain": vice}


class TestPicksScoring(unittest.TestCase):
    def setUp(self):
        # 15 players, a legal 5-3-2 among the first eleven
        self.el = {i: {"element_type": GK} for i in (1, 2)}
        for i in range(10, 15):
            self.el[i] = {"element_type": DEF}
        for i in range(20, 25):
            self.el[i] = {"element_type": MID}
        for i in range(30, 33):
            self.el[i] = {"element_type": FWD}
        self.proj = {i: 2.0 for i in self.el}
        # the model's choice: strongest at each slot, a 5-3-2
        self.best_xi = [1, 10, 11, 12, 13, 14, 20, 21, 22, 30, 31]
        for i in self.best_xi:
            self.proj[i] = 6.0

    def squad_players(self):
        return [{"id": i, "pos": e["element_type"], "proj": self.proj[i]}
                for i, e in self.el.items()]

    def test_captain_double_is_applied(self):
        picks = [pick(n + 1, i, captain=(i == 30)) for n, i in enumerate(self.best_xi)]
        picks += [pick(12 + n, i) for n, i in enumerate([2, 23, 24, 32])]
        self.assertAlmostEqual(
            L.picks_score(picks, self.proj, self.el),
            sum(self.proj[i] for i in self.best_xi) + self.proj[30])

    def test_a_captain_outside_the_xi_is_not_doubled(self):
        """FPL forbids it; a mid-edit snapshot must not inflate the score."""
        picks = [pick(n + 1, i) for n, i in enumerate(self.best_xi)]
        picks += [pick(12, 32, captain=True), pick(13, 2),
                  pick(14, 23), pick(15, 24)]
        self.assertAlmostEqual(L.picks_score(picks, self.proj, self.el),
                               sum(self.proj[i] for i in self.best_xi))

    def test_leaving_the_best_players_out_lowers_the_score(self):
        """The GW11 failure in one assertion: bought, then benched."""
        # keep the keeper off the armband so the arithmetic below is a plain
        # one-for-one swap and not a swap plus a lost captain double
        self.proj[1] = 3.0
        good = [{"id": i, "pos": self.el[i]["element_type"], "proj": self.proj[i]}
                for i in self.best_xi + [32]]
        model = S.best_xi(good)

        # same fifteen players, model XI -- must match the model's own score
        picks = [pick(n + 1, i, captain=(i == model.captain["id"]))
                 for n, i in enumerate(p["id"] for p in model.xi)]
        picks += [pick(12 + n, p["id"]) for n, p in enumerate(model.bench)]
        self.assertAlmostEqual(L.picks_score(picks, self.proj, self.el),
                               model.score, places=9)

        # now start a 2.0 player instead of a 6.0 one: the gap must be positive
        weak = list(picks)
        weak[0] = pick(1, 2)                     # bench a 6.0 defender
        self.assertNotEqual(model.captain["id"], 1, "captain must not be the keeper")
        self.assertAlmostEqual(model.score - L.picks_score(weak, self.proj, self.el),
                               3.0 - 2.0, places=9)

    def test_shape_reports_formation(self):
        picks = [pick(n + 1, i) for n, i in enumerate(self.best_xi)]
        picks += [pick(12 + n, i) for n, i in enumerate([2, 23, 24, 32])]
        self.assertEqual(L.picks_shape(picks, self.el), (5, 3, 2))
        self.assertIn(L.picks_shape(picks, self.el), S.FORMATIONS)


if __name__ == "__main__":
    unittest.main()
