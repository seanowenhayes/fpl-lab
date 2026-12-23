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

import barry_upgrade as B  # noqa: E402
import chip_calendar as CC  # noqa: E402
import lineup as L  # noqa: E402
import planner as PL  # noqa: E402
import projection as P  # noqa: E402
import refresh_state as RS  # noqa: E402
import squad as S  # noqa: E402
import transfers as T  # noqa: E402
import week as W  # noqa: E402
import wildcard as WC  # noqa: E402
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

    def test_team_scores_by_gameweek_match_the_lineup_command(self):
        at = self.run_app("team")
        rows = at.dataframe[0].value.set_index("Team")
        want = {g: L.advise(snapshot()["picks"], self.boot, self.fixtures, gw=g)
                for g in range(11, 16)}
        for g, a in want.items():
            self.assertAlmostEqual(rows.loc["Your picks", f"GW{g}"], a["your_score"])
            self.assertAlmostEqual(rows.loc["Model's XI", f"GW{g}"], a["best"].score)
        self.assertAlmostEqual(rows.loc["Model's XI", "Total"],
                               sum(a["best"].score for a in want.values()))
        at.segmented_control(key="team-gw").set_value(13).run()
        self.assertFalse(at.exception)
        got = {m.label: m.value for m in at.metric}
        self.assertEqual(got["Your picks"], f"{want[13]['your_score']:.2f}")
        self.assertEqual(got["Model's XI"], f"{want[13]['best'].score:.2f}")

    def test_viewing_records_nothing(self):
        with mock.patch.dict(os.environ, {"FPL_JOURNAL": "1"}), \
                mock.patch.object(PL.J, "connect") as connect:
            self.run_app()
            self.run_app("team")
            self.run_app("transfers")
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

        def solve(case, **kw):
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


