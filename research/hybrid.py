#!/usr/bin/env python3
"""The hybrid model: the shipped projection and ds_model, averaged. On trial.

    python3 research/hybrid.py               # its top players beside the shipped model's
    python3 research/hybrid.py --backtest    # leak-free replay of this season
    python3 research/hybrid_hist.py          # past seasons, against the shipped model

The shipped model reacts quickly but trusts hot streaks too much. ds_model is
steadier but slow to see a player win or lose his place. For one gameweek:

    ds'   = ds_model x (0.5 + 0.5 x recent minutes / the minutes it expects)
    base  = the mean of ds' and the shipped projection without its form term
    pts   = 0.8 x base + 0.2 x form, then FPL's availability

No advice uses it. `./weekly data` records its projections in `journal.db` next to
the shipped ones, and the Model lab compares the two. See research/FINDINGS.md.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import backtest as B  # noqa: E402
import ds_model as D  # noqa: E402
import projection as F  # noqa: E402

# Picked on 2023-24 and 2024-25 from about a dozen variants, then checked once on
# 2025-26. That season is spent: it is no longer a fair test of new settings.
FORM_BLEND = 0.2         # the shipped model uses 0.3
RECENT_WEEKS = 5         # gameweeks of minutes that count as recent
RECENT_WEIGHT = 0.5      # how far recent minutes move ds_model's estimate


def recent_minutes(con, gw, weeks=RECENT_WEEKS):
    """{element: mean minutes over the last ``weeks`` played gameweeks before ``gw``}.

    A gameweek he missed counts as 0, and a double counts as 90 at most."""
    gws = [g for (g,) in con.execute(
        "SELECT DISTINCT gw FROM player_gw WHERE gw < ? ORDER BY gw DESC LIMIT ?",
        (gw, weeks))]
    if not gws:
        return {}
    marks = ",".join("?" * len(gws))
    return {i: total / len(gws) for i, total in con.execute(
        f"SELECT element_id, SUM(MIN(minutes, 90)) FROM player_gw WHERE gw IN ({marks}) "
        "GROUP BY element_id", gws)}


def ds_forecast(con, gws, before_gw=None):
    """ds_model with everyone fit: ({gw: {element: points}}, {element: minutes})."""
    players = D.build_player_table(con, before_gw=before_gw, assume_fit=True)
    proj, _ = D.project_players(players, D.fit_team_ratings(con, before_gw=before_gw),
                                D.read_sql(con, "SELECT * FROM fixtures"), gws)
    return ({gw: {i: float(p[gw]) for i, p in proj.items()} for gw in gws},
            {int(i): float(m) for i, m in zip(players["id"], players["exp_min"])})


def combine(elements, shipped, second, expected, recent, playing, team_games):
    """{element: points} for one gameweek, with everyone fit.

    ``shipped`` is the shipped projection *without* form. ``expected`` and ``recent``
    are minutes per element, ``playing`` the teams with a fixture."""
    out = {}
    for e in elements:
        i = e["id"]
        if e["team"] not in playing or e["minutes"] <= 0:
            out[i] = 0.0
            continue
        ds, minutes = max(0.0, second.get(i, 0.0)), expected.get(i, 0.0)
        if minutes > 1:
            ds *= 1 - RECENT_WEIGHT + RECENT_WEIGHT * recent.get(i, 0.0) / minutes
        pts = (ds + shipped.get(i, 0.0)) / 2
        if team_games.get(e["team"], 0) >= F.FORM_MIN_GAMES:
            pts = (1 - FORM_BLEND) * pts + FORM_BLEND * float(e.get("form") or 0.0)
        out[i] = max(0.0, pts)
    return out


def project(con, boot, fixtures, gws, xg=None):
    """{gw: {element: points}} for coming gameweeks, from ``fpl.db`` and the API.

    ``con`` must hold this season's rows, committed or not."""
    fit = [{**e, "status": "a", "chance_of_playing_next_round": None, "news": ""}
           for e in boot["elements"]]
    rat, short = F.build_ratings(boot, fixtures, xg)
    games = {}
    for f in fixtures:
        if f["finished"]:
            for t in (f["team_h"], f["team_a"]):
                games[t] = games.get(t, 0) + 1
    second, expected = ds_forecast(con, gws)
    recent, out = recent_minutes(con, min(gws)), {}
    for gw in gws:
        shipped = F.project_with(rat, short, fit, fixtures, gw, team_games=games,
                                 params=F.current_params(form_blend=0.0))[0]
        pts = combine(fit, shipped, second[gw], expected, recent,
                      F.gw_fixtures(fixtures, gw), games)
        on = F.gameweek_clock(boot["events"], gw)
        out[gw] = {e["id"]: pts[e["id"]] * F.availability(e, on) for e in boot["elements"]}
    return out


