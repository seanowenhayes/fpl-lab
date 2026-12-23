"""The dashboard shell, on temporary data: no network and no real databases."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import tempfile
import threading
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
from ui import charts, data, jobs, parts  # noqa: E402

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

    def run_app(self, view=None):
        at = AppTest.from_file(APP, default_timeout=30).run()
        if view:
            at.switch_page(f"views/{view}.py").run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at


class TestStatusPage(World):
    def test_it_shows_the_season_and_the_account(self):
        at = self.run_app("status")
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
        at = self.run_app("status")
        self.assertTrue(any("no snapshot" in w.value for w in at.warning))
        self.assertIn("Current gameweek", [m.label for m in at.metric])
        self.assertEqual(len(at.dataframe), 2)

    def test_a_missing_database_says_how_to_build_it(self):
        os.remove(self.path("fpl.db"))
        at = self.run_app("status")
        self.assertTrue(any("./weekly data" in w.value for w in at.warning))
        self.assertFalse(os.path.exists(self.path("fpl.db")), "reading created it")

    def test_an_unreachable_api_is_a_message_not_a_crash(self):
        def down(path):
            raise OSError("offline")
        with mock.patch.object(P, "get", down):
            at = self.run_app("status")
        self.assertTrue(any("FPL API" in w.value for w in at.warning))


class TestTeamPages(World):
    """Overview and My team, against the functions the commands print from."""

    def setUp(self):
        super().setUp()
        self.name = {e["id"]: e["web_name"] for e in self.boot["elements"]}
        self.advice = L.advise(snapshot()["picks"], self.boot, self.fixtures)

    def drawn(self, at, which=0):
        """Player names on one pitch, from the chart the browser is sent."""
        spec = json.loads(at.get("plotly_chart")[which].proto.spec)
        return {t.split("<br>")[0].replace(" (C)", "").replace(" (V)", "")
                for trace in spec["data"] if trace.get("hoverinfo") == "skip"
                for t in trace["text"]}, json.dumps(spec)

    def test_the_overview_matches_the_commands(self):
        at = self.run_app()
        got = {m.label: m.value for m in at.metric}
        best = self.advice["best"]
        self.assertEqual(got["Captain"], self.name[best.captain["id"]])
        self.assertEqual((got["Bank"], got["Free transfers"], got["Chips left"]),
                         ("£1.2m", "1", "1"))
        self.assertIn("GW11 deadline", got)
        names, spec = self.drawn(at)
        self.assertEqual(names, {self.name[p["id"]] for p in best.xi + best.bench})
        self.assertIn(f"{self.name[best.captain['id']]} (C)", spec)

        case = PL.prepare(self.boot, self.fixtures)
        el = {e["id"]: e for e in self.boot["elements"]}
        said = PL.verdict(PL.solve(case)["weeks"][0], case["ft"], 0,
                          PL.namer(self.boot), el)
        self.assertTrue(any(said[1:] in m.value for m in at.markdown), said)

    def test_my_team_shows_the_gap_and_every_player(self):
        at = self.run_app("team")
        got = {m.label: m.value for m in at.metric}
        best, yours = self.advice["best"].score, self.advice["your_score"]
        self.assertEqual(got, {"Your picks": f"{yours:.2f}", "Model's XI": f"{best:.2f}",
                               "Gap": f"{best - yours:+.2f}"})
        fifteen = {self.name[p["element"]] for p in snapshot()["picks"]}
        self.assertEqual(self.drawn(at, 0)[0], fifteen)
        self.assertEqual(self.drawn(at, 1)[0], fifteen)
        self.assertEqual(len(at.dataframe[-1].value), 15)

    def test_viewing_records_nothing(self):
        with mock.patch.dict(os.environ, {"FPL_JOURNAL": "1"}), \
                mock.patch.object(PL.J, "connect") as connect:
            self.run_app()
            self.run_app("team")
        connect.assert_not_called()
        self.assertEqual(data.coverage(data.JOURNAL_DB)["rows"].tolist(), [0])

    def test_the_plan_is_solved_again_only_when_the_team_changes(self):
        with mock.patch.object(PL, "solve", wraps=PL.solve) as solve:
            self.run_app()
            self.run_app()
            self.assertEqual(solve.call_count, 1)
            changed = snapshot()
            changed["transfers"]["bank"] = 40
            with open(self.snap, "w") as fh:
                json.dump(changed, fh)
            self.run_app()
            self.assertEqual(solve.call_count, 2)

    def test_the_solve_does_not_block_the_page(self):
        """The solver may only finish once the rest of the page has been drawn."""
        drawn, waited, show = threading.Event(), [], charts.show

        def solve(case):
            waited.append(drawn.wait(10))

        def showing(*args, **kw):
            show(*args, **kw)
            drawn.set()
        with mock.patch.object(PL, "solve", solve), \
                mock.patch.object(charts, "show", showing):
            at = self.run_app()
        self.assertEqual(waited, [True])
        self.assertTrue(any("no feasible plan" in w.value for w in at.warning))
        self.assertIn("Captain", [m.label for m in at.metric])

    def test_missing_data_is_a_message(self):
        for e in self.boot["events"]:
            e["is_next"] = False
        for view in (None, "team"):
            at = self.run_app(view)
            self.assertTrue(any("season is over" in w.value for w in at.warning), view)
        os.remove(self.path("fpl.db"))
        self.assertTrue(any("does not exist" in w.value for w in self.run_app().warning))
        os.remove(self.snap)
        for view in (None, "team"):
            at = self.run_app(view)
            self.assertTrue(any("no snapshot" in w.value for w in at.warning), view)

    def test_opponents_cover_double_and_blank_gameweeks(self):
        games = [{"event": 5, "team_h": 1, "team_a": 2}, {"event": 5, "team_h": 3, "team_a": 1}]
        got = parts.opponents(self.boot, games, 5)
        self.assertEqual(got[1], "C02 (H), C03 (A)")
        self.assertNotIn(4, got)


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

    def test_a_pitch_marks_changes_and_a_grid_reads_top_down(self):
        who = [{"pos": min(k // 3 + 1, 4), "label": f"P{k}", "under": "", "value": 1.0,
                "hover": "", "changed": k == 5} for k in range(11)]
        for name in charts.THEMES:
            fig = charts.pitch(who, [], "Swapped", name=name)
            self.assertEqual([t.name for t in fig.data if t.showlegend],
                             ["Same place", "Swapped"])
            self.assertTrue(fig.layout.showlegend)
            grid = charts.heatmap(["a"], ["GW1"], [[1.0]], [["1"]], [[""]], "Points",
                                  x="Gameweek", y="Player", name=name)
            self.assertEqual(grid.layout.yaxis.autorange, "reversed")
        light, dark = charts.sequential("light"), charts.sequential("dark")
        self.assertEqual([charts.ink_on(v, 1, s) for s in (light, dark) for v in (0, 1)],
                         ["#000000", "#ffffff", "#ffffff", "#000000"])
        self.assertFalse(charts.pitch(who[:5], []).layout.showlegend)


if __name__ == "__main__":
    unittest.main()