class TestPlayersPage(World):
    """Against a small archive: player 5 is code 1005, and another player had id 5."""

    def setUp(self):
        super().setUp()
        con = sqlite3.connect(self.path("fpl.db"))
        con.executescript("""
            CREATE TABLE elements (id INTEGER, code INTEGER);
            CREATE TABLE player_proj (element_id INTEGER, event INTEGER, proj REAL);
            CREATE TABLE player_gw (element_id, gw, team_id, minutes, total_points,
                goals_scored, assists, expected_goals, expected_assists, bonus,
                clean_sheets);
            CREATE TABLE player_gw_hist (season, element_code, team, minutes, starts,
                total_points, goals_scored, assists, expected_goals, expected_assists);
            INSERT INTO teams VALUES (1);
            INSERT INTO elements VALUES (5, 1005), (6, 1006);
            INSERT INTO player_gw VALUES (5, 1, 5, 90, 6, 1, 0, 0.4, 0.1, 0, 0),
                                         (5, 2, 5, 45, 1, 0, 0, NULL, NULL, 0, 0);
            INSERT INTO player_gw_hist VALUES
                ('2021-22', 1005, 'OLD', 90, NULL, 2, 0, 0, NULL, NULL),
                ('2025-26', 1005, 'NEW', 90, 1, 9, 1, 0, 0.5, 0.2),
                ('2025-26', 1005, 'NEW', 0, 0, 0, 0, 0, 0.0, 0.0),
                ('2025-26', 5, 'BAD', 90, 1, 99, 9, 9, 9.0, 9.0),
                ('2026-27', 1005, 'NEW', 90, 1, 50, 5, 5, 5.0, 5.0);""")
        for g in (11, 12):
            proj = P.project(self.boot, self.fixtures, g)[0]
            con.executemany("INSERT INTO player_proj VALUES (?, ?, ?)",
                            [(i, g, p) for i, p in proj.items() if p > 0])
        con.commit()
        con.close()

    def journal(self):
        con = PL.J.connect(self.path("journal.db"))
        for ts, proj in (("2026-12-09T09:00:00.0Z", {11: {5: 3.0}}),
                         ("2026-12-10T09:00:00.0Z", {11: {6: 2.0}}),
                         ("2026-12-10T10:00:00.0Z", {12: {5: 2.0}})):
            PL.J.record_state(con, self.boot, proj, ts=ts)
        con.close()

    def chart(self, at, kind):
        specs = [json.loads(c.proto.spec) for c in at.get("plotly_chart")]
        return next(s for s in specs if s["data"][0]["type"] == kind)

    def open(self, player):
        at = self.run_app("players")
        at.selectbox(key="player").select(player).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at

    def test_the_waterfall_adds_up_to_the_stored_projection(self):
        bars = self.chart(self.open(5), "waterfall")["data"][0]
        *deltas, total = [float(t) for t in bars["text"]]
        stored = data.stored_projection(5, 11)
        self.assertAlmostEqual(total, stored, places=2)
        self.assertAlmostEqual(sum(deltas), stored, delta=0.005 * len(deltas) + 0.005)
        self.assertEqual(bars["measure"][-1], "total")
        self.assertIn(f"C{11 + (4 + 11) % 10:02d} (H)", bars["x"])

    def test_a_double_shows_both_games_and_a_blank_says_so(self):
        now = [f for f in self.fixtures if f["event"] == 11]
        now[4]["event"] = 12                      # club 5 blanks in GW11, doubles in GW12
        at = self.open(5)
        self.assertTrue(any("No game in GW11" in i.value for i in at.info))
        at.segmented_control(key="when").set_value(12).run()
        self.assertFalse(at.exception)
        steps = self.chart(at, "waterfall")["data"][0]["x"]
        self.assertEqual(len([s for s in steps if s.endswith(("(H)", "(A)"))]), 2)

    def test_two_games_against_one_club_keep_separate_bars(self):
        extra = dict(next(f for f in self.fixtures
                          if f["event"] == 11 and f["team_h"] == 5), id=999)
        self.fixtures.append(extra)
        x = self.chart(self.open(5), "waterfall")["data"][0]["x"]
        self.assertEqual(len(set(x)), len(x))

    def test_past_seasons_follow_the_player_not_the_id(self):
        got = data.past_seasons(5)
        self.assertEqual(got["season"].tolist(), ["2021-22", "2025-26"])
        self.assertEqual(got["points"].tolist(), [2, 9])
        self.assertEqual(got["games"].tolist(), [1, 1])
        self.assertTrue(got["xg"].isna()[0])
        self.open(5)

    def test_history_comes_from_the_journal(self):
        self.journal()
        got = data.recorded(5, 11)
        self.assertEqual(got["price"].tolist(), [5.0, 5.0, 5.0])
        self.assertEqual(got["proj"].tolist()[:2], [3.0, 0.0])
        self.assertTrue(got["proj"].isna()[2], "that record did not cover GW11")
        before = data.coverage(data.JOURNAL_DB)["rows"].tolist()
        self.open(5)
        self.assertEqual(data.coverage(data.JOURNAL_DB)["rows"].tolist(), before)

    def test_filters_narrow_the_list_and_keep_the_player_open(self):
        at = self.open(5)
        at.pills(key="pos").set_value(["GKP"]).run()
        self.assertTrue(any(c.value.startswith("3 players") for c in at.caption))
        self.assertEqual(at.selectbox(key="player").value, 5)
        at.toggle(key="only").set_value(True).run()
        self.assertTrue(any(c.value.startswith("2 players") for c in at.caption))
        at.multiselect(key="clubs").set_value(["C16"]).run()
        self.assertFalse(at.exception)
        self.assertTrue(any("No player matches" in i.value for i in at.info))

    def test_the_address_opens_a_player(self):
        at = AppTest.from_file(APP, default_timeout=30).run()
        at.switch_page("views/players.py")
        at.query_params["player"] = "7"
        at.run()
        self.assertEqual(at.selectbox(key="player").value, 7)

    def test_missing_tables_and_snapshot_are_messages(self):
        os.remove(self.path("fpl.db"))
        os.remove(self.snap)
        at = self.run_app("players")
        self.assertTrue(any("does not exist" in w.value for w in at.warning))
        self.chart(at, "waterfall")               # the projection still draws


