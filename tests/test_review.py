"""The Review page, on temporary data: no network and no real databases."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "research"), os.path.join(ROOT, "tests")]

import journal as J  # noqa: E402
import projection as P  # noqa: E402
import refresh_state as RS  # noqa: E402
import test_ui as U  # noqa: E402
from ui import charts, data, jobs  # noqa: E402

XI, BENCH = [1, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14], [2, 7, 12, 15]
LABELS = {"xi": "Starting XI", "captain": "Captain", "moves": "Transfers"}


def points(element, gw):
    return (element * gw) % 7


def lineup(captain):
    return {"xi": XI, "bench": BENCH, "captain": captain, "vice": 9}


def picks(captain, chip=None):
    return {"active_chip": chip, "entry_history": {"event_transfers_cost": 0},
            "picks": [{"element": i, "multiplier": 2 if i == captain else int(i in XI)}
                      for i in XI + BENCH]}


class TestReviewPage(U.World):
    """Gameweeks 1 to 10 are finished and GW11 is next."""

    def setUp(self):
        super().setUp()
        for name in ("fpl.db", "journal.db"):
            os.remove(self.path(name))
        db = sqlite3.connect(self.path("fpl.db"))
        db.executescript(
            "CREATE TABLE teams (id INTEGER); INSERT INTO teams VALUES (1);"
            "CREATE TABLE events (id INTEGER, deadline_time TEXT, finished INTEGER);"
            "CREATE TABLE elements (id INTEGER, web_name TEXT, element_type INTEGER);"
            "CREATE TABLE player_gw (gw INTEGER, element_id INTEGER, total_points INTEGER,"
            " minutes INTEGER)")
        db.executemany("INSERT INTO events VALUES (?,?,?)", [
            (e["id"], e["deadline_time"], int(e["finished"])) for e in self.boot["events"]])
        db.executemany("INSERT INTO elements VALUES (?,?,?)", [
            (e["id"], e["web_name"], e["element_type"]) for e in self.boot["elements"]])
        db.executemany("INSERT INTO player_gw VALUES (?,?,?,90)", [
            (g, i, points(i, g)) for g in range(1, 11) for i in range(1, 20)])
        db.commit()
        db.close()
        self.journal = J.connect(self.path("journal.db"))
        self.addCleanup(self.journal.close)
        self.moves = [{"event": 9, "element_in": 5, "element_out": 6}]
        known = P.get
        self.asked = []

        def get(path):
            self.asked.append(path)
            return self.moves if path == f"/entry/{RS.ENTRY}/transfers/" else known(path)
        p = mock.patch.object(P, "get", get)
        p.start()
        self.addCleanup(p.stop)

    def advise(self, gw, kind="lineup", body=None):
        J.record_advice(kind, gw, body or lineup(8), con=self.journal,
                        ts=f"2026-12-{gw - 1:02d}T09:00:00.{kind == 'lineup':d}Z")

    def save(self, gw, body):
        with self.journal:
            self.journal.execute("INSERT INTO entry_picks VALUES (?,?)",
                                 (gw, json.dumps(body)))

    def fill(self):
        """GW8 with no lineup advice, GW9 with everything, GW10 on a Free Hit."""
        self.advise(8, "transfers", {"in": [3], "out": [4], "hits": 1})
        self.advise(9)
        self.advise(9, "transfers", {"in": [10], "out": [11], "hits": 0})
        self.advise(10)
        self.advise(10, "transfers", {"in": [], "out": [], "hits": 0})
        for gw, chip in ((8, None), (9, None), (10, "freehit")):
            self.save(gw, picks(10, chip))

    def open(self):
        return self.run_app("review")

    def said(self, at):
        return " ".join(e.value for kind in (at.markdown, at.caption, at.info, at.warning,
                                             at.error) for e in kind)

    def printed(self):
        """`./weekly review --all`, on the same data."""
        out = io.StringIO()
        with mock.patch.object(J, "DB", self.path("fpl.db")), \
                mock.patch.object(J, "JOURNAL", self.path("journal.db")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(J.cmd_review(None, True), 0)
        return out.getvalue()

    def test_the_figures_match_the_command(self):
        self.fill()
        at, text = self.open(), self.printed()
        table = at.dataframe[0].value
        for _, row in table.iterrows():
            cells = next(ln for ln in text.splitlines()
                         if ln.split()[:1] == [str(row["GW"])]).split()[1:7]
            shown = [row[f"{label}, {who}"] for label in LABELS.values()
                     for who in ("advice", "you")]
            self.assertEqual(["-" if v != v else str(int(v)) for v in shown], cells)
        self.assertEqual(table["GW"].tolist(), [8, 9, 10])
        self.assertEqual(table["Chip"].tolist(), ["", "", "Free Hit"])
        self.assertEqual(table["Advised captain"].tolist(),
                         ["None recorded", "Player 8", "Player 8"])

        total = dict(re.findall(r"(xi|captain|moves) ([+-]\d+)", text))
        tiles = {m.label: m.value for m in at.metric}
        self.assertEqual(tiles, {LABELS[k]: v for k, v in total.items()})
        lines = json.loads(at.get("plotly_chart")[0].proto.spec)["data"]
        self.assertEqual({t["name"]: f"{t['y'][-1]:+d}" for t in lines}, tiles)
        self.assertIsNone(lines[0]["y"][0], "GW8 has no lineup advice to compare")

    def test_viewing_writes_nothing_and_fetches_no_picks(self):
        self.fill()
        self.advise(7)                          # finished, but its picks are not saved
        def digest():
            with open(self.path("journal.db"), "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()
        before = digest()
        at = self.open()
        self.assertEqual(digest(), before)
        self.assertFalse([p for p in self.asked if "picks" in p])
        self.assertIn("results of GW7 have not been fetched", self.said(at))
        self.assertEqual(at.dataframe[0].value["GW"].tolist(), [8, 9, 10])

    def test_fetching_runs_the_command_as_a_job(self):
        self.advise(10)
        at = self.open()
        with mock.patch.object(jobs, "start", side_effect=jobs.Busy("Busy now.")) as start:
            at.button(key="fetch").click().run()
        start.assert_called_once_with("review", {"all": True})
        self.assertEqual(jobs.build("review", {"all": True}), ["review", "--all"])
        self.assertIn("Busy now.", self.said(at))

    def test_the_first_weeks_say_what_to_expect(self):
        self.assertIn("before a deadline to record some", self.said(self.open()))
        self.advise(11)
        self.advise(11, "transfers", {"in": [16], "out": [2], "hits": 0})
        at = self.open()
        self.assertIn("GW11 will appear here once played", self.said(at))
        self.assertIn("captain Player 8, sell Player 2 and buy Player 16", self.said(at))
        self.assertTrue(at.button(key="fetch").disabled)
        self.assertFalse(at.metric)

    def test_a_gameweek_fpl_db_has_not_caught_up_with(self):
        self.advise(11)
        self.boot["events"][10]["finished"] = True
        self.assertIn("GW11 has ended, but fpl.db was built before that",
                      self.said(self.open()))

    def test_missing_data_is_a_message(self):
        os.remove(self.path("journal.db"))
        self.assertIn("journal.db does not exist", self.said(self.open()))
        self.assertFalse(os.path.exists(self.path("journal.db")), "reading created it")
        os.remove(self.path("fpl.db"))
        self.assertIn("fpl.db does not exist", self.said(self.open()))


class TestTotals(unittest.TestCase):
    def test_only_gameweeks_with_both_sides_count(self):
        rows = [{"xi": 50, "your_xi": 40, "moves": 3}, {"your_xi": 60, "your_moves": 1},
                {"xi": 0, "your_xi": 5}]
        self.assertEqual(J.totals(rows), {"xi": (50, 45, 2)})


class TestReviewCharts(unittest.TestCase):
    def test_pairs_keep_their_colours_in_both_modes(self):
        for name in charts.THEMES:
            fig = charts.paired(["GW1"], {"Advice": [1], "You": [None]}, "Gameweek",
                                "Points", name=name)
            self.assertEqual([t.marker.color for t in fig.data],
                             charts.theme(name)["series"][:2])
            self.assertEqual(fig.layout.xaxis.title.text, "Gameweek")


if __name__ == "__main__":
    unittest.main()