def walk_forward(con, start=None, end=None, min_history=3):
    """`backtest.walk_forward` with the hybrid's projection in each row."""
    got = B.walk_forward(con, start, end, min_history)
    fixtures, short = B.load_fixtures(con), B.short_names(con)
    xg = F.team_xg_by_fixture(con) if F.USE_XG else {}
    out = {"rows": {}, "skipped": got["skipped"], "xg": got["xg"]}
    for gw, rows in got["rows"].items():
        elements, games = B.snapshot_before(con, gw), B.team_games_before(con, gw)
        shipped = F.project_with(B.ratings_before(con, short, gw, xg=xg), short, elements,
                                 fixtures, gw, team_games=games,
                                 params=F.current_params(form_blend=0.0))[0]
        second, expected = ds_forecast(con, [gw], before_gw=gw)
        pts = combine(elements, shipped, second[gw], expected, recent_minutes(con, gw),
                      F.gw_fixtures(fixtures, gw), games)
        out["rows"][gw] = [{**r, "proj": pts.get(r["id"], 0.0)} for r in rows]
    return out


def show(con, top):
    boot, fixtures = F.get("/bootstrap-static/"), F.get("/fixtures/")
    gw = next((e["id"] for e in boot["events"] if e["is_next"]), None)
    if gw is None:
        print("no gameweek left to project")
        return 1
    hybrid = project(con, boot, fixtures, [gw])[gw]
    shipped = F.project(boot, fixtures, gw)[0]
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    place = {i: n for n, i in enumerate(sorted(shipped, key=lambda i: -shipped[i]), 1)}
    print(f"HYBRID MODEL, GW{gw} -- on trial, not the verdict\n")
    print(f"{'':<4}{'player':<18}{'tm':<5}{'pos':<5}{'hybrid':>7}{'shipped':>9}{'rank':>6}")
    best = sorted(boot["elements"], key=lambda e: -hybrid[e["id"]])[:top]
    for n, e in enumerate(best, 1):
        i = e["id"]
        print(f"{n:<4}{e['web_name']:<18}{short[e['team']]:<5}"
              f"{F.POS_NAME[e['element_type']]:<5}{hybrid[i]:>7.2f}"
              f"{shipped.get(i, 0.0):>9.2f}{place.get(i, 0):>6}")
    print("\nrank: his place in the shipped model's order")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--backtest", action="store_true", help="grade it on this season")
    ap.add_argument("--top", type=int, default=20)
    a = ap.parse_args()
    if not os.path.exists(F.DB):
        print(f"no {F.DB} -- run ./weekly data", file=sys.stderr)
        return 1
    con = sqlite3.connect(f"file:{F.DB}?mode=ro", uri=True)
    try:
        if not a.backtest:
            return show(con, a.top)
        got = walk_forward(con)
        if not got["rows"]:
            print("nothing to replay -- run ./weekly data first", file=sys.stderr)
            return 1
        B.evaluate(got["rows"])
        v = B.compare(got["rows"], B.walk_forward(con)["rows"])
        print(f"\nagainst the shipped model: MAE {v['diff']:+.4f}  "
              f"95% CI [{v['lo']:+.4f}, {v['hi']:+.4f}]")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
