"""The Model lab page, on temporary data: no network and no real databases."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_ui as U  # noqa: E402

import backtest as BT  # noqa: E402
import decision_replay as D  # noqa: E402
import ds_model as DS  # noqa: E402
import hybrid as HY  # noqa: E402
from ui import charts, data, jobs  # noqa: E402

REPLAYS, SECOND = "Decision replays", "Second model (not the verdict)"
HYBRID = "Hybrid model (on trial)"
TREES = "Boosted trees (on trial)"


def week(gw, shift=0.0):
    """Sixty players: projections from 0 to 5, and results that follow them loosely."""
    return [{"id": i, "pos": i % 4 + 1, "proj": i / 12 + shift, "last3": (i * 7 % 60) / 12,
             "ppg": i % 3, "actual": (i // 12 + i * gw) % 7, "played": i % 5 > 0}
            for i in range(60)]


def model_replay():
    def rows(step):
        return [{"season": s, "gw": g, "pts": 50.0 + step * g, "subs": 1, "moves": 1,
                 "cap_pts": 6.0} for s in ("2024-25", "2025-26") for g in (4, 5, 6)]
    oracle = [{**r, "oracle": 150.0, "field": 30.0} for r in rows(0)]
    return {"kind": "model", "settings": {},
            **D.summarise(["2024-25", "2025-26"], rows(2), rows(1), oracle, "2025-26")}


def policy_replay():
    def rule(extra):
        return {(s, g): [50.0 + extra * g, 1, 0]
                for s in ("2024-25", "2025-26") for g in (4, 5)}
    return {"kind": "policies", "settings": {"policy": ["one-week", "planner"]},
            "base": "one-week", "holdout": "2025-26", "seasons": ["2024-25", "2025-26"],
            "squads": 5, "gameweeks": 4, "policies": D.summarise_policies(
                {"one-week": rule(0), "planner": rule(1)}, "one-week", "2025-26")}


class TestMetrics(unittest.TestCase):
    def test_the_numbers_add_up(self):
        rows = {g: week(g) for g in (4, 5)}
        got = BT.metrics(rows)
        self.assertEqual((got["n"], [w["gw"] for w in got["weeks"]]), (120, [4, 5]))
        for b in got["calibration"]:
            self.assertEqual(sum(b["spread"]), b["n"])
        self.assertEqual(sum(p["n"] for p in got["positions"]), 120)
        self.assertEqual({w["captain"] for w in got["weeks"]}, {59})
        same = BT.compare(rows, rows)
        self.assertEqual((same["n"], same["diff"]), (120, 0.0))
        self.assertEqual(BT.compare(rows, {4: rows[4][:40]})["n"], 40, "shared rows only")

    def test_the_printed_report_shows_the_same_metrics(self):
        rows, out = {g: week(g) for g in (4, 5)}, io.StringIO()
        with contextlib.redirect_stdout(out):
            BT.evaluate(rows)
        got = BT.metrics(rows)
        m = got["models"]["projection"]
        self.assertIn(f"projection{m['rmse']:>7.2f}{m['mae']:>7.2f}{m['rho']:>7.3f}",
                      out.getvalue())
        self.assertIn(f"captain uplift           {got['captaincy']['uplift']:+.2f}",
                      out.getvalue())

    def test_an_empty_season_has_no_gameweeks(self):
        con = sqlite3.connect(":memory:")
        con.executescript("""
            CREATE TABLE player_gw (gw);
            CREATE TABLE teams (id, short_name);
            CREATE TABLE fixtures (id, event, team_h, team_a, team_h_score, team_a_score,
                                   finished);""")
        with mock.patch.object(BT.F, "team_xg_by_fixture", lambda con=None: {}):
            self.assertEqual(BT.walk_forward(con)["rows"], {})


class TestModelLab(U.World):
    def setUp(self):
        super().setUp()
        self.saved = self.path("replays")
        con = sqlite3.connect(self.path("fpl.db"))
        con.executescript("INSERT INTO teams VALUES (1);"
                          "CREATE TABLE elements (id INTEGER, web_name TEXT);"
                          "INSERT INTO elements VALUES (59, 'Best Projection');")
        con.close()
        self.rows = {g: week(g) for g in (4, 5)}
        self.other = {g: week(g, 1.0) for g in (4, 5)}
        for target, name, value in (
                (D, "SAVED", self.saved),
                (BT, "walk_forward", lambda con: {"rows": self.rows, "skipped": [], "xg": 0}),
                (DS, "walk_forward", lambda con: {"rows": self.other, "skipped": {}}),
                (HY, "walk_forward", lambda con: {"rows": self.other, "skipped": []})):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def save(self, result, name):
        return D.save(result, os.path.join(self.saved, name))

    def open(self, section=None):
        at = self.run_app().switch_page("views/lab.py")
        if section:
            at.session_state["section"] = section
        at.run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at

    def charts(self, at):
        return [json.loads(c.proto.spec) for c in at.get("plotly_chart")]

    def said(self, at):
        return " ".join(e.value for kind in (at.markdown, at.caption, at.info, at.warning,
                                             at.error) for e in kind)

    def test_the_forecasts_match_the_command(self):
        at, got = self.open(), BT.metrics(self.rows)
        tiles = {m.label: m.value for m in at.metric}
        m = got["models"]["projection"]
        self.assertEqual(tiles["Average error"], f"{m['mae']:.2f}")
        self.assertEqual(tiles["Rank correlation"], f"{m['rho']:.3f}")
        self.assertEqual(tiles["Captain points"], f"{got['captaincy']['points']:.2f}")
        table = at.dataframe[0].value.set_index("Model")
        for label, key in (("Projection", "projection"), ("Last-3 average", "last-3 avg"),
                           ("Points per game", "pts/game")):
            for k in ("rmse", "mae", "rho", "rho_played"):
                self.assertAlmostEqual(table.loc[label, k], got["models"][key][k])
        drawn = self.charts(at)[0]["data"][0]
        self.assertEqual(drawn["x"], [v["diff"] for v in got["versus"].values()])
        self.assertIn("Best Projection", at.dataframe[1].value["Captain"].tolist())
        said = self.said(at)
        self.assertIn("all players were fit", said)
        self.assertIn("One season is also noisy", said)

    def test_the_second_model_is_only_here_and_marked(self):
        with mock.patch.object(DS, "walk_forward", side_effect=AssertionError("ran")):
            self.assertNotIn("ds model", self.said(self.open()))
        at = self.open(SECOND)
        said = self.said(at)
        self.assertIn("Not the verdict", said)
        gap = BT.compare(self.other, self.rows)["diff"]
        self.assertIn(f"{abs(gap):.2f} points {'smaller' if gap < 0 else 'larger'}", said)

    def test_the_second_model_without_history_is_a_message(self):
        with mock.patch.object(DS, "walk_forward", side_effect=RuntimeError("no history")):
            self.assertIn("no history", self.said(self.open(SECOND)))

    def test_the_hybrid_is_marked_and_shows_its_record(self):
        at = self.open(HYBRID)
        said = self.said(at)
        self.assertIn("On trial, not the verdict", said)
        self.assertIn("Nothing to compare yet", said)
        side = {"rmse": 2.0, "top10": 4.0, "best": 6}
        with mock.patch.object(data, "trial_record", return_value=[
                {"gw": 17, "n": 300, "shipped": side, "trial": {**side, "top10": 5.5}}]):
            at = self.open(HYBRID)
        self.assertIn("+1.50 points a player", self.said(at))
        self.assertEqual(at.dataframe[0].value["Top 10, hybrid"].tolist(), [5.5])

    def test_the_trees_are_marked_and_show_their_own_record(self):
        side = {"rmse": 2.0, "top10": 4.0, "best": 6}
        with mock.patch.object(data, "trial_record", return_value=[
                {"gw": 17, "n": 300, "shipped": side,
                 "trial": {**side, "top10": 5.5}}]) as record:
            at = self.open(TREES)
        record.assert_called_once_with("trees")
        self.assertIn("On trial, not the verdict", self.said(at))
        self.assertEqual(at.dataframe[0].value["Top 10, trees"].tolist(), [5.5])

    def test_a_saved_replay_opens_without_running_one(self):
        self.save(policy_replay(), "20261222.json")
        self.save(model_replay(), "20261223.json")
        with open(os.path.join(self.saved, "20261224.json"), "w") as fh:
            fh.write("{ cut sho")
        with mock.patch.object(jobs, "start") as start:
            at = self.open(REPLAYS)
            tiles = {m.label: m.value for m in at.metric}
            self.assertEqual((tiles["Model"], tiles["Difference"]), ("60.00", "+5.00"))
            bars = self.charts(at)[0]["data"][0]
            self.assertEqual(bars["y"], ["2024-25", "2025-26 (held out)", "All seasons"])
            self.assertEqual(bars["x"], [5.0, 5.0, 5.0])
            self.assertEqual(self.charts(at)[1]["data"][0]["y"], [4.0, 9.0, 15.0])

            at.selectbox(key="saved-replay").set_value("20261222.json").run()
            self.assertFalse(at.exception, [e.value for e in at.exception])
            self.assertEqual(self.charts(at)[0]["data"][0]["y"], ["Planner (the verdict)"])
            self.assertEqual(self.charts(at)[0]["data"][0]["x"], [4.5])
        start.assert_not_called()

    def test_run_starts_a_job_and_a_busy_runner_is_reported(self):
        at = self.open(REPLAYS)
        self.assertIn("No replay has been saved", self.said(at))
        at.selectbox(key="replay-mode").set_value("Hold the first squad")
        with mock.patch.object(jobs, "start", side_effect=jobs.Busy("Busy now.")) as start:
            at.button(key="run-replay").click().run()
        start.assert_called_once_with("replay", {"mode": "Hold the first squad"})
        self.assertIn("Busy now.", self.said(at))

    def test_a_new_replay_is_shown_when_it_arrives(self):
        self.save(policy_replay(), "20261222.json")
        at = self.open(REPLAYS)
        self.save(model_replay(), "20261223.json")
        at.run()
        self.assertEqual(at.selectbox(key="saved-replay").value, "20261223.json")

    def test_missing_data_is_a_message(self):
        self.rows.clear()
        self.assertIn("not enough finished gameweeks", self.said(self.open()))
        os.remove(self.path("fpl.db"))
        data.refresh()
        self.assertIn("does not exist", self.said(self.open()))


class TestLabCharts(unittest.TestCase):
    def test_intervals_and_calibration_in_both_modes(self):
        for name in charts.THEMES:
            fig = charts.intervals([("a", 1.0, -0.5, 2.0)], "Points", name=name)
            bar = fig.data[0].error_x
            self.assertEqual((bar.array[0], bar.arrayminus[0]), (1.0, 1.5))
            fig = charts.calibration({"m": [{"x": 1, "y": 2, "hover": ""}]}, "x", "y",
                                     name=name)
            self.assertEqual(list(fig.data[0].x), [0, 2])


if __name__ == "__main__":
    unittest.main()