class TestFixturesPage(World):
    """Club 5 blanks in GW11 and doubles in GW12."""

    def setUp(self):
        super().setUp()
        next(f for f in self.fixtures if f["event"] == 11 and f["team_h"] == 5)["event"] = 12
        con = sqlite3.connect(self.path("fpl.db"))
        con.executescript("""
            CREATE TABLE player_gw (element_id INTEGER, gw INTEGER);
            CREATE TABLE team_fixture_proj (event INTEGER, team_id INTEGER,
                opponent_id INTEGER, was_home INTEGER, lambda_for REAL,
                lambda_against REAL, p_clean_sheet REAL, fdr INTEGER);""")
        rat, short = P.build_ratings(self.boot, self.fixtures)
        self.stored = {}
        for g in range(11, 19):
            totals = P.team_totals(P.fixture_forecast(rat, short, self.fixtures, g))
            self.stored[g] = totals
            con.executemany("INSERT INTO team_fixture_proj VALUES (?,?,0,0,?,?,?,0)",
                            [(g, t, *row) for t, row in totals.items()])
        con.commit()
        con.close()

    def grid(self, at):
        return json.loads(at.get("plotly_chart")[0].proto.spec)

    def show(self, at, view):
        at.segmented_control(key="view").set_value(view).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at.dataframe[0].value.set_index("Club")

    def test_values_match_the_stored_projection(self):
        at = self.run_app("fixtures")
        for view, k in (("Expected goals", 0), ("Clean-sheet chance", 2)):
            table = self.show(at, view)
            for g, totals in self.stored.items():
                for t in range(1, 21):
                    shown = table.loc[f"Club {t}", f"GW{g}"]
                    if t in totals:
                        self.assertAlmostEqual(shown, totals[t][k])
                    else:
                        self.assertTrue(shown is None or shown != shown)
        self.assertFalse(any("holds other values" in c.value for c in at.caption))

    def test_a_double_shows_both_games_and_a_blank_shows_none(self):
        at = self.run_app("fixtures")
        spec = self.grid(at)
        self.assertEqual([(a["x"], a["y"], a["text"]) for a in spec["layout"]["annotations"]
                          if a["y"] == "Club 5"], [("GW11", "Club 5", "No game")])
        row = spec["data"][0]["y"].index("Club 5")
        self.assertEqual(spec["data"][0]["text"][row][1].count("(H)"), 2)
        self.assertEqual(spec["data"][0]["customdata"][row][1].count("clean sheet"), 2)
        self.show(at, "FPL difficulty")
        spec = self.grid(at)
        row = spec["data"][0]["y"].index("Club 5")
        self.assertIn("3 and 3", spec["data"][0]["text"][row][1])
        at.selectbox(key="team-id").select(5).run()
        self.assertFalse(at.exception)
        games = next(d.value for d in at.dataframe if "Goals against" in d.value)
        self.assertEqual(games["GW"].tolist()[:4], [11, 12, 12, 13])
        self.assertEqual(games["Opponent"][0], "No game")

    def test_other_stored_values_are_pointed_out(self):
        con = sqlite3.connect(self.path("fpl.db"))
        con.execute("UPDATE team_fixture_proj SET lambda_for = 9 WHERE team_id = 7")
        con.commit()
        con.close()
        at = self.run_app("fixtures")
        self.assertTrue(any("holds other values" in c.value for c in at.caption))

    def test_results_turn_each_match_to_the_team(self):
        away = next(f for f in self.fixtures if f["event"] == 3 and f["team_a"] == 14)
        with mock.patch.object(P, "team_xg_by_fixture",
                               lambda con=None: {away["id"]: (0.5, 2.5)}):
            got = data.results(14)
        self.assertEqual(len(got), 10)
        r = next(r for r in got if r["gw"] == 3)
        self.assertEqual((r["home"], r["opponent"], r["xg"], r["xg_against"]),
                         (False, away["team_h"], 2.5, 0.5))
        self.assertEqual((r["scored"], r["conceded"]),
                         (away["team_a_score"], away["team_h_score"]))
        self.assertIsNone(got[0]["xg"])

    def test_links_open_a_team_and_its_players(self):
        at = AppTest.from_file(APP, default_timeout=30).run()
        at.switch_page("views/fixtures.py")
        at.query_params["team"] = "7"
        at.run()
        self.assertEqual(at.selectbox(key="team-id").value, 7)
        at = AppTest.from_file(APP, default_timeout=30).run()
        at.switch_page("views/players.py")
        at.query_params["club"] = "C07"
        at.run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        self.assertEqual(at.multiselect(key="clubs").value, ["C07"])
        at.multiselect(key="clubs").set_value([]).run()
        self.assertEqual(at.multiselect(key="clubs").value, [], "the link must not stick")

    def test_missing_data_is_a_message(self):
        os.remove(self.path("fpl.db"))
        at = self.run_app("fixtures")
        self.assertTrue(any("does not exist" in w.value for w in at.warning))
        self.assertEqual(self.grid(at)["data"][0]["type"], "heatmap")
        for e in self.boot["events"]:
            e["is_next"] = False
        data.refresh()
        at = self.run_app("fixtures")
        self.assertTrue(any("season is over" in w.value for w in at.warning))


