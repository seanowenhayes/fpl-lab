"""The dashboard shell, on temporary data: no network and no real databases."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "research")]

from streamlit.testing.v1 import AppTest  # noqa: E402

import lineup as L  # noqa: E402
import planner as PL  # noqa: E402
import projection as P  # noqa: E402
import refresh_state as RS  # noqa: E402
import week as W  # noqa: E402
from ui import charts, data, jobs  # noqa: E402

for _name in ("streamlit.runtime.caching.cache_data_api",
              "streamlit.runtime.scriptrunner_utils.script_run_context"):
    logging.getLogger(_name).setLevel(logging.ERROR)      # "no runtime" is expected here

SHAPE = [1] * 2 + [2] * 5 + [3] * 5 + [4] * 3
APP = os.path.join(ROOT, "ui", "app.py")


def bootstrap():
    """Twenty clubs, one squad's worth of players plus one spare per position."""
    teams = [{"id": i, "name": f"Club {i}", "short_name": f"C{i:02d}"}
             for i in range(1, 21)]
    elements = [{
        "id": n, "web_name": f"Player {n}", "team": n, "element_type": pos,
        "now_cost": 50, "minutes": 900, "total_points": 30 + n, "form": "3.0",
        "status": "a", "news": "", "chance_of_playing_next_round": None,
        "selected_by_percent": "5.0"} for n, pos in enumerate(SHAPE + [1, 2, 3, 4], 1)]
    events = [{"id": g, "finished": g < 11, "is_current": g == 10, "is_next": g == 11,
               "deadline_time": f"2026-12-{g:02d}T11:00:00Z"} for g in range(1, 21)]
    return {"teams": teams, "elements": elements, "events": events,
            "chips": [{"name": "wildcard", "start_event": 2, "stop_event": 19},
                      {"name": "freehit", "start_event": 2, "stop_event": 19}]}


def fixture_list():
    out = []
    for g in range(1, 21):
        for k in range(10):
            home, away = k + 1, 11 + (k + g) % 10
            done = g < 11
            out.append({"id": len(out) + 1, "event": g, "team_h": home, "team_a": away,
                        "finished": done, "team_h_score": (home + g) % 3 if done else None,
                        "team_a_score": g % 2 if done else None,
                        "team_h_difficulty": 3, "team_a_difficulty": 3,
                        "kickoff_time": f"2026-12-{g:02d}T15:00:00Z"})
    return out


def snapshot():
    order = [1, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14, 2, 7, 12, 15]     # a legal 4-4-2
    return {"picks_last_updated": "2026-12-10T09:00:00Z",
            "picks": [{"position": n, "element": i, "selling_price": 50,
                       "purchase_price": 50, "is_captain": n == 11,
                       "is_vice_captain": n == 10} for n, i in enumerate(order, 1)],
            "transfers": {"bank": 12, "value": 750, "limit": 2, "made": 1},
            "chips": [{"name": "wildcard", "status": "played@5", "start": 2, "stop": 19},
                      {"name": "freehit", "status": "available", "start": 2, "stop": 19}]}


