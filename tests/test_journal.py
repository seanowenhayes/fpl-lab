"""The journal: nothing after the deadline, and an honest points split."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import journal as J  # noqa: E402
import squad as S  # noqa: E402

DEADLINE = "2026-12-26T11:00:00Z"
POS = {1: S.GK, **{i: S.DEF for i in (2, 3, 4)}, **{i: S.MID for i in (5, 6, 7, 8)},
       **{i: S.FWD for i in (9, 10, 11)}, 12: S.GK, 13: S.DEF, 14: S.MID, 15: S.DEF}


class JournalCase(unittest.TestCase):
    def setUp(self):
        self.con = J.connect(":memory:")
        self.addCleanup(self.con.close)


class TestNoHindsight(JournalCase):
    def test_the_last_advice_before_the_deadline_wins(self):
        for ts, tag in (("2026-12-24T09:00:00.000000Z", "early"),
                        ("2026-12-26T10:59:59.500000Z", "last"),
                        ("2026-12-26T11:00:00.100000Z", "late")):
            J.record_advice("lineup", 17, {"tag": tag}, con=self.con, ts=ts)
        self.assertEqual(J.advice_before(self.con, "lineup", 17, DEADLINE)["tag"], "last")

    def test_only_late_advice_counts_as_none(self):
        J.record_advice("lineup", 17, {}, con=self.con, ts="2026-12-27T09:00:00.0Z")
        self.assertIsNone(J.advice_before(self.con, "lineup", 17, DEADLINE))

    def test_running_a_tool_by_hand_records_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            fp = os.path.join(d, "j.db")
            with mock.patch.object(J, "JOURNAL", fp), \
                    mock.patch.dict(os.environ, clear=False) as env:
                env.pop("FPL_JOURNAL", None)
                J.record_advice("lineup", 17, {})
            self.assertFalse(os.path.exists(fp))


class TestRecordState(JournalCase):
    def test_state_is_kept_per_write(self):
        boot = {"events": [{"id": 17, "is_next": True}],
                "elements": [{"id": 1, "now_cost": 50, "status": "s",
                              "chance_of_playing_next_round": 0,
                              "news": "Suspended until 30 Dec",
                              "selected_by_percent": "1.5", "form": "2.0"}]}
        for ts in ("a", "b"):
            J.record_state(self.con, boot, {17: {1: 0.0}, 18: {1: 3.0}}, {"picks": []}, ts)
        count = lambda t: self.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        self.assertEqual([count(t) for t in ("players", "projections", "squads")],
                         [2, 2, 2])


class TestReview(JournalCase):
    def test_each_decision_is_scored_on_its_own(self):
        actual = {i: (2, 90) for i in POS}
        actual[5], actual[9], actual[2], actual[13] = (10, 90), (6, 90), (0, 0), (4, 90)
        J.record_advice("lineup", 17, {"xi": list(range(1, 12)), "captain": 5, "vice": 9,
                                       "bench": [12, 13, 14, 15]},
                        con=self.con, ts="2026-12-25T09:00:00.0Z")
        J.record_advice("transfers", 17, {"in": [5], "out": [6], "hits": 1},
                        con=self.con, ts="2026-12-25T09:00:00.0Z")
        picks = {"active_chip": "3xc",
                 "entry_history": {"event_transfers_cost": 4},
                 "picks": [{"element": i, "multiplier": 3 if i == 9 else int(i < 12)}
                           for i in POS]}
        got = J.review(self.con, 17, DEADLINE, actual, POS, picks,
                       [{"event": 17, "element_in": 9, "element_out": 10},
                        {"event": 16, "element_in": 5, "element_out": 6}])
        # advised: defender 2 did not play, so 13 (4 pts) comes on
        self.assertEqual((got["xi"], got["captain"], got["moves"]), (36, 10, 10 - 2 - 4))
        self.assertEqual((got["your_xi"], got["your_captain"], got["your_moves"]),
                         (32, 12, 6 - 2 - 4))

    def test_a_free_hit_is_not_graded_as_transfers(self):
        picks = {"active_chip": "freehit", "picks": [],
                 "entry_history": {"event_transfers_cost": 0}}
        self.assertNotIn("your_moves", J.review(self.con, 17, DEADLINE, {}, POS, picks, []))


if __name__ == "__main__":
    unittest.main()
