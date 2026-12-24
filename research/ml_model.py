#!/usr/bin/env python3
"""Learned projections: ridge regression, boosted trees and a small neural network.

The other models are formulas with a few tuned constants. These get a table, one
row per player and match, and find the formula themselves. `ml_hist.py` grades them.
No advice uses them. The trees are on trial: `./weekly data` records their live
projections (`project`) in `journal.db`, and the Model lab scores them.

    row      a player's record before the deadline, plus the fixture he faces
    target   the points he scored in that match, 0 if he did not play

Three inputs: "stats" is his record and the fixture; "stacked" adds the shipped and
hybrid projections, so the model only has to learn what they get wrong; "ahead" is
stats plus how many weeks away the match is, trained on matches up to five weeks
away. The other two only ever train on the next gameweek.

Defensive contributions (DC) only score from 2025-26, so older seasons cannot teach
them. The models learn points without DC, and `Season.dc_points` adds them back.

Needs scikit-learn, which only the experiments use.
"""
from __future__ import annotations

import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import backtest_hist as BH  # noqa: E402
import projection as F  # noqa: E402
from ds_model import DC_FROM, DC_THRESHOLD  # noqa: E402

MODELS = ("ridge", "trees", "net")
SHRINK = 5.0             # pseudo-90s pulling a player's rates to his position's mean

STATS = ("minutes", "points", "goals_scored", "assists", "expected_goals",
         "expected_assists", "bonus", "bps", "saves", "threat", "creativity",
         "goals_conceded", "clean_sheets", "yellow_cards")
RATES = STATS[1:]
NEEDS_XG = ("expected_goals", "expected_assists")

PLAYER = (["gkp", "def", "mid", "fwd", "price", "owned", "n90", "min_per_match",
           "min_last", "min_last3", "min_last5", "full_last5", "played_share",
           "weeks_since_played", "form5", "form3"]
          + [f"{s}_90" for s in RATES] + ["xgi_last5", "prev_points_90", "prev_minutes"])
FIXTURE = ["gw", "home", "goals_for", "goals_against", "clean_sheet", "matches"]
EXTRA = {"stats": [], "stacked": ["shipped", "hybrid"], "ahead": ["weeks_ahead"]}
ALL = PLAYER + FIXTURE + ["shipped", "hybrid", "weeks_ahead"]


def columns(inputs):
    return PLAYER + FIXTURE + EXTRA[inputs]


def last_season(con, season):
    """{element code: (points per 90, minutes)} in the season before ``season``."""
    return {code: (90.0 * p / m, m) for code, p, m in con.execute(
        "SELECT element_code, SUM(total_points), SUM(minutes) FROM player_gw_hist "
        "WHERE season = (SELECT MAX(season) FROM player_gw_hist WHERE season < ?) "
        "GROUP BY element_code HAVING SUM(minutes) > 0", (season,))}


