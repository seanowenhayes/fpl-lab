#!/usr/bin/env python3
"""A fresh FPL model: regularised xG team ratings, component player projections,
Monte Carlo ceilings, and a constrained squad optimiser.

The point of this file is to answer the decision, not to produce another
forecast table:

    python3 research/ds_model.py                 # current squad, best 0-3 moves
    python3 research/ds_model.py --catch-up      # optimise for ceiling, not mean
    python3 research/ds_model.py --chips         # TC / FH window
    python3 research/ds_model.py --backtest      # leak-free replay of this season

Model
    team goals      weighted log-linear attack/defence ratings fitted on xG,
                    current season plus the previous two seasons, ridge-penalised
    player rates    xG/xA first, actual goals/assists as a finishing prior,
                    shrunk to positional means, blended with last season
    minutes         appearance and 60-minute probabilities, scaled by FPL's
                    chance_of_playing, not a flat injury flag
    points          appearance + goals + assists + clean sheets + saves +
                    goals conceded + bonus + defensive contributions + cards
    ceiling         Monte Carlo per player over the planning horizon
    squad           mixed-integer program: 2/5/5/3, budget, max three per club,
                    legal XI and captain, at most N transfers

It is deliberately separate from `projection.py`: that model is a good
baseline and its five-season backtests are the reason its constants are trusted.
This one exists to test a different specification, not to silently replace it.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import lil_matrix
from scipy.stats import spearmanr

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from projection import gw_club  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
SNAPSHOT = os.path.join(HERE, "cache", "my-team.json")
POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
SHAPE = {1: 2, 2: 5, 3: 5, 4: 3}
GOAL_POINTS = {1: 10, 2: 6, 3: 5, 4: 4}
CS_POINTS = {1: 4, 2: 4, 3: 1, 4: 0}
DC_THRESHOLD = {1: 0, 2: 10, 3: 12, 4: 12}
DC_FROM = "2025-26"      # the first season that pays for defensive contributions
# Penalty points on top of the xG rate. FPL/Opta xG already includes penalty
# xG, so adding a bonus for being on penalties counts them twice; off until a
# backtest shows a non-penalty xG split is worth building.
PEN_BONUS = False


def current_season(con):
    """'2026-27' style name of the season in progress, from the first deadline."""
    try:
        row = con.execute("SELECT MIN(deadline_time) FROM events").fetchone()
    except sqlite3.Error:
        row = None
    if row and row[0]:
        year = int(str(row[0])[:4])
        return f"{year}-{(year + 1) % 100:02d}"
    try:
        row = con.execute("SELECT MAX(season) FROM player_gw_hist").fetchone()
    except sqlite3.Error:
        row = None
    return row[0] if row and row[0] else None


def previous_seasons(con, n=2):
    """The n most recent *completed* seasons in player_gw_hist, newest first."""
    cur = current_season(con)
    try:
        seasons = [r[0] for r in con.execute(
            "SELECT DISTINCT season FROM player_gw_hist ORDER BY season DESC")]
    except sqlite3.Error:
        return []
    return [x for x in seasons if cur is None or x < cur][:n]


def read_sql(con, sql, params=()):
    return pd.read_sql_query(sql, con, params=params)


def availability(element):
    status = element.get("status", "a")
    chance = element.get("chance_of_playing_next_round")
    if status in ("i", "s", "u", "n"):
        return 0.0
    if chance is None or pd.isna(chance):
        return 1.0 if status == "a" else 0.5
    return max(0.0, min(float(chance), 100.0) / 100.0)


def fit_team_ratings(con, before_gw=None, ridge=2.0):
    teams = read_sql(con, "SELECT * FROM teams")
    current = read_sql(
        con,
        """
        SELECT p.element_id, p.gw, p.expected_goals, p.expected_goals_conceded,
               p.minutes, p.goals_scored, p.goals_conceded,
               {club} AS team_id
        FROM player_gw p JOIN elements e ON e.id = p.element_id
        """.format(club=gw_club(con)),
    )
    current = current[current["minutes"] > 0].copy()
    current["xg_conceded"] = (
        90.0 * current["expected_goals_conceded"] / current["minutes"]
    )
    team_gw = (
        current.groupby(["team_id", "gw"], as_index=False)
        .agg(
            xg_for=("expected_goals", "sum"),
            xg_against=("xg_conceded", "sum"),
            goals_for=("goals_scored", "sum"),
            goals_against=("goals_conceded", "max"),
            minutes=("minutes", "sum"),
        )
    )
    team_gw["xg_against"] = 90.0 * team_gw["xg_against"] / team_gw["minutes"]

    fixtures = read_sql(con, "SELECT * FROM fixtures")
    fixtures = fixtures[fixtures["finished"] == 1]
    if before_gw is not None:
        fixtures = fixtures[fixtures["event"] < before_gw]

    rows = []
    for _, f in fixtures.iterrows():
        h = team_gw[(team_gw["team_id"] == f["team_h"]) & (team_gw["gw"] == f["event"])]
        a = team_gw[(team_gw["team_id"] == f["team_a"]) & (team_gw["gw"] == f["event"])]
        if h.empty or a.empty:
            continue
        rows.append(
            {
                "season": "current",
                "h": int(f["team_h"]),
                "a": int(f["team_a"]),
                "hx": float(h.iloc[0]["xg_for"]),
                "ax": float(a.iloc[0]["xg_for"]),
                "hxa": float(h.iloc[0]["xg_against"]),
                "axa": float(a.iloc[0]["xg_against"]),
                "weight": 1.0,
            }
        )

    code_to_id = dict(zip(teams["code"], teams["id"]))
    prev = previous_seasons(con, 2)
    prior = (read_sql(
        con,
        "SELECT * FROM v_team_xg WHERE season IN (%s)" % ",".join("?" * len(prev)),
        tuple(prev),
    ) if prev else pd.DataFrame(columns=["season", "fixture_id"]))
    for (season, fixture_id), g in prior.groupby(["season", "fixture_id"]):
        if len(g) != 2:
            continue
        hrow = g[g["was_home"] == 1]
        arow = g[g["was_home"] == 0]
        if hrow.empty or arow.empty:
            continue
        h = code_to_id.get(int(hrow.iloc[0]["team_code"]))
        a = code_to_id.get(int(arow.iloc[0]["team_code"]))
        if h is None or a is None:
            continue
        rows.append(
            {
                "season": season,
                "h": h,
                "a": a,
                "hx": float(hrow.iloc[0]["xg_for"]),
                "ax": float(arow.iloc[0]["xg_for"]),
                "hxa": float(hrow.iloc[0]["xg_against"]),
                "axa": float(arow.iloc[0]["xg_against"]),
                "weight": 0.45 if prev and season == prev[0] else 0.20,
            }
        )

    if not rows:
        raise RuntimeError("no xG matches available to fit team ratings")

    team_ids = sorted(set(int(x) for x in teams["id"]))
    idx = {t: i for i, t in enumerate(team_ids)}
    n_team = len(team_ids)
    x_rows, y, w = [], [], []
    for r in rows:
        for team, opp, xg, home in (
            (r["h"], r["a"], r["hx"], 1.0),
            (r["a"], r["h"], r["ax"], 0.0),
        ):
            if team not in idx or opp not in idx:
                continue
            row = np.zeros(2 + 2 * n_team)
            row[0] = 1.0
            row[1] = home
            row[2 + idx[team]] = 1.0
            row[2 + n_team + idx[opp]] = -1.0
            x_rows.append(row)
            y.append(math.log(max(xg, 0.05) + 0.2))
            w.append(r["weight"])

    X = np.asarray(x_rows)
    y = np.asarray(y)
    w = np.asarray(w)
    penalty = ridge * np.eye(X.shape[1])
    penalty[0, 0] = 0.01
    penalty[1, 1] = 0.01
    beta = np.linalg.solve(X.T @ (w[:, None] * X) + penalty, X.T @ (w * y))
    mu, home_adv = float(beta[0]), float(beta[1])
    attack = {t: float(beta[2 + idx[t]]) for t in team_ids}
    defence = {t: float(beta[2 + n_team + idx[t]]) for t in team_ids}
    league_avg = float(np.mean([r["hx"] for r in rows if r["season"] == "current"] +
                               [r["ax"] for r in rows if r["season"] == "current"]))

    @dataclass
    class TeamModel:
        mu: float
        home_adv: float
        attack: dict
        defence: dict
        league_avg: float
        rows: int

        def lambdas(self, home, away):
            lh = math.exp(self.mu + self.home_adv + self.attack[home] - self.defence[away]) - 0.2
            la = math.exp(self.mu + self.attack[away] - self.defence[home]) - 0.2
            return max(lh, 0.05), max(la, 0.05)

        def strength(self, team):
            return math.exp(self.attack[team]), math.exp(self.defence[team])

    return TeamModel(mu, home_adv, attack, defence, league_avg, len(rows))


def aggregate_player_stats(con, before_gw=None):
    pg = read_sql(
        con,
        """
        SELECT element_id, gw, minutes, starts, total_points, goals_scored,
               assists, clean_sheets, goals_conceded, saves, bonus, bps,
               expected_goals, expected_assists, defensive_contribution,
               yellow_cards, red_cards, penalties_missed
        FROM player_gw
        """,
    )
    if before_gw is not None:
        pg = pg[pg["gw"] < before_gw]
    for col in ("expected_goals", "expected_assists", "defensive_contribution"):
        pg[col] = pd.to_numeric(pg[col], errors="coerce").fillna(0.0)
    pg["dc10"] = (pg["defensive_contribution"] >= 10).astype(int)
    pg["dc12"] = (pg["defensive_contribution"] >= 12).astype(int)
    pg["p60"] = (pg["minutes"] >= 60).astype(int)
    pg["pany"] = (pg["minutes"] > 0).astype(int)

    g = pg.groupby("element_id", as_index=False).agg(
        games=("gw", "nunique"),
        mins=("minutes", "sum"),
        starts=("starts", "sum"),
        goals=("goals_scored", "sum"),
        assists=("assists", "sum"),
        xg=("expected_goals", "sum"),
        xa=("expected_assists", "sum"),
        bonus=("bonus", "sum"),
        bps=("bps", "sum"),
        saves=("saves", "sum"),
        dc=("defensive_contribution", "sum"),
        gc=("goals_conceded", "sum"),
        cs=("clean_sheets", "sum"),
        yellow=("yellow_cards", "sum"),
        red=("red_cards", "sum"),
        pensmiss=("penalties_missed", "sum"),
        p60=("p60", "sum"),
        pany=("pany", "sum"),
        dc10=("dc10", "sum"),
        dc12=("dc12", "sum"),
    )
    g["n90"] = g["mins"] / 90.0
    for col in ("goals", "assists", "xg", "xa", "bonus", "bps", "saves",
                "dc", "gc", "cs", "yellow", "red", "pensmiss"):
        g[col + "_90"] = g[col] / g["n90"].replace(0, np.nan)
    return g


def prior_player_stats(con):
    prev = previous_seasons(con, 1)
    if not prev:
        return pd.DataFrame(columns=["element_code", "n90"])
    pg = read_sql(
        con,
        """
        SELECT element_code, gw, fixture_id, minutes, starts, total_points,
               goals_scored, assists, clean_sheets, goals_conceded, saves,
               bonus, bps, expected_goals, expected_assists,
               defensive_contribution, yellow_cards, red_cards, penalties_missed
        FROM player_gw_hist WHERE season = ?
        """,
        (prev[0],),
    )
    for col in ("expected_goals", "expected_assists", "defensive_contribution"):
        pg[col] = pd.to_numeric(pg[col], errors="coerce").fillna(0.0)
    pg["dc10"] = (pg["defensive_contribution"] >= 10).astype(int)
    pg["dc12"] = (pg["defensive_contribution"] >= 12).astype(int)
    pg["p60"] = (pg["minutes"] >= 60).astype(int)
    pg["pany"] = (pg["minutes"] > 0).astype(int)
    g = pg.groupby("element_code", as_index=False).agg(
        games=("gw", "nunique"),
        mins=("minutes", "sum"),
        starts=("starts", "sum"),
        goals=("goals_scored", "sum"),
        assists=("assists", "sum"),
        xg=("expected_goals", "sum"),
        xa=("expected_assists", "sum"),
        bonus=("bonus", "sum"),
        bps=("bps", "sum"),
        saves=("saves", "sum"),
        dc=("defensive_contribution", "sum"),
        gc=("goals_conceded", "sum"),
        cs=("clean_sheets", "sum"),
        yellow=("yellow_cards", "sum"),
        red=("red_cards", "sum"),
        pensmiss=("penalties_missed", "sum"),
        p60=("p60", "sum"),
        pany=("pany", "sum"),
        dc10=("dc10", "sum"),
        dc12=("dc12", "sum"),
    )
    g["n90"] = g["mins"] / 90.0
    for col in ("goals", "assists", "xg", "xa", "bonus", "bps", "saves",
                "dc", "gc", "cs", "yellow", "red", "pensmiss"):
        g[col + "_90"] = g[col] / g["n90"].replace(0, np.nan)
    return g


def team_games_played(con, before_gw=None):
    fx = read_sql(con, "SELECT * FROM fixtures WHERE finished = 1")
    if before_gw is not None:
        fx = fx[fx["event"] < before_gw]
    out = {}
    for _, f in fx.iterrows():
        out[int(f["team_h"])] = out.get(int(f["team_h"]), 0) + 1
        out[int(f["team_a"])] = out.get(int(f["team_a"]), 0) + 1
    return out


def position_means(cur, elements):
    el = cur.merge(
        elements[["id", "element_type"]],
        left_on="element_id",
        right_on="id",
        how="left",
    )
    keep = el[el["mins"] >= 180]
    return (
        keep.groupby("element_type")[[
            "goals_90", "xg_90", "assists_90", "xa_90", "bonus_90",
            "bps_90", "saves_90", "dc_90", "gc_90", "yellow_90", "red_90",
            "pensmiss_90",
        ]]
        .mean()
    )


def build_player_table(con, before_gw=None, assume_fit=False):
    elements = read_sql(con, "SELECT * FROM elements")
    if assume_fit:
        elements = elements.copy()
        elements["status"] = "a"
        elements["chance_of_playing_next_round"] = None
    teams = read_sql(con, "SELECT * FROM teams")
    cur = aggregate_player_stats(con, before_gw=before_gw)
    prior = prior_player_stats(con)
    pos_mean = position_means(cur, elements)
    team_games = team_games_played(con, before_gw=before_gw)
    prior_games = 38
    pays_dc = (current_season(con) or DC_FROM) >= DC_FROM

    cur_by_id = cur.set_index("element_id")
    prior_by_code = prior.set_index("element_code")
    rows = []
    for _, e in elements.iterrows():
        pos = int(e["element_type"])
        pm = pos_mean.loc[pos] if pos in pos_mean.index else pos_mean.mean()
        c = cur_by_id.loc[e["id"]] if e["id"] in cur_by_id.index else None
        p = prior_by_code.loc[e["code"]] if e["code"] in prior_by_code.index else None

        def rate(stat, prior_stat=None):
            prior_stat = prior_stat or stat
            c_rate = np.nan
            if c is not None and c["n90"] > 0:
                c_rate = (c[stat] * c["n90"] + 6.0 * pm[prior_stat]) / (c["n90"] + 6.0)
            p_rate = np.nan
            if p is not None and p["n90"] > 0:
                p_rate = (p[prior_stat] * p["n90"] + 6.0 * pm[prior_stat]) / (p["n90"] + 6.0)
            if np.isfinite(c_rate) and np.isfinite(p_rate):
                return 0.80 * c_rate + 0.20 * p_rate
            if np.isfinite(c_rate):
                return c_rate
            if np.isfinite(p_rate):
                return p_rate
            return float(pm[prior_stat])

        xg_rate = rate("xg_90")
        xa_rate = rate("xa_90")
        goals_rate = rate("goals_90")
        assists_rate = rate("assists_90")
        bonus_rate = rate("bonus_90")
        saves_rate = rate("saves_90")
        yellow_rate = rate("yellow_90")
        red_rate = rate("red_90")
        pensmiss_rate = rate("pensmiss_90")

        if c is not None and c["n90"] > 0:
            tg = max(team_games.get(int(e["team_id"]), 1), 1)
            pany = (c["pany"] + 4.0 * 0.65) / (tg + 4.0)
            p60 = (c["p60"] + 4.0 * 0.45) / (tg + 4.0)
        else:
            pany, p60 = 0.0, 0.0
        if p is not None and p["n90"] > 0:
            ppany = (p["pany"] + 4.0 * 0.65) / (prior_games + 4.0)
            pp60 = (p["p60"] + 4.0 * 0.45) / (prior_games + 4.0)
            if c is not None and c["n90"] >= 4.5:
                pany = 0.85 * pany + 0.15 * ppany
                p60 = 0.85 * p60 + 0.15 * pp60
            elif c is None or c["n90"] < 4.5:
                pany = 0.35 * pany + 0.65 * ppany
                p60 = 0.35 * p60 + 0.65 * pp60

        av = availability(e)
        pany = max(0.0, min(1.0, pany * av))
        p60 = max(0.0, min(p60, pany))

        threshold = DC_THRESHOLD.get(pos, 0) if pays_dc else 0
        dc_prob = 0.0
        if threshold:
            if c is not None and c["pany"] > 0:
                # per appearance, so multiplying by pany later is not a
                # second discount for the games he missed
                hits = c["dc10"] if threshold == 10 else c["dc12"]
                dc_prob = (hits + 4.0 * 0.35) / (c["pany"] + 4.0)
            else:
                dc_prob = 0.35

        exp_min = max(0.0, 90.0 * p60 + 25.0 * (pany - p60))
        goal_rate = 0.75 * xg_rate + 0.25 * goals_rate
        assist_rate = 0.75 * xa_rate + 0.25 * assists_rate
        pen_order = e.get("penalties_order")
        pen_pts = 0.0
        if PEN_BONUS and isinstance(pen_order, (int, float)) and not pd.isna(pen_order):
            if int(pen_order) == 1:
                pen_pts = 0.08 * GOAL_POINTS[pos]
            elif int(pen_order) == 2:
                pen_pts = 0.02 * GOAL_POINTS[pos]

        rows.append(
            {
                "id": int(e["id"]),
                "code": int(e["code"]),
                "name": e["web_name"],
                "team_id": int(e["team_id"]),
                "team": teams.loc[teams["id"] == e["team_id"], "short_name"].iloc[0],
                "pos": pos,
                "price": int(e["now_cost"]) / 10.0,
                "now_cost": int(e["now_cost"]),
                "total_points": int(e["total_points"]),
                "form": float(e["form"] or 0.0),
                "ownership": float(e["selected_by_percent"] or 0.0),
                "status": e["status"],
                "news": e["news"] or "",
                "chance": e["chance_of_playing_next_round"],
                "pany": pany,
                "p60": p60,
                "exp_min": exp_min,
                "goal_rate": goal_rate,
                "assist_rate": assist_rate,
                "bonus_rate": bonus_rate,
                "saves_rate": saves_rate,
                "dc_prob": dc_prob,
                "yellow_rate": yellow_rate,
                "red_rate": red_rate,
                "pensmiss_rate": pensmiss_rate,
                "pen_pts": pen_pts,
            }
        )
    return pd.DataFrame(rows)


def fixture_map(fixtures, gws):
    out = {}
    for _, f in fixtures[fixtures["event"].isin(gws)].iterrows():
        gw = int(f["event"])
        out.setdefault(int(f["team_h"]), []).append((gw, int(f["team_a"]), True))
        out.setdefault(int(f["team_a"]), []).append((gw, int(f["team_h"]), False))
    return out


def project_players(players, team_model, fixtures, gws):
    fmap = fixture_map(fixtures, gws)
    proj = {}
    detail = {}
    for _, p in players.iterrows():
        per_gw = {gw: 0.0 for gw in gws}
        comps = {gw: {} for gw in gws}
        for gw, opp, home in fmap.get(int(p["team_id"]), []):
            lh, la = team_model.lambdas(int(p["team_id"]), opp) if home else \
                team_model.lambdas(opp, int(p["team_id"]))
            lf, lc = (lh, la) if home else (la, lh)
            attack_mult = lf / max(team_model.league_avg, 0.5)
            p_cs = math.exp(-lc)
            exp_min = float(p["exp_min"])
            pany = float(p["pany"])
            p60 = float(p["p60"])
            pos = int(p["pos"])
            app = pany + p60
            goals = float(p["goal_rate"]) * exp_min / 90.0 * attack_mult * GOAL_POINTS[pos]
            assists = float(p["assist_rate"]) * exp_min / 90.0 * attack_mult * 3.0
            cs = p_cs * p60 * CS_POINTS[pos]
            conceded = -0.5 * lc * exp_min / 90.0 if pos in (1, 2) else 0.0
            saves = float(p["saves_rate"]) * exp_min / 90.0 / 3.0 if pos == 1 else 0.0
            bonus = float(p["bonus_rate"]) * exp_min / 90.0
            dc = 2.0 * float(p["dc_prob"]) * pany if pos in (2, 3, 4) else 0.0
            cards = -float(p["yellow_rate"]) * exp_min / 90.0 \
                - 3.0 * float(p["red_rate"]) * exp_min / 90.0
            pens = -2.0 * float(p["pensmiss_rate"]) * exp_min / 90.0
            pts = app + goals + assists + cs + conceded + saves + bonus + dc + cards + pens
            pts += pany * float(p["pen_pts"])
            per_gw[gw] += pts
            comps[gw] = {
                "app": app, "goals": goals, "assists": assists, "cs": cs,
                "conceded": conceded, "saves": saves, "bonus": bonus,
                "dc": dc, "cards": cards, "pens": pens,
                "attack_mult": attack_mult, "p_cs": p_cs,
                "lambda_for": lf, "lambda_against": lc,
            }
        proj[int(p["id"])] = per_gw
        detail[int(p["id"])] = comps
    return proj, detail


def simulate_draws(p, team_model, team_fixtures, n, rng):
    """``n`` simulated point totals for one player row over ``team_fixtures``
    ([(gw, opponent_id, was_home), ...]). See :func:`simulate_players`."""
    pany = float(p["pany"])
    if pany <= 0:
        return np.zeros(n)
    p_start_given_play = min(float(p["p60"]) / pany, 1.0)
    pos = int(p["pos"])
    total = np.zeros(n)
    for gw, opp, home in team_fixtures:
        lh, la = team_model.lambdas(int(p["team_id"]), opp) if home else \
            team_model.lambdas(opp, int(p["team_id"]))
        lf, lc = (lh, la) if home else (la, lh)
        attack_mult = lf / max(team_model.league_avg, 0.5)

        played = rng.random(n) < pany
        started = played & (rng.random(n) < p_start_given_play)
        mins = np.where(started, 90.0, np.where(played, 25.0, 0.0))
        share = mins / 90.0

        def pois(rate):
            return rng.poisson(np.maximum(rate * share, 1e-12))

        def bern(rate):
            return rng.random(n) < np.minimum(rate * share, 1.0)

        app = played.astype(float) + started.astype(float)
        goals = pois(float(p["goal_rate"]) * attack_mult)
        assists = pois(float(p["assist_rate"]) * attack_mult)
        conceded = pois(lc)
        cs = (started & (conceded == 0)).astype(float) * CS_POINTS[pos]
        conceded_pts = -np.floor(conceded / 2.0) if pos in (1, 2) else np.zeros(n)
        saves = np.floor(pois(float(p["saves_rate"])) / 3.0) if pos == 1 else np.zeros(n)
        bonus = pois(float(p["bonus_rate"]))
        dc = (played & (rng.random(n) < float(p["dc_prob"]))).astype(float) * 2.0 \
            if pos in (2, 3, 4) else np.zeros(n)
        yellow = bern(float(p["yellow_rate"]))
        red = bern(float(p["red_rate"]))
        pens = bern(float(p["pensmiss_rate"]))
        total += (
            app + goals * GOAL_POINTS[pos] + assists * 3.0 + cs + conceded_pts
            + saves + bonus + dc - yellow.astype(float) - 3.0 * red.astype(float)
            - 2.0 * pens.astype(float)
        )
        total += played * float(p["pen_pts"])
    return total


def simulate_players(players, team_model, fixtures, gws, n=2000, seed=7):
    """Monte Carlo points per player over ``gws``.

    Each draw is one coherent match: the player plays with probability
    ``pany``, starts (60+ minutes) only if he plays, and is on the pitch for 90
    minutes as a starter or 25 as a substitute -- the same split ``exp_min``
    is built from, so the simulated mean tracks :func:`project_players`.
    Goals conceded are drawn once and the clean sheet is derived from them, so
    a defender cannot keep a clean sheet and concede two.

    Players are simulated independently: teammates' returns are not
    correlated, so this is right for one player's ceiling and understates the
    variance of a stacked squad.
    """
    rng = np.random.default_rng(seed)
    fmap = fixture_map(fixtures, gws)
    out = {}
    for _, p in players.iterrows():
        if p["pany"] <= 0:
            out[int(p["id"])] = {
                "mean": 0.0, "sd": 0.0, "p10": 0.0, "p90": 0.0,
                "p_haul": 0.0, "p_big": 0.0,
            }
            continue
        total = simulate_draws(p, team_model, fmap.get(int(p["team_id"]), []), n, rng)
        out[int(p["id"])] = {
            "mean": float(total.mean()),
            "sd": float(total.std()),
            "p10": float(np.percentile(total, 10)),
            "p90": float(np.percentile(total, 90)),
            "p_haul": float((total >= 10).mean()),
            "p_big": float((total >= 15).mean()),
        }
    return out


@dataclass
class State:
    ids: list
    bank: int
    selling: dict
    purchase: dict
    free_transfers: int | None
    chips: dict = field(default_factory=dict)
    source: str = "snapshot"
    updated: str | None = None
    picks: list = field(default_factory=list)


def load_state(con):
    if os.path.exists(SNAPSHOT):
        snap = json.load(open(SNAPSHOT))
        picks = sorted(snap["picks"], key=lambda p: p["position"])
        t = snap["transfers"]
        return State(
            ids=[int(p["element"]) for p in picks],
            bank=int(t["bank"]),
            selling={int(p["element"]): int(p["selling_price"]) for p in picks},
            purchase={int(p["element"]): int(p["purchase_price"]) for p in picks},
            free_transfers=max(int(t.get("limit") or 0) - int(t.get("made") or 0), 0),
            # the set in play, resolved by build_db
            chips=dict(con.execute("SELECT name, status FROM my_chips")),
            updated=snap.get("picks_last_updated"),
            picks=picks,
        )
    boot = read_sql(con, "SELECT * FROM events WHERE is_current = 1")
    gw = int(boot["id"].iloc[0]) if len(boot) else 13
    picks = read_sql(con, f"SELECT * FROM my_squad ORDER BY position")
    if picks.empty:
        raise RuntimeError("no snapshot and no my_squad table")
    return State(
        ids=[int(x) for x in picks["element_id"]],
        bank=int(read_sql(con, "SELECT value FROM my_state WHERE key='bank'")["value"].iloc[0]),
        selling={int(r["element_id"]): int(r["selling_price"]) for _, r in picks.iterrows()},
        purchase={int(r["element_id"]): int(r["purchase_price"]) for _, r in picks.iterrows()},
        free_transfers=3,
        source="my_squad fallback",
        picks=picks.to_dict("records"),
    )


def best_xi(ids, mean, pos_of):
    from squad import best_xi as _best
    squad = [{"id": int(i), "pos": int(pos_of[i]), "proj": float(mean.get(i, 0.0))} for i in ids]
    return _best(squad)


def current_pick_score(state, mean, pos_of):
    if state.picks:
        xi = [int(p["element"]) for p in state.picks if int(p["position"]) <= 11]
        cap = next((int(p["element"]) for p in state.picks if p.get("is_captain")), None)
    else:
        best = best_xi(state.ids, mean, pos_of)
        xi = [p["id"] for p in best.xi]
        cap = best.captain["id"]
    score = sum(mean.get(i, 0.0) for i in xi)
    if cap in xi:
        score += mean.get(cap, 0.0)
    return score, xi, cap


def candidate_pool(players, mean, state, n_per_pos=90, n_value=30):
    keep = set(state.ids)
    out = []
    for pos in (1, 2, 3, 4):
        sub = players[players["pos"] == pos].copy()
        sub["score"] = sub["id"].map(mean).fillna(0.0)
        sub["value"] = sub["score"] / sub["price"].clip(lower=0.4)
        keep.update(sub.nlargest(n_per_pos, "score")["id"].tolist())
        keep.update(sub.nlargest(n_value, "value")["id"].tolist())
    return players[players["id"].isin(keep)].copy()


def optimise_squad(pool, mean, state, max_transfers, budget, objective=None,
                   risk_weight=0.0):
    pool = pool.copy()
    if objective is None:
        pool["obj"] = pool["id"].map(mean).fillna(0.0)
    else:
        pool["obj"] = objective
    n = len(pool)
    ids = pool["id"].astype(int).tolist()
    pos = pool["pos"].astype(int).tolist()
    club = pool["team_id"].astype(int).tolist()
    cur = np.array([1.0 if i in state.ids else 0.0 for i in ids])
    cost = np.array([
        (state.selling.get(i, 0) if i in state.ids else int(round(pool.iloc[k]["price"] * 10)))
        for k, i in enumerate(ids)
    ], dtype=float)
    score = pool["obj"].to_numpy(dtype=float)

    nv = 4 * n
    c = np.zeros(nv)
    c[n:2 * n] = -score
    c[2 * n:3 * n] = -score
    integrality = np.zeros(nv)
    integrality[:3 * n] = 1
    lb = np.zeros(nv)
    ub = np.ones(nv)

    rows = []
    lo = []
    hi = []

    def add(row, low, high):
        rows.append(row)
        lo.append(low)
        hi.append(high)

    r = np.zeros(nv)
    r[:n] = 1
    add(r, 15, 15)
    for p in (1, 2, 3, 4):
        r = np.zeros(nv)
        r[:n] = np.array([1.0 if x == p else 0.0 for x in pos])
        add(r, SHAPE[p], SHAPE[p])
    for club_id in sorted(set(club)):
        r = np.zeros(nv)
        r[:n] = np.array([1.0 if x == club_id else 0.0 for x in club])
        add(r, 0, 3)
    r = np.zeros(nv)
    r[:n] = cost
    add(r, 0, budget)
    r = np.zeros(nv)
    r[n:2 * n] = 1
    add(r, 11, 11)
    for i in range(n):
        r = np.zeros(nv)
        r[n + i] = 1
        r[i] = -1
        add(r, -np.inf, 0)
    for p, low, high in ((1, 1, 1), (2, 3, 5), (3, 3, 5), (4, 1, 3)):
        r = np.zeros(nv)
        r[n:2 * n] = np.array([1.0 if x == p else 0.0 for x in pos])
        add(r, low, high)
    for i in range(n):
        r = np.zeros(nv)
        r[2 * n + i] = 1
        r[n + i] = -1
        add(r, -np.inf, 0)
    r = np.zeros(nv)
    r[2 * n:3 * n] = 1
    add(r, 1, 1)
    from squad import CAPTAIN_GK
    if not CAPTAIN_GK:  # no armband on a keeper; see squad.CAPTAIN_GK
        r = np.zeros(nv)
        r[2 * n:3 * n] = np.array([1.0 if x == 1 else 0.0 for x in pos])
        add(r, 0, 0)

    if max_transfers is not None:
        for i in range(n):
            r = np.zeros(nv)
            r[3 * n + i] = 1
            r[i] = -1
            add(r, -cur[i], np.inf)
            r = np.zeros(nv)
            r[3 * n + i] = 1
            r[i] = 1
            add(r, cur[i], np.inf)
        r = np.zeros(nv)
        r[3 * n:] = 1
        add(r, 0, 2 * max_transfers)

    A = lil_matrix(np.asarray(rows))
    res = milp(
        c=c,
        integrality=integrality,
        bounds=Bounds(lb, ub),
        constraints=LinearConstraint(A.tocsr(), np.asarray(lo), np.asarray(hi)),
        options={"time_limit": 20, "mip_rel_gap": 0.001},
    )
    if not res.success:
        return None
    x = np.round(res.x[:n]).astype(int)
    y = np.round(res.x[n:2 * n]).astype(int)
    cap = np.round(res.x[2 * n:3 * n]).astype(int)
    chosen = [ids[i] for i in range(n) if x[i]]
    xi = [ids[i] for i in range(n) if y[i]]
    captain = next((ids[i] for i in range(n) if cap[i]), None)
    return {
        "ids": chosen,
        "xi": xi,
        "captain": captain,
        "cost": int(sum(cost[i] for i in range(n) if x[i])),
        "score": float(sum(mean.get(i, 0.0) for i in xi) + mean.get(captain, 0.0)),
        "status": res.message,
    }


def squad_legality(ids, players, state):
    p = players.set_index("id")
    clubs = {}
    counts = {}
    for i in ids:
        clubs[p.loc[i, "team_id"]] = clubs.get(p.loc[i, "team_id"], 0) + 1
        counts[p.loc[i, "pos"]] = counts.get(p.loc[i, "pos"], 0) + 1
    return counts == SHAPE and max(clubs.values()) <= 3


def print_squad(ids, mean, players, state, title):
    p = players.set_index("id")
    print(f"\n{title}")
    total = 0.0
    for pos in (1, 2, 3, 4):
        for i in sorted([x for x in ids if p.loc[x, "pos"] == pos],
                        key=lambda x: -mean.get(x, 0.0)):
            row = p.loc[i]
            mark = "*" if i in state.ids else "+"
            print(f"  {POS[pos]:<3} {row['name']:<15} {row['team']:<4} "
                  f"£{row['price']:>4.1f}m  {mean.get(i, 0.0):>5.2f}  {mark}")
            total += mean.get(i, 0.0)
    print(f"  total {total:.2f} (not XI score)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gw", type=int, default=None)
    ap.add_argument("--horizon", type=int, default=4)
    ap.add_argument("--transfers", type=int, default=3)
    ap.add_argument("--catch-up", action="store_true",
                    help="rank on mean + 0.25 * (90th percentile - mean)")
    ap.add_argument("--chips", action="store_true")
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--from", dest="start", type=int, default=None,
                    help="backtest: first gameweek to replay")
    ap.add_argument("--to", dest="end", type=int, default=None,
                    help="backtest: last gameweek to replay")
    ap.add_argument("--min-history", type=int, default=3,
                    help="backtest: skip gameweeks with fewer prior gameweeks")
    ap.add_argument("--sims", type=int, default=1500)
    a = ap.parse_args()

    con = sqlite3.connect(DB)
    if a.backtest:
        try:
            return backtest(con, a.start, a.end, a.min_history)
        finally:
            con.close()

    events = read_sql(con, "SELECT * FROM events")
    if a.gw is None:
        nxt = events[events["is_next"] == 1]
        if nxt.empty:
            nxt = events[events["finished"] == 0]
        gw = int(nxt["id"].min())
    else:
        gw = a.gw
    gws = list(range(gw, gw + a.horizon))


    fixtures = read_sql(con, "SELECT * FROM fixtures")
    team_model = fit_team_ratings(con)
    players = build_player_table(con)
    state = load_state(con)
    proj, detail = project_players(players, team_model, fixtures, gws)
    sims = simulate_players(players, team_model, fixtures, gws, n=a.sims)
    mean = {i: float(sum(proj[i].values())) for i in proj}
    pos_of = dict(zip(players["id"], players["pos"]))
    state.ids = [i for i in state.ids if i in mean]

    print("=" * 78)
    print(f"DS MODEL | GW{gw}-{gw + a.horizon - 1} | state {state.source} "
          f"@ {(state.updated or '?')[:16]}")
    print(f"bank £{state.bank / 10:.1f}m | free transfers {state.free_transfers} | "
          f"chips {[k for k, v in state.chips.items() if 'available' in str(v)]}")
    print(f"team ratings: {team_model.rows} team-fixtures | "
          f"league xG {team_model.league_avg:.2f}")
    print("=" * 78)

    cur_score, cur_xi, cur_cap = current_pick_score(state, mean, pos_of)
    best_cur = best_xi(state.ids, mean, pos_of)
    print(f"current picks: {cur_score:.2f} | best XI from same 15: "
          f"{best_cur.score:.2f} | gap {best_cur.score - cur_score:+.2f}")
    print(f"captain now: {players.set_index('id').loc[cur_cap, 'name'] if cur_cap else '?'} "
          f"({mean.get(cur_cap, 0.0):.2f}) -> model "
          f"{best_cur.captain['id'] and players.set_index('id').loc[best_cur.captain['id'], 'name']} "
          f"({best_cur.captain['proj']:.2f})")

    print("\nTop 20 by xG/role model:")
    table = players.copy()
    table["proj"] = table["id"].map(mean)
    table["ceiling"] = table["id"].map(lambda i: sims[i]["p90"])
    table["p10"] = table["id"].map(lambda i: sims[i]["p10"])
    table["p_haul"] = table["id"].map(lambda i: sims[i]["p_haul"])
    for _, r in table.nlargest(20, "proj").iterrows():
        print(f"  {r['name']:<16}{r['team']:<4}{POS[int(r['pos'])]:<4}"
              f"£{r['price']:>4.1f}  {r['proj']:>5.2f}  "
              f"p10 {r['p10']:>5.2f}  p90 {r['ceiling']:>5.2f}  "
              f"P10+ {r['p_haul']:>4.2f}  own {r['ownership']:>4.1f}%")

    pool = candidate_pool(players, mean, state)
    budget = state.bank + sum(state.selling.get(i, 0) for i in state.ids)
    results = []
    for k in range(0, a.transfers + 1):
        res = optimise_squad(pool, mean, state, k, budget)
        if res is not None:
            results.append((k, res))
    if not results:
        print("no feasible squad")
        return

    print("\nBest legal squad by transfer count:")
    for k, res in results:
        outs = [i for i in state.ids if i not in res["ids"]]
        ins = [i for i in res["ids"] if i not in state.ids]
        gain = res["score"] - best_cur.score
        print(f"  {k} transfer(s): XI+cap {res['score']:.2f}  "
              f"vs current best {best_cur.score:.2f}  gain {gain:+.2f}  "
              f"bank after £{(budget - res['cost']) / 10:.1f}m")
        if outs or ins:
            p = players.set_index("id")
            out_s = ", ".join(f"{p.loc[i, 'name']} ({mean.get(i, 0):.2f})" for i in outs)
            in_s = ", ".join(f"{p.loc[i, 'name']} ({mean.get(i, 0):.2f})" for i in ins)
            print(f"      OUT {out_s}")
            print(f"      IN  {in_s}")

    best_k, best_res = max(results, key=lambda kv: kv[1]["score"])
    if a.catch_up:
        obj = {i: mean[i] + 0.25 * (sims[i]["p90"] - mean[i]) for i in mean}
        res_c = optimise_squad(pool, mean, state, a.transfers, budget, objective=
                               pool["id"].map(obj).fillna(0.0))
        if res_c is not None:
            best_k, best_res = a.transfers, res_c
            print(f"\nCatch-up objective (mean + 0.25 * (p90 - mean)): "
                  f"XI+cap {res_c['score']:.2f}")

    p = players.set_index("id")
    print(f"\nRecommended: {best_k} transfer(s), projected XI+cap "
          f"{best_res['score']:.2f}, captain "
          f"{p.loc[best_res['captain'], 'name']} ({mean.get(best_res['captain'], 0.0):.2f})")
    print(f"XI: " + ", ".join(p.loc[i, "name"] for i in best_res["xi"]))
    print("bench: " + ", ".join(p.loc[i, "name"] for i in best_res["ids"]
                                if i not in best_res["xi"]))

    if a.chips:
        chip_window(con, players, team_model, fixtures, state, gws, mean, pos_of)

    con.close()


def chip_window(con, players, team_model, fixtures, state, gws, mean, pos_of):
    print("\nChip window")
    p = players.set_index("id")
    best = None
    for gw in gws:
        proj, _ = project_players(players, team_model, fixtures, [gw])
        m = {i: float(sum(proj[i].values())) for i in proj}
        best_squad = best_xi(state.ids, m, pos_of)
        tc = max((m.get(i, 0.0), i) for i in state.ids)
        if best is None or tc[0] > best[1]:
            best = (gw, tc[0], tc[1])
    print(f"  Triple Captain: GW{best[0]} on {p.loc[best[2], 'name']} "
          f"(+{best[1]:.2f} extra)")
    print("  Free Hit: run with a fresh budget and compare before playing")


def replay_gw(con, gw):
    """Leak-free projection rows for one finished gameweek.

    Everything that feeds the projection is cut at ``gw``: player rates from
    ``player_gw`` rows before the deadline, team ratings from finished fixtures
    before it, and the target fixtures from the schedule. Current availability
    and prices are not used -- the archive cannot reconstruct either, so this
    assumes everyone is fit, exactly as ``research/backtest.py`` does.
    """
    import backtest as B

    fixtures = read_sql(con, "SELECT * FROM fixtures")
    team_model = fit_team_ratings(con, before_gw=gw)
    players = build_player_table(con, before_gw=gw, assume_fit=True)

    snap = {e["id"]: e for e in B.snapshot_before(con, gw)}
    keep = [int(i) for i in players["id"]
            if snap.get(int(i), {}).get("minutes", 0) > 0]
    players = players[players["id"].isin(keep)].reset_index(drop=True)
    if len(players) < 50:
        return None

    proj, _ = project_players(players, team_model, fixtures, [gw])
    actual = B.actuals(con, gw)
    if len(actual) < 50:
        return None
    last3 = B.last3_before(con, gw)
    games = team_games_played(con, before_gw=gw)

    by_pos = {}
    for _, p in players.iterrows():
        eid = int(p["id"])
        if eid in last3:
            by_pos.setdefault(int(p["pos"]), []).append(last3[eid])
    pos_last3 = {pos: B.mean(vals) for pos, vals in by_pos.items()}

    rows = []
    for _, p in players.iterrows():
        eid = int(p["id"])
        s = snap[eid]
        act_pts, act_min = actual.get(eid, (0, 0))
        rows.append({
            "id": eid,
            "pos": int(p["pos"]),
            "proj": float(proj[eid][gw]),
            "last3": float(last3.get(eid, pos_last3.get(int(p["pos"]), 0.0))),
            "ppg": s["total_points"] / max(games.get(int(p["team_id"]), 1), 1),
            "actual": act_pts,
            "played": act_min > 0,
        })
    return rows


def walk_forward(con, start=None, end=None, min_history=3):
    """`replay_gw` for every target gameweek, refitted from scratch each time.

    Returns ``rows`` ({gameweek: rows}) and ``skipped`` ({gameweek: why}).
    Raises RuntimeError when there is nothing to replay.
    """
    have = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name IN ('player_gw_hist', 'fixtures_hist', 'teams_hist')")}
    if len(have) < 3:
        raise RuntimeError("history tables missing -- run:\n"
                           "  python3 research/ingest_history.py")
    gws = sorted({g for (g,) in con.execute(
        "SELECT DISTINCT gw FROM player_gw ORDER BY gw")})
    if not gws:
        raise RuntimeError("no finished gameweeks -- run ./weekly data")
    n_prior = {gw: sum(1 for g in gws if g < gw) for gw in gws}
    start = gws[0] + min_history if start is None else start
    end = gws[-1] if end is None else end
    targets = [g for g in gws
               if start <= g <= end and n_prior[g] >= min_history]
    if not targets:
        raise RuntimeError("nothing to replay: no target gameweek has enough history")

    out = {"rows": {}, "skipped": {}}
    for gw in targets:
        try:
            rows = replay_gw(con, gw)
        except RuntimeError as exc:
            out["skipped"][gw] = str(exc)
            continue
        if rows is None:
            out["skipped"][gw] = "not enough history, skipped"
        else:
            out["rows"][gw] = rows
    return out


def backtest(con, start=None, end=None, min_history=3):
    """Score the model the same way the shipped projection is scored.

    ``research/backtest_hist.py`` is the five-season grade; this is the
    season-in-progress walk-forward. For each finished target gameweek the
    model is refitted from scratch using only earlier data, then scored on
    pooled/played error, rank correlation, top-10 precision and captaincy.
    """
    import backtest as B

    try:
        got = walk_forward(con, start, end, min_history)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    for gw, why in got["skipped"].items():
        print(f"  GW{gw}: {why}", file=sys.stderr)
    per_gw = got["rows"]
    if not per_gw:
        print("nothing to replay -- run ./weekly data first", file=sys.stderr)
        return 1

    print(f"replaying GW{min(per_gw)}-{max(per_gw)}: DS model projections built "
          f"only from data before each deadline")
    B.evaluate(per_gw)
    print("\nCaveat: availability (injury/news) and prices cannot be "
          "reconstructed from the\narchive, so this replay assumes everyone is "
          "fit. Ranking skill is the meaningful\ncomparison, not the absolute "
          "level.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