class TestTransfersPage(World):
    """Against the functions the commands print from, with the same settings."""

    def setUp(self):
        super().setUp()
        # three upgrades worth making, so that there is something to rank
        for i, points in ((17, 150), (18, 140), (19, 160)):
            self.boot["elements"][i - 1]["total_points"] = points
        self.name = PL.namer(self.boot)

    def state(self):
        return P.load_squad(None)

    def open(self, section=None):
        at = AppTest.from_file(APP, default_timeout=30).run()
        at.switch_page("views/transfers.py")
        if section:
            at.session_state["section"] = section
        at.run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at

    def table(self, at, column):
        return next(d.value for d in at.dataframe if column in d.value)

    def said(self, at):
        return " ".join(e.value for kind in (at.markdown, at.caption, at.info, at.warning)
                        for e in kind)

    def test_the_verdict_and_plan_match_the_command(self):
        at = self.open()
        case = PL.prepare(self.boot, self.fixtures)
        plan = PL.solve(case)
        el = {e["id"]: e for e in self.boot["elements"]}
        self.assertTrue(plan["weeks"][0]["in"], "the test needs a move to show")
        self.assertIn(PL.verdict(plan["weeks"][0], case["ft"], 0, self.name, el)[1:],
                      self.said(at))
        self.assertIn("Transfer verdict", self.said(at))
        got = {m.label: m.value for m in at.metric}
        self.assertEqual((got["Plan"], got["No transfers"]),
                         (f"{plan['points']:.1f}", f"{plan['hold_points']:.1f}"))
        weeks = self.table(at, "Captain")
        self.assertEqual(weeks["Gameweek"].tolist(), case["gws"])
        self.assertEqual(weeks["Plan"].tolist(), [w["xi_pts"] for w in plan["weeks"]])

    def test_other_settings_are_solved_but_are_not_the_verdict(self):
        at = self.open()
        at.segmented_control(key="plan-hits").set_value(2).run()
        at.segmented_control(key="plan-horizon").set_value(3).run()
        self.assertFalse(at.exception)
        plan = PL.solve(PL.prepare(self.boot, self.fixtures, horizon=3), max_hits=2)
        self.assertEqual({m.label: m.value for m in at.metric}["Plan"],
                         f"{plan['points']:.1f}")
        self.assertIn("This is not the verdict", self.said(at))
        self.assertNotIn("**Transfer verdict**", self.said(at))

    def test_moves_match_the_command(self):
        at = self.open()
        at.segmented_control(key="moves-horizon").set_value(2).run()
        found = T.search(T.prepare(self.boot, self.fixtures, self.state(), horizon=2))
        tables = [d.value for d in at.dataframe if "Out" in d.value]
        for shown, options in zip(tables, (found["singles"], found["doubles"])):
            self.assertTrue(options)
            self.assertEqual(shown["Gain"].tolist(), [o["gain"] for o in options])
            self.assertEqual(shown["In"].tolist(),
                             [" + ".join(self.name(i) for i in o["in"]) for o in options])
        self.assertEqual(set(tables[1]["Hit"]), {-4}, "one free transfer, two moves")

    def test_chips_match_the_command_and_cover_the_next_set(self):
        at = self.open("Chip timing")
        got = CC.calendar(CC.prepare(self.boot, self.fixtures, self.state()))
        self.assertEqual({m.label: m.value for m in at.metric}["Best week for Free Hit"],
                         f"GW{got['best_fh']['gw']}")
        shown = self.table(at, "Free Hit gain")
        self.assertEqual(shown["Free Hit gain"].tolist(), [r["fh"] for r in got["rows"]])
        self.assertEqual(shown["Gameweek"].tolist(), list(range(11, 20)))
        self.assertEqual(data.chip_sets(), [(11, 19), (20, 20)])
        at.segmented_control(key="chip-set").set_value(20).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])

    def test_a_used_free_hit_leaves_nothing_to_time(self):
        snap = snapshot()
        snap["chips"][1]["status"] = "played@9"
        with open(self.snap, "w") as fh:
            json.dump(snap, fh)
        self.assertIn("nothing to time", self.said(self.open("Chip timing")))

    def test_the_wildcard_matches_the_command(self):
        at = self.open("Wildcard squad")
        found = WC.search(WC.prepare(self.boot, self.fixtures, self.state()))
        got = {m.label: m.value for m in at.metric}
        self.assertEqual(got["New squad"], f"{found['xi'].score:.2f}")
        self.assertEqual(got["Gain per gameweek"], f"{found['gain']:+.2f}")
        # both squads are scored the same way, without a bench
        fifteen = found["xi"].xi + found["xi"].bench
        self.assertAlmostEqual(found["xi"].score, S.best_xi(fifteen).score)
        self.assertIn(f"**In ({len(found['in'])})**", self.said(at))

    def test_upgrades_match_the_command(self):
        at = self.open("Player upgrades")
        at.selectbox(key="upgrade").select(3).run()
        self.assertFalse(at.exception)
        got = B.scan(self.boot, self.fixtures, self.state(), 3)
        self.assertTrue(got["rows"])
        shown = self.table(at, "Repaid")
        self.assertEqual(shown["Gain"].tolist(), [r[0] for r in got["rows"]])

    def test_an_upgrade_is_paid_for_with_the_selling_price(self):
        snap = snapshot()
        next(p for p in snap["picks"] if p["element"] == 3)["selling_price"] = 45
        snap["transfers"]["bank"] = 5
        with open(self.snap, "w") as fh:
            json.dump(snap, fh)
        got = B.scan(self.boot, self.fixtures, self.state(), 3)
        self.assertEqual((got["budget"], got["rows"][0][2]), (50, 5))
        snap["transfers"]["bank"] = 4             # one short of the 5.0m on sale
        with open(self.snap, "w") as fh:
            json.dump(snap, fh)
        self.assertEqual(B.scan(self.boot, self.fixtures, self.state(), 3)["rows"], [])

    def test_a_free_hit_that_buys_your_own_squad_gains_nothing(self):
        case = CC.prepare(self.boot, self.fixtures, self.state(), 11, 11)
        case["proj"][11] = {i: p for i, p in case["proj"][11].items()
                            if i in case["squad"]}
        self.assertAlmostEqual(CC.calendar(case)["rows"][0]["fh"], 0.0)

    def test_a_slow_search_does_not_hold_up_the_verdict(self):
        """The search may only finish once the plan has been drawn."""
        drawn, waited, show, search = threading.Event(), [], charts.show, T.search

        def slow(case):
            waited.append(drawn.wait(10))
            return search(case)

        def showing(fig, key=None, **kw):
            show(fig, key=key, **kw)
            if key == "plan-weeks":
                drawn.set()
        with mock.patch.object(T, "search", slow), mock.patch.object(charts, "show", showing):
            self.open()
        self.assertEqual(waited, [True])

    def test_searches_are_cached_and_closed_tabs_do_nothing(self):
        with mock.patch.object(T, "search", wraps=T.search) as search, \
                mock.patch.object(WC, "search", wraps=WC.search) as wildcard:
            self.open()
            self.open()
        self.assertEqual((search.call_count, wildcard.call_count), (1, 0))

    def test_a_search_leaves_the_model_settings_alone(self):
        """Another page may be projecting at the same moment."""
        seen, real = [], P.project

        def watch(*args, **kw):
            seen.append(P.FORM_BLEND)
            return real(*args, **kw)
        with mock.patch.object(P, "project", watch):
            case = T.prepare(self.boot, self.fixtures, self.state())
        self.assertEqual(set(seen), {P.FORM_BLEND})
        self.assertNotEqual(case["proj"], case["proj0"])

    def test_missing_data_is_a_message(self):
        os.remove(self.snap)
        for section in (None, "Chip timing", "Wildcard squad", "Player upgrades"):
            at = self.open(section)
            self.assertEqual(sum("no snapshot" in w.value for w in at.warning), 2, section)
        for e in self.boot["events"]:
            e["is_next"] = False
        data.refresh()
        self.assertIn("season is over", self.said(self.open()))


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