class Season:
    """One season's match rows, and what was known before each deadline."""

    def __init__(self, con, season):
        self.season = season
        self.has_xg = season in BH.XG_SEASONS
        self.pays_dc = season >= DC_FROM
        cols = ["COALESCE(total_points, 0)" if c == "points" else f"COALESCE({c}, 0)"
                for c in STATS]
        self.rows, self.points = {}, {}
        got = con.execute(
            f"SELECT element_code, gw, fixture_id, pos, value, COALESCE(selected, 0), "
            f"COALESCE(defensive_contribution, 0), {', '.join(cols)} "
            "FROM player_gw_hist WHERE season = ? ORDER BY element_code, gw, fixture_id",
            (season,)).fetchall()
        owned = {}
        for code, gw, fid, pos, value, selected, dc, *stats in got:
            owned[gw, code] = selected
        # every manager owns 15, so this is the share of managers who own him
        managers = {}
        for (gw, _code), n in owned.items():
            managers[gw] = managers.get(gw, 0) + n / 15.0
        for code, gw, fid, pos, value, selected, dc, *stats in got:
            self.points[code, fid] = self.add(
                code, gw, BH.pos_int(pos), value or 0,
                selected / max(managers[gw], 1.0), dc, stats)
        self.rows = {c: np.array(r, dtype=float) for c, r in self.rows.items()}
        self.previous = last_season(con, season)

    def add(self, code, gw, pos, price, owned, dc, stats):
        """Store one match. Returns its points without defensive contributions."""
        need = DC_THRESHOLD.get(pos, 0)
        hit = float(self.pays_dc and need > 0 and dc >= need)
        points = stats[1] - 2.0 * hit
        self.rows.setdefault(code, []).append(
            [gw, price, owned, hit, stats[0], points, *stats[2:]])
        return points

    def before(self, code, gw):
        r = self.rows[code]
        return r[r[:, 0] < gw]

    def price(self, code, gw):
        """The price at the deadline, which every manager can see."""
        r = self.rows[code]
        return r[r[:, 0] <= gw][-1, 1]

    def players(self, elements, gw):
        """{element: features} from matches before ``gw``, in ``PLAYER`` order."""
        past = {e["id"]: self.before(e["id"], gw)[:, 4:] for e in elements}
        totals = {i: r.sum(axis=0) for i, r in past.items()}
        mean = {}
        for pos in (1, 2, 3, 4):
            mine = [totals[e["id"]] for e in elements if e["element_type"] == pos]
            t = np.sum(mine, axis=0) if mine else np.ones(len(STATS))
            mean[pos] = 90.0 * t[1:] / max(t[0], 1.0)
        out = {}
        for e in elements:
            i, pos, r, t = e["id"], e["element_type"], past[e["id"]], totals[e["id"]]
            minutes, n90 = r[:, 0], t[0] / 90.0
            rates = (t[1:] + SHRINK * mean[pos]) / (n90 + SHRINK)
            xgi = r[-5:, [STATS.index(s) for s in NEEDS_XG]].sum() / len(r[-5:])
            if not self.has_xg:
                xgi = math.nan
                for s in NEEDS_XG:
                    rates[RATES.index(s)] = math.nan
            prev = self.previous.get(i, (math.nan, 0.0))
            out[i] = [float(pos == p) for p in (1, 2, 3, 4)] + [
                self.price(i, gw), self.before(i, gw)[-1, 2], n90, minutes.mean(),
                minutes[-1], minutes[-3:].mean(), minutes[-5:].mean(),
                (minutes[-5:] >= 60).mean(), (minutes > 0).mean(),
                len(minutes) - 1 - np.flatnonzero(minutes > 0)[-1],
                r[-5:, 1].mean(), r[-3:, 1].mean(), *rates, xgi, *prev]
        return out

    def dc_points(self, elements, gw):
        """{element: DC points expected per match}: how often he has hit the mark,
        shrunk to his position, times his share of the last five matches."""
        if not self.pays_dc:
            return {e["id"]: 0.0 for e in elements}
        seen, by_pos = {}, {}
        for e in elements:
            r = self.before(e["id"], gw)
            played = r[:, 4] > 0
            seen[e["id"]] = (r[played, 3].sum(), played.sum(), played[-5:].mean())
            p = by_pos.setdefault(e["element_type"], [0.0, 0.0])
            p[0] += seen[e["id"]][0]
            p[1] += seen[e["id"]][1]
        out = {}
        for e in elements:
            hits, games, playing = seen[e["id"]]
            h, g = by_pos[e["element_type"]]
            out[e["id"]] = 2.0 * playing * (hits + 4.0 * h / max(g, 1)) / (games + 4.0)
        return out


class LiveSeason(Season):
    """The season in progress, from ``player_gw`` and the API, by element id.

    The archive runs weeks behind, and recent minutes are what these models live on.
    Price and ownership are today's: no history of them is needed. ``player_gw`` adds
    up a double gameweek and lists players whose club did not play, so doubles are
    split evenly into matches and blanks are left out."""

    def __init__(self, con, boot, fixtures, season):
        self.season, self.has_xg, self.pays_dc = season, True, season >= DC_FROM
        self.rows, self.points = {}, {}
        games = {}
        for f in fixtures:
            for t in (f["team_h"], f["team_a"]):
                games[f["event"], t] = games.get((f["event"], t), 0) + 1
        today = {e["id"]: e for e in boot["elements"]}
        cols = ["total_points" if c == "points" else c for c in STATS]
        for i, gw, club, dc, *stats in con.execute(
                f"SELECT p.element_id, p.gw, {F.gw_club(con)}, "
                f"COALESCE(p.defensive_contribution, 0), "
                f"{', '.join(f'COALESCE(p.{c}, 0)' for c in cols)} "
                "FROM player_gw p JOIN elements e ON e.id = p.element_id "
                "ORDER BY p.element_id, p.gw"):
            n = games.get((gw, club), 0)
            for _ in range(n if i in today else 0):
                self.add(i, gw, today[i]["element_type"], today[i]["now_cost"],
                         float(today[i].get("selected_by_percent") or 0.0) / 100.0,
                         dc / n, [s / n for s in stats])
        self.rows = {i: np.array(r, dtype=float) for i, r in self.rows.items()}
        past = last_season(con, season)
        self.previous = {i: past[e["code"]] for i, e in today.items() if e["code"] in past}


def match_rows(season, case, stack=None, weeks=1):
    """Every player's matches in the next ``weeks`` gameweeks, from what was known at
    the case's deadline: (X, y, [(element, gameweek)], DC points per row).

    X has the columns in ``ALL``. ``stack`` is {gameweek: {element: hybrid
    projection}}, or None before the xG seasons."""
    gw0 = case["gw"]
    players = season.players(case["elements"], gw0)
    dc = season.dc_points(case["elements"], gw0)
    X, y, who, extra = [], [], [], []
    for gw in range(gw0, min(gw0 + weeks, 39)):
        shipped = BH.project(case, gw=gw)
        games = {}
        for f in case["fixtures"]:
            if f["event"] != gw:
                continue
            h, a = case["short"].get(f["team_h"]), case["short"].get(f["team_a"])
            if h is None or a is None:
                continue
            lh, la = case["rat"].predict(h, a)
            games.setdefault(f["team_h"], []).append((f["fixture_id"], 1.0, lh, la))
            games.setdefault(f["team_a"], []).append((f["fixture_id"], 0.0, la, lh))
        for e in case["elements"]:
            i, mine = e["id"], games.get(e["team"], [])
            for fid, home, scored, conceded in mine:
                n = len(mine)
                net = [shipped.get(i, 0.0) / n - dc[i],
                       stack[gw].get(i, 0.0) / n - dc[i] if stack else math.nan]
                X.append(players[i] + [gw, home, scored, conceded,
                                       math.exp(-conceded), n] + net + [gw - gw0])
                y.append(season.points.get((i, fid), 0.0))
                who.append((i, gw))
                extra.append(dc[i])
    return np.array(X, dtype=float), np.array(y), who, np.array(extra)


