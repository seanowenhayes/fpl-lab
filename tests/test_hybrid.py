"""The hybrid model: how it combines the two, and what the journal makes of it."""
from __future__ import annotations

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import hybrid as Y  # noqa: E402
import journal as J  # noqa: E402
import policies as PO  # noqa: E402

DEADLINE = "2026-12-26T11:00:00Z"


def player(i=1, team=1, minutes=900, form=5.0):
    return {"id": i, "team": team, "minutes": minutes, "form": form}


def combine(e, recent=60.0, playing=(1,), games=10):
    return Y.combine([e], {1: 4.0}, {1: 6.0}, {1: 60.0}, {1: recent}, playing,
                     {1: games})[1]


class TestCombine(unittest.TestCase):
    def test_average_then_form(self):
        self.assertAlmostEqual(combine(player()), 0.8 * 5.0 + 0.2 * 5.0)

    def test_recent_minutes_move_only_the_second_model(self):
        # not played lately: half of its 6 points is left
        self.assertAlmostEqual(combine(player(), recent=0.0), 0.8 * (3 + 4) / 2 + 1.0)
        self.assertAlmostEqual(combine(player(), recent=90.0), 0.8 * (7.5 + 4) / 2 + 1.0)

    def test_no_fixture_or_no_minutes_is_zero(self):
        self.assertEqual(combine(player(), playing=()), 0.0)
        self.assertEqual(combine(player(minutes=0)), 0.0)

    def test_form_waits_for_three_matches(self):
        self.assertAlmostEqual(combine(player(), games=2), 5.0)

    def test_live_form_is_text(self):
        self.assertAlmostEqual(combine(player(form="5.0")), 5.0)


class TestRecentMinutes(unittest.TestCase):
    def test_only_the_last_gameweeks_before_the_deadline(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE player_gw (element_id, gw, minutes)")
        con.executemany("INSERT INTO player_gw VALUES (?,?,?)", [
            (1, 1, 90), (1, 2, 90), (1, 3, 180), (1, 4, 90),     # GW3 was a double
            (2, 1, 90), (2, 4, 90)])
        self.assertEqual(Y.recent_minutes(con, 4, 2), {1: 90.0})
        self.assertEqual(Y.recent_minutes(con, 4)[2], 30.0, "a missed week counts as 0")
        self.assertEqual(Y.recent_minutes(con, 1), {})


class TestForecastHook(unittest.TestCase):
    def test_a_case_can_carry_its_own_forecast(self):
        weeks = {g: {1: float(g)} for g in (37, 38)}
        self.assertEqual(PO.ahead({"gw": 37, "forecast": weeks}, 5), [{1: 37.0}, {1: 38.0}])


class TestTrialScores(unittest.TestCase):
    def setUp(self):
        self.con, self.db = J.connect(":memory:"), sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)
        self.addCleanup(self.db.close)
        self.db.executescript(f"""
            CREATE TABLE events (id, deadline_time, finished);
            INSERT INTO events VALUES (17, '{DEADLINE}', 1);
            CREATE TABLE player_gw (element_id, gw, total_points);
            INSERT INTO player_gw VALUES (1, 17, 2), (2, 17, 12);""")

    def record(self, ts, shipped, trials):
        J.record_state(self.con, {"events": [{"id": 17, "is_next": True}], "elements": []},
                       {17: shipped}, ts=ts, trials=trials)

    def test_the_last_record_before_the_deadline_is_scored(self):
        self.record("2026-12-25T09:00:00.0Z", {1: 5.0, 2: 4.0}, {"hybrid": {17: {1: 9.0}}})
        self.record("2026-12-26T09:00:00.0Z", {1: 5.0, 2: 4.0},
                    {"hybrid": {17: {1: 4.0, 2: 5.0}}})
        self.record("2026-12-26T12:00:00.0Z", {2: 12.0}, {"hybrid": {17: {2: 12.0}}})
        (row,) = J.trial_scores(self.con, self.db)
        self.assertEqual((row["gw"], row["n"]), (17, 2))
        self.assertEqual((row["shipped"]["best"], row["trial"]["best"]), (2, 12))
        self.assertAlmostEqual(row["trial"]["rmse"], ((2 ** 2 + 7 ** 2) / 2) ** 0.5)

    def test_records_without_a_trial_are_left_out(self):
        self.record("2026-12-26T09:00:00.0Z", {1: 5.0}, None)
        self.assertEqual(J.trial_scores(self.con, self.db), [])

    def test_a_journal_from_before_the_trial(self):
        self.con.execute("DROP TABLE trial_projections")
        self.assertEqual(J.trial_scores(self.con, self.db), [])


if __name__ == "__main__":
    unittest.main()
