"""The history adapter that lets ds_model be graded on past seasons."""
from __future__ import annotations

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "research"))

import ds_hist as H  # noqa: E402
import ds_model as D  # noqa: E402

SRC_COLS = H.HIST_COLS + ("pos", "value", "player")


def src_db():
    con = sqlite3.connect(":memory:")
    con.executescript(f"""
        CREATE TABLE teams_hist (season TEXT, team_code INTEGER, short_name TEXT);
        CREATE TABLE fixtures_hist (season TEXT, fixture_id INTEGER, gw INTEGER,
            team_h_code INTEGER, team_a_code INTEGER, team_h_score INTEGER,
            team_a_score INTEGER, finished INTEGER);
        CREATE TABLE player_gw_hist ({", ".join(SRC_COLS)});
    """)
    for s in ("2023-24", "2024-25"):
        con.executemany("INSERT INTO teams_hist VALUES (?,?,?)",
                        [(s, 3, "ARS"), (s, 7, "AVL")])
    rows = []

    def add(season, code, gw, fid, team, pts, pos="MID"):
        vals = dict.fromkeys(SRC_COLS, 0)
        vals.update(season=season, element_code=code, gw=gw, fixture_id=fid,
                    team_code=team, was_home=1, minutes=90, total_points=pts,
                    pos=pos, value=55, player=f"P{code}")
        rows.append(tuple(vals[c] for c in SRC_COLS))

    add("2023-24", 1, 1, 1, 3, 50)          # last season: must stay history
    for gw in (1, 2, 3, 4):
        add("2024-25", 1, gw, 10 + gw, 3 if gw < 3 else 7, 2)  # moves at GW3
    add("2024-25", 2, 2, 12, 3, 4)          # double gameweek: two fixtures
    add("2024-25", 2, 2, 99, 3, 5)
    con.executemany(f"INSERT INTO player_gw_hist VALUES "
                    f"({','.join('?' * len(SRC_COLS))})", rows)
    return con


class TestSeasonDb(unittest.TestCase):
    def setUp(self):
        self.src = src_db()
        self.db, self.rows = H.season_db(self.src, "2024-25")

    def tearDown(self):
        self.db.close()
        self.src.close()

    def test_history_table_holds_earlier_seasons_only(self):
        seasons = {r[0] for r in self.db.execute(
            "SELECT DISTINCT season FROM player_gw_hist")}
        self.assertEqual(seasons, {"2023-24"})
        self.assertEqual(D.current_season(self.db), "2024-25")
        self.assertEqual(D.previous_seasons(self.db, 2), ["2023-24"])

    def test_double_gameweek_is_summed_like_the_live_endpoint(self):
        (pts,), = self.db.execute("SELECT total_points FROM player_gw "
                                  "WHERE element_id = 2 AND gw = 2").fetchall()
        self.assertEqual(pts, 9)

    def test_club_is_the_one_before_the_deadline(self):
        H.set_elements(self.db, self.rows, 3)
        (team, pts), = self.db.execute(
            "SELECT team_id, total_points FROM elements WHERE id = 1").fetchall()
        self.assertEqual(team, 3)            # moved at GW3: not visible yet
        self.assertEqual(pts, 4)             # GW1-2 only
        H.set_elements(self.db, self.rows, 4)
        (team,), = self.db.execute(
            "SELECT team_id FROM elements WHERE id = 1").fetchall()
        self.assertEqual(team, 7)

    def test_players_with_no_prior_rows_are_not_listed(self):
        H.set_elements(self.db, self.rows, 2)
        ids = {r[0] for r in self.db.execute("SELECT id FROM elements")}
        self.assertEqual(ids, {1})


if __name__ == "__main__":
    unittest.main()