def make(name, seed=0):
    """An unfitted scikit-learn model. Settings are ordinary ones, not tuned."""
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import Ridge
    from sklearn.neural_network import MLPRegressor
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    if name == "trees":
        # small, slow and heavily averaged: points are mostly noise
        return HistGradientBoostingRegressor(
            learning_rate=0.03, max_iter=250, max_leaf_nodes=15, min_samples_leaf=200,
            l2_regularization=10.0, early_stopping=False, random_state=seed)
    # these two need every column filled in and on the same scale
    last = Ridge(alpha=100.0) if name == "ridge" else MLPRegressor(
        hidden_layer_sizes=(32, 16), alpha=1.0, learning_rate_init=0.001,
        batch_size=512, early_stopping=True, n_iter_no_change=5, max_iter=60,
        random_state=seed)
    return make_pipeline(SimpleImputer(add_indicator=True, keep_empty_features=True),
                         StandardScaler(), last)


class Fitted:
    """One kind of model on one set of inputs. The network is the mean of three,
    because each one depends on its random starting weights."""

    def __init__(self, name, inputs, X, y):
        self.use = [ALL.index(c) for c in columns(inputs)]
        self.parts = [make(name, seed).fit(X[:, self.use], y)
                      for seed in range(3 if name == "net" else 1)]

    def predict(self, X):
        return np.mean([m.predict(X[:, self.use]) for m in self.parts], axis=0)


def gather(who, points):
    """{gameweek: {element: points}}, adding up a double gameweek."""
    out = {}
    for (i, gw), p in zip(who, points):
        week = out.setdefault(gw, {})
        week[i] = week.get(i, 0.0) + float(p)
    return {gw: {i: max(0.0, p) for i, p in week.items()} for gw, week in out.items()}


# ------------------------------------------------------------------ on trial, live
def training_rows(con):
    """(X, y) from every match in the archive, this season's included as far as it
    goes. Each row holds only what was known before that match."""
    Xs, ys = [], []
    for (name,) in con.execute(
            "SELECT DISTINCT season FROM player_gw_hist ORDER BY season").fetchall():
        season = Season(con, name)
        cases = BH.build_cases(con, [name], verbose=False,
                               xg_weight=1.0 if season.has_xg else 0.0)
        for case in cases:
            X, y, _who, _dc = match_rows(season, case)
            Xs.append(X)
            ys.append(y)
    if not Xs:
        raise RuntimeError("no past seasons: run python3 research/ingest_history.py")
    return np.vstack(Xs), np.concatenate(ys)


def live_case(season, boot, fixtures, gw, xg=None):
    """Today in the shape `backtest_hist.build_cases` gives, with everyone fit."""
    rat, short = F.build_ratings(boot, fixtures, xg)
    elements = [{**e, "status": "a", "chance_of_playing_next_round": None, "news": "",
                 "form": float(e.get("form") or 0.0)}
                for e in boot["elements"]
                if e["minutes"] > 0 and e["id"] in season.rows
                and season.before(e["id"], gw)[:, 4].sum() > 0]
    games = {}
    for f in fixtures:
        if f["finished"]:
            for t in (f["team_h"], f["team_a"]):
                games[t] = games.get(t, 0) + 1
    return {"key": object(), "season": season.season, "gw": gw, "rat": rat,
            "short": short, "elements": elements, "team_games": games,
            "fixtures": [{**f, "fixture_id": f["id"]} for f in fixtures],
            "form": {e["id"]: e["form"] for e in elements}}


def project(con, boot, fixtures, gws, xg=None, kind="trees"):
    """{gw: {element: points}} for coming gameweeks, as `hybrid.project`.

    Trains on the archive each time, on "stats": the version chosen in FINDINGS.md."""
    year = int(boot["events"][0]["deadline_time"][:4])
    season = LiveSeason(con, boot, fixtures, f"{year}-{(year + 1) % 100:02d}")
    case = live_case(season, boot, fixtures, min(gws), xg)
    X, _y, who, dc = match_rows(season, case, weeks=max(gws) - min(gws) + 1)
    model = Fitted(kind, "stats", *training_rows(con))
    points = gather(who, model.predict(X) + dc)
    return {gw: {e["id"]: points.get(gw, {}).get(e["id"], 0.0)
                 * F.availability(e, F.gameweek_clock(boot["events"], gw))
                 for e in boot["elements"]} for gw in gws}