class World(unittest.TestCase):
    """Temporary files and a canned API in place of the real ones."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.boot, self.fixtures = bootstrap(), fixture_list()
        self.snap = self.path("my-team.json")
        with open(self.snap, "w") as fh:
            json.dump(snapshot(), fh)
        for db, ddl in (("fpl.db", "CREATE TABLE teams (id INTEGER)"),
                        ("journal.db", "CREATE TABLE advice (ts TEXT)")):
            con = sqlite3.connect(self.path(db))
            con.execute(ddl)
            con.commit()
            con.close()
        payload = {"/bootstrap-static/": self.boot, "/fixtures/": self.fixtures}
        for target, name, value in (
                (P, "get", lambda path: payload[path]),
                (P, "team_xg_by_fixture", lambda con=None: {}),
                (P, "SNAPSHOT", self.snap), (RS, "SNAPSHOT", self.snap),
                (data, "FPL_DB", self.path("fpl.db")),
                (data, "JOURNAL_DB", self.path("journal.db")),
                (jobs, "FOLDER", self.path("jobs"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        data.refresh()
        self.addCleanup(data.refresh)

    def path(self, name):
        return os.path.join(self.dir, name)

    def run_app(self):
        at = AppTest.from_file(APP, default_timeout=30).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at


class TestStatusPage(World):
    def test_it_shows_the_season_and_the_account(self):
        at = self.run_app()
        got = {m.label: m.value for m in at.metric}
        self.assertEqual(got["Current gameweek"], "GW10")
        self.assertEqual(got["Next deadline"], "GW11")
        self.assertEqual(got["Bank"], "£1.2m")
        self.assertEqual(got["Free transfers"], "1")
        chips = next(m.value for m in at.markdown if "Chips left" in m.value)
        self.assertIn("Free Hit", chips)
        self.assertNotIn("Wildcard", chips)

    def test_a_missing_snapshot_leaves_the_rest_of_the_page(self):
        os.remove(self.snap)
        at = self.run_app()
        self.assertTrue(any("no snapshot" in w.value for w in at.warning))
        self.assertIn("Current gameweek", [m.label for m in at.metric])
        self.assertEqual(len(at.dataframe), 2)

    def test_a_missing_database_says_how_to_build_it(self):
        os.remove(self.path("fpl.db"))
        at = self.run_app()
        self.assertTrue(any("./weekly data" in w.value for w in at.warning))
        self.assertFalse(os.path.exists(self.path("fpl.db")), "reading created it")

    def test_an_unreachable_api_is_a_message_not_a_crash(self):
        def down(path):
            raise OSError("offline")
        with mock.patch.object(P, "get", down):
            at = self.run_app()
        self.assertTrue(any("FPL API" in w.value for w in at.warning))


class TestReadOnly(World):
    def test_a_page_cannot_write_to_the_journal(self):
        with self.assertRaises(Exception) as got:
            data.query("INSERT INTO advice VALUES ('x') RETURNING ts",
                       path=data.JOURNAL_DB)
        self.assertIn("readonly", str(got.exception))
        self.assertEqual(data.coverage(data.JOURNAL_DB)["rows"].tolist(), [0])

    def test_a_table_dropped_mid_rebuild_is_unavailable(self):
        with self.assertRaises(data.Unavailable):
            data.query("SELECT * FROM elements")


class TestCalculations(World):
    """The functions pages share with the terminal commands."""

    def test_lineup_advice_is_consistent_and_records_nothing(self):
        picks = snapshot()["picks"]
        with mock.patch.object(L.J, "record_advice") as record:
            got = L.advise(picks, self.boot, self.fixtures)
        record.assert_not_called()
        self.assertEqual(got["gw"], 11)
        self.assertGreaterEqual(got["best"].score, got["your_score"] - 1e-9)
        self.assertAlmostEqual(got["model_score_gw"], got["best"].score)
        after = (set(got["your_xi"]) - set(got["swaps_out"])) | set(got["swaps_in"])
        self.assertEqual(after, {p["id"] for p in got["best"].xi})

    def test_the_plan_is_never_worse_than_holding(self):
        case = PL.prepare(self.boot, self.fixtures, horizon=2)
        with mock.patch.object(PL.J, "record_advice") as record:
            got = PL.solve(case)
        record.assert_not_called()
        self.assertEqual((case["gws"], case["bank"], case["ft"]), ([11, 12], 12, 1))
        self.assertEqual(len(got["weeks"]), 2)
        self.assertEqual(sum(w["hits"] for w in got["weeks"]), 0)
        self.assertGreater(got["hold_points"], 0)

    def test_gameweek_status_counts_down_to_the_deadline(self):
        now = datetime(2026, 12, 11, 9, tzinfo=timezone.utc)
        self.assertEqual(W.gameweek_status(self.boot, now)["seconds_left"], 7200)
        for e in self.boot["events"]:
            e["is_next"] = False
        self.assertIsNone(W.gameweek_status(self.boot, now)["seconds_left"])


class TestCharts(unittest.TestCase):
    def test_bars_are_ranked_and_styled_in_both_modes(self):
        for name in charts.THEMES:
            fig = charts.ranked_bars(["a", "b", "c"], [2.0, 3.0, 1.0], "points", name=name)
            self.assertEqual(list(fig.data[0].y), ["c", "a", "b"])
            self.assertEqual(fig.layout.xaxis.title.text, "Points")
            self.assertEqual(fig.layout.font.color, charts.THEMES[name]["ink"])


if __name__ == "__main__":
    unittest.main()
