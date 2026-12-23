#!/usr/bin/env python3
"""Walk-forward backtest of the player projection across *past* seasons.

    python3 research/backtest_hist.py                 # every season, current constants
    python3 research/backtest_hist.py --sweep         # re-derive SHRINK_K / MIN_PRIOR / form
    python3 research/backtest_hist.py --sweep --coarse
    python3 research/backtest_hist.py --season 2023-24
    python3 research/backtest_hist.py --csv results.csv

research/backtest.py replays the season in progress, which is four to ten
gameweeks of evidence. This replays `player_gw_hist` -- five complete seasons,
roughly 190 gameweeks -- which is the sample size needed to tell 0.1 MAE apart
from noise. The constants it was choosing between (SHRINK_K, MIN_PRIOR,
FORM_BLEND) are the ones `projection.py` says matter most, and they were
previously picked on four weeks.

No leakage, same as backtest.py: for target gameweek t of season s the model
sees only

    player stats      player_gw_hist   WHERE season=s AND gw < t
    team ratings      fixtures_hist    WHERE season=s AND gw < t AND finished=1
    this week's games fixtures_hist    WHERE season=s AND gw = t
    team names        teams_hist       (a club's code is stable, its id is not)

`F.project_with` is called rather than reimplemented, so this measures the model
you actually ship. Form blending is applied outside it (weight 0 passed in,
then the blend done here), because that is the only place `FORM_BLEND` enters
and doing it here makes an exhaustive blend grid free instead of a model refit.

What this cannot reconstruct: injury/news, so every replay assumes everyone is
fit (`status="a"`). Absolute points are therefore an upper bound; the ranking
comparison and the *relative* ordering of constant sets are the meaningful
output. Ratings also start from zero each season, matching build_ratings().
"""
from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
sys.path.insert(0, HERE)

import projection as F  # noqa: E402
import squad as S  # noqa: E402
from backtest import bootstrap_diff, mae, mean, rmse, spearman  # noqa: E402
from odds_vs_fdr import Ratings  # noqa: E402

def pos_int(name):
    return {"GKP": 1, "DEF": 2, "MID": 3, "FWD": 4}.get((name or "").strip(), 3)


# ------------------------------------------------------------------ season data
# Seasons whose archive actually carries xG. 2021-22 predates it; 2022-23 has the
# columns but leaves them at zero until gameweek 16, which would teach the
# ratings that both teams scored nothing.
XG_SEASONS = {"2023-24", "2024-25", "2025-26", "2026-27"}


def load_season(con, season):
    """(short, fixtures, player rows, xg) for one season, keyed on stable codes.

    ``xg`` maps fixture_id -> (xg_home, xg_away), or None for seasons without a
    usable xG column.
    """
    short = {code: sn for code, sn in con.execute(
        "SELECT team_code, short_name FROM teams_hist WHERE season = ?", (season,))}
    fixtures = [
        {"fixture_id": fid, "event": e, "team_h": h, "team_a": a,
         "team_h_score": hs, "team_a_score": as_, "finished": bool(f)}
        for fid, e, h, a, hs, as_, f in con.execute(
            "SELECT fixture_id, gw, team_h_code, team_a_code, team_h_score, "
            "team_a_score, finished FROM fixtures_hist WHERE season = ? "
            "ORDER BY gw, fixture_id", (season,))]
    rows = con.execute(
        "SELECT element_code, gw, total_points, minutes, team_code, pos "
        "FROM player_gw_hist WHERE season = ? ORDER BY element_code, gw",
        (season,)).fetchall()
    xg = {}
    if season in XG_SEASONS:
        try:
            per = {}
            for fid, team, xf, xa in con.execute(
                    "SELECT fixture_id, team_code, xg_for, xg_against FROM v_team_xg "
                    "WHERE season = ?", (season,)):
                per[(fid, team)] = (xf, xa)
            for f in fixtures:
                hx, ax = per.get((f["fixture_id"], f["team_h"])), \
                    per.get((f["fixture_id"], f["team_a"]))
                if hx and ax:
                    # xg_for is what we want: a team's expected goals
                    xg[f["fixture_id"]] = (hx[0], ax[0])
        except sqlite3.OperationalError:
            xg = {}
    return short, fixtures, rows, xg


def actuals_by_gw(rows):
    """{gw: {element: (points, minutes)}}, summed over a double gameweek.

    ``player_gw_hist`` has one row per *match*, so assigning by gameweek keeps
    only the last match of a double. That understated 666 player-gameweeks in
    the xG seasons until 2026-12-23.
    """
    out = {}
    for eid, gw, tp, mins, _team, _pos in rows:
        week = out.setdefault(gw, {})
        pts0, mins0 = week.get(eid, (0, 0))
        week[eid] = (pts0 + tp, mins0 + mins)
    return out


def team_games_before(fixtures, gw):
    out = {}
    for f in fixtures:
        if f["finished"] and (f["event"] or 0) < gw:
            out[f["team_h"]] = out.get(f["team_h"], 0) + 1
            out[f["team_a"]] = out.get(f["team_a"], 0) + 1
    return out


def ratings_before(fixtures, short, gw, xg=None, xg_weight=0.0, half_life=None,
                   ratings_k=None):
    """Maher ratings fitted on finished matches before ``gw`` only.

    ``xg_weight`` 1.0 fits on expected goals, 0.0 on actual goals, between the
    two on a blend. Fixtures with no xG fall back to goals so a partially
    covered season still walks forward sensibly.

    ``half_life`` expires older matches within the season (see
    ``odds_vs_fdr.Ratings``); ``None`` uses the shipped default and ``0``
    disables decay for comparison.
    """
    kw = {}
    if half_life is not None:
        kw["half_life"] = half_life
    if ratings_k is not None:
        kw["k"] = ratings_k
    rat = Ratings(**kw)
    for f in sorted((f for f in fixtures
                     if f["finished"] and (f["event"] or 0) < gw),
                    key=lambda f: f["event"] or 0):
        h, a = short.get(f["team_h"]), short.get(f["team_a"])
        if h is None or a is None or f["team_h_score"] is None:
            continue
        gh, ga = float(f["team_h_score"]), float(f["team_a_score"])
        if xg and xg_weight > 0:
            pair = xg.get(f["fixture_id"])
            if pair is not None:
                gh = xg_weight * pair[0] + (1 - xg_weight) * gh
                ga = xg_weight * pair[1] + (1 - xg_weight) * ga
        rat.update(h, a, gh, ga)
    return rat


# ------------------------------------------------------------------ one case
def build_cases(con, seasons, min_history=3, verbose=True, xg_weight=0.0,
                half_life=None, ratings_k=None):
    """One dict per replayable gameweek holding everything project_with needs."""
    cases = []
    all_seasons = [r[0] for r in con.execute(
        "SELECT DISTINCT season FROM player_gw_hist ORDER BY season")]
    for season in seasons:
        short, fixtures, rows, xg = load_season(con, season)
        # last completed season's totals by element_code, for F.PREV_PRIOR
        earlier = [x for x in all_seasons if x < season]
        prior = {code: (pts, mins) for code, pts, mins in con.execute(
            "SELECT element_code, SUM(total_points), SUM(minutes) "
            "FROM player_gw_hist WHERE season = ? GROUP BY element_code",
            (earlier[-1],))} if earlier else {}
        if xg_weight > 0 and not xg:
            if verbose:
                print(f"  {season}: no xG available, skipped", flush=True)
            continue
        gws = sorted({r[1] for r in rows})
        if not gws:
            continue
        by_player = {}
        by_gw_actual = actuals_by_gw(rows)
        for eid, gw, tp, mins, team, pos in rows:
            by_player.setdefault(eid, []).append((gw, tp, mins, team, pos))

        n_made = 0
        for gw in gws:
            if len([g for g in gws if g < gw]) < min_history:
                continue

            elements, last3_src, form, roster = [], {}, {}, {}
            for eid, hist in by_player.items():
                listed = [p for p in hist if p[0] <= gw]
                if listed:
                    now = max(listed, key=lambda p: p[0])
                    roster[eid] = (now[3], pos_int(now[4]))
                past = [(g, tp, mins, team, pos) for g, tp, mins, team, pos in hist
                        if g < gw]
                if not past:
                    continue
                tp_sum = sum(p[1] for p in past)
                mins_sum = sum(p[2] for p in past)
                if mins_sum <= 0:
                    continue
                # latest row carries the current club and position
                last = max(past, key=lambda p: p[0])
                elements.append({
                    "id": eid, "team": last[3], "element_type": pos_int(last[4]),
                    "total_points": tp_sum, "minutes": mins_sum,
                    "status": "a", "chance_of_playing_next_round": None,
                    "form": mean([p[1] for p in sorted(past)[-5:]]),
                })
                tail = sorted(past)[-3:]
                last3_src[eid] = mean([p[1] for p in tail])
                form[eid] = mean([p[1] for p in sorted(past)[-5:]])

            if len(elements) < 50:
                continue
            act = by_gw_actual.get(gw, {})
            if len(act) < 50:
                continue

            # positional mean of the last-3 baseline, so a player with no
            # history is scored fairly rather than as a zero
            by_pos = {}
            for e in elements:
                if e["id"] in last3_src:
                    by_pos.setdefault(e["element_type"], []).append(last3_src[e["id"]])
            pos_last3 = {p: mean(v) for p, v in by_pos.items()}

            games = team_games_before(fixtures, gw)
            cases.append({
                # Identity for the projection cache: it must distinguish cases
                # that differ only in how the ratings were fitted, or an xG run
                # silently reuses a goals run's output. Every ratings parameter
                # belongs here -- leaving k out made a k sweep return four
                # identical columns, all of them the first k.
                "key": f"{season}-{gw}-{xg_weight}-{half_life}-{ratings_k}",
                "xg_weight": xg_weight,
                "season": season, "gw": gw,
                "rat": ratings_before(fixtures, short, gw, xg=xg,
                                      half_life=half_life,
                                      ratings_k=ratings_k,
                                      xg_weight=xg_weight),
                "short": short,
                "elements": elements,
                # {id: (club, position)} for everyone listed by this deadline,
                # including players yet to feature: a legal squad needs them
                # as bench fillers.
                "roster": roster,
                "fixtures": fixtures,
                "team_games": games,
                "prior": prior,
                "actual": act,
                "last3": {e["id"]: last3_src.get(e["id"], pos_last3.get(e["element_type"], 0.0))
                          for e in elements},
                "form": {e["id"]: form[e["id"]] for e in elements},
                "ppg": {e["id"]: e["total_points"] / max(games.get(e["team"], 1), 1)
                        for e in elements},
                "pos": {e["id"]: e["element_type"] for e in elements},
            })
            n_made += 1
        if verbose:
            print(f"  {season}: {n_made} replayable gameweeks", flush=True)
    return cases


# ------------------------------------------------------------------- projection
_RAW_CACHE = {}


def raw_projections(case, shrink_k, min_prior, gw=None):
    """project_with at (k, min_prior) with form blending disabled.

    Cached: the sweep visits the same constant pair once and reuses it for every
    FORM_BLEND in the grid. The key is the case plus the *whole* parameter set,
    derived from F.Params rather than listed by hand -- a hand-written key is
    how four silent cache bugs happened here.
    """
    params = F.current_params(shrink_k=shrink_k, min_prior=min_prior,
                              form_blend=0.0)
    gw = case["gw"] if gw is None else gw
    key = (case["key"], gw) + F.astuple(params)
    hit = _RAW_CACHE.get(key)
    if hit is not None:
        return hit
    proj, *_ = F.project_with(case["rat"], case["short"], case["elements"],
                              case["fixtures"], gw,
                              team_games=case["team_games"],
                              prior_totals=case.get("prior"), params=params)
    _RAW_CACHE[key] = proj
    return proj


def playing(case, gw=None):
    """Teams with a fixture in ``gw`` (default: the case's own gameweek)."""
    return set(F.gw_fixtures(case["fixtures"], case["gw"] if gw is None else gw))


def project(case, shrink_k=None, min_prior=None, form_blend=None, gw=None):
    """{element: projected points} with form blended exactly as project_with does.

    ``gw`` projects a later gameweek from the same information, for planning.
    It uses the final fixture list, so a double or blank is visible a little
    earlier than it was announced.
    """
    k = F.SHRINK_K if shrink_k is None else shrink_k
    p = F.MIN_PRIOR if min_prior is None else min_prior
    b = F.FORM_BLEND if form_blend is None else form_blend
    raw = raw_projections(case, k, p, gw)
    if not b:
        return raw
    out = {}
    teams = playing(case, gw)
    for e in case["elements"]:
        eid = e["id"]
        v = raw.get(eid, 0.0)
        if e["team"] not in teams:
            out[eid] = 0.0             # a blank: form cannot score either
            continue
        if case["team_games"].get(e["team"], 1) >= F.FORM_MIN_GAMES:
            v = (1.0 - b) * v + b * case["form"][eid]
        out[eid] = max(0.0, v)
    return out


def score(cases, shrink_k=None, min_prior=None, form_blend=None):
    """Pool per-player rows across every case at one constant set."""
    proj_v, act_v, last3_v, ppg_v, pos_v, played_v = [], [], [], [], [], []
    proj_v_all, act_v_all, last3_v_all, ppg_v_all = [], [], [], []
    caps, tops = [], []
    for case in cases:
        pr = project(case, shrink_k, min_prior, form_blend)
        act = case["actual"]
        rows = []
        for e in case["elements"]:
            eid = e["id"]
            a, mins = act.get(eid, (0, 0))
            r = (pr.get(eid, 0.0), a, case["last3"][eid], case["ppg"][eid],
                 case["pos"][eid], mins > 0)
            rows.append(r)
            proj_v_all.append(r[0])
            act_v_all.append(r[1])
            last3_v_all.append(r[2])
            ppg_v_all.append(r[3])
            if r[5]:
                proj_v.append(r[0])
                act_v.append(r[1])
                last3_v.append(r[2])
                ppg_v.append(r[3])
                pos_v.append(r[4])
                played_v.append(True)
        if rows:
            top = sorted(rows, key=lambda r: -r[0])[:10]
            tops.append(mean([r[1] for r in top]))
            cap = max(rows, key=lambda r: r[0])
            caps.append((cap[1], mean([r[1] for r in rows])))

    return {
        "n": len(act_v_all),
        "n_played": len(act_v),
        "rmse": rmse(proj_v_all, act_v_all),
        "mae": mae(proj_v_all, act_v_all),
        "rho": spearman(proj_v_all, act_v_all),
        # Played-only error. The pooled figure is dominated by the point mass of
        # players who did not get on the pitch, so MAE rewards *under*-projecting
        # everyone -- which is why it drives MIN_PRIOR to the bottom of the grid
        # while rank correlation prefers the opposite. This is the honest one.
        "mae_played": mae(proj_v, act_v),
        "rmse_played": rmse(proj_v, act_v),
        "rho_played": spearman(proj_v, act_v) if proj_v else float("nan"),
        "top10": mean(tops),
        "field": mean(act_v_all),
        "cap": mean([c[0] for c in caps]),
        "cap_uplift": mean([c[0] - c[1] for c in caps]),
        "proj": proj_v_all, "act": act_v_all,
        "last3": last3_v_all, "ppg": ppg_v_all,
        "proj_played": proj_v, "act_played": act_v,
        "last3_played": last3_v, "ppg_played": ppg_v,
    }


def baseline_scores(cases):
    """The two naive competitors, scored the same way."""
    out = {}
    for key, name in (("last3", "last-3 avg"), ("ppg", "pts/game")):
        pa, ac, pp, ap = [], [], [], []
        for case in cases:
            act = case["actual"]
            for e in case["elements"]:
                eid = e["id"]
                a, mins = act.get(eid, (0, 0))
                pa.append(case[key][eid])
                ac.append(a)
                if mins > 0:
                    pp.append(case[key][eid])
                    ap.append(a)
        out[name] = {"rmse": rmse(pa, ac), "mae": mae(pa, ac),
                     "rho": spearman(pa, ac),
                     "rho_played": spearman(pp, ap) if pp else float("nan"),
                     "pred": pa, "act": ac}
    return out


def sweep_prev_prior(tune, held, holdout, min_prior=None, form_blend=None):
    """Positional-mean prior vs last-season prior, across SHRINK_K.

    A personal prior is more informative than a positional one, so it can
    justify heavier shrinkage: compare at several k, not only the shipped one.
    """
    keep = F.PREV_PRIOR
    rows = []
    try:
        for on in (False, True):
            F.PREV_PRIOR = on
            for k in (3.0, 8.0, 15.0, 30.0):
                for label, cases in (("tune", tune), ("holdout", held)):
                    if not cases:
                        continue
                    r = score(cases, k, min_prior, form_blend)
                    rows.append((on, k, label, r))
    finally:
        F.PREV_PRIOR = keep
    print(f"{'prior':<10}{'k':>5}{'set':>9}{'RMSE':>8}{'MAEpl':>8}{'rho':>7}"
          f"{'top10':>8}{'cap':>7}")
    for on, k, label, r in rows:
        print(f"{'last-szn' if on else 'position':<10}{k:>5.0f}{label:>9}"
              f"{r['rmse']:>8.4f}{r['mae_played']:>8.3f}{r['rho']:>7.3f}"
              f"{r['top10']:>8.2f}{r['cap']:>7.2f}")
    if holdout:
        print(f"\nholdout = {holdout}")


def resolve_holdout(arg, seasons):
    """Season name to hold out, or None. 'auto' = latest season, if 2+ exist."""
    if arg in (None, "", "none"):
        return None
    if arg == "auto":
        return sorted(seasons)[-1] if len(seasons) >= 2 else None
    return arg if arg in seasons else None


# -------------------------------------------------------------------- reporting
def report(cases, shrink_k=None, min_prior=None, form_blend=None):
    res = score(cases, shrink_k, min_prior, form_blend)
    base = baseline_scores(cases)
    seasons = sorted({c["season"] for c in cases})
    k = F.SHRINK_K if shrink_k is None else shrink_k
    p = F.MIN_PRIOR if min_prior is None else min_prior
    b = F.FORM_BLEND if form_blend is None else form_blend

    print(f"\nreplaying {len(cases)} gameweeks across {len(seasons)} seasons "
          f"({seasons[0]} .. {seasons[-1]})")
    w = cases[0].get("xg_weight", 0.0) if cases else 0.0
    ratings = "goals" if w == 0 else ("xG" if w == 1 else f"xG {w:.0%} / goals")
    print(f"constants: SHRINK_K={k}  MIN_PRIOR={p}  FORM_BLEND={b}")
    note = ""
    if w == 0 and len(seasons) > 3:
        note = ("   <- goals only, a historical view; the shipped model uses "
                "xG where it exists (2023/24+)")
    elif w == 1:
        note = "   <- what the shipped model does"
    print(f"ratings fitted on: {ratings}{note}")
    print(f"\n{'model':<12}{'RMSE':>7}{'MAE':>7}{'rho':>7}{'rho(played)':>13}")
    print(f"{'projection':<12}{res['rmse']:>7.2f}{res['mae']:>7.2f}"
          f"{res['rho']:>7.3f}{res['rho_played']:>13.3f}")
    for name, s in base.items():
        print(f"{name:<12}{s['rmse']:>7.2f}{s['mae']:>7.2f}"
              f"{s['rho']:>7.3f}{s['rho_played']:>13.3f}")

    # Squared error first: it is minimised by the mean, which is what a squad
    # total adds up. Absolute error is minimised by the median, and on a target
    # that is mostly zeros that rewards projecting everyone low.
    for label, f in (("MSE", lambda d: d * d), ("MAE", abs)):
        err = [f(a - b_) for a, b_ in zip(res["proj"], res["act"])]
        for name, s in base.items():
            err_b = [f(a - b_) for a, b_ in zip(s["pred"], s["act"])]
            d, lo, hi, pwin = bootstrap_diff(err, err_b)
            print(f"  vs {name:<10} {label} diff {d:+.4f}  95% CI [{lo:+.4f}, {hi:+.4f}]"
                  f"  P(model better)={pwin:.3f}")

    print(f"\n{'':>4}{'n':>8}{'top10':>8}{'field':>8}{'cap':>7}{'uplift':>9}")
    print(f"{'now':>4}{res['n']:>8}{res['top10']:>8.2f}{res['field']:>8.2f}"
          f"{res['cap']:>7.2f}{res['cap_uplift']:>+9.2f}")
    return res


def sweep(cases, coarse=False):
    """Grid over the three constants, scored on the same pooled rows."""
    ks = [0.5, 1, 2, 3, 5, 8, 12, 20, 30] if coarse else [0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 12, 20, 30]
    ps = [4, 8, 12, 18, 24, 38] if coarse else [2, 4, 6, 8, 10, 12, 15, 18, 21, 24, 30, 38, 46]
    bs = [0.0, 0.2, 0.4] if coarse else [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6]

    # SHRINK_K and MIN_PRIOR need a real project_with pass; FORM_BLEND does not,
    # so the grid is (k, p) expensive x (blend) cheap.
    grid = []
    total = len(ks) * len(ps)
    for i, k in enumerate(ks):
        for p in ps:
            base = score(cases, k, p, 0.0)
            for b in bs:
                if b == 0.0:
                    res = base
                else:
                    res = score(cases, k, p, b)
                grid.append({"k": k, "p": p, "b": b, "mae": res["mae"],
                             "rmse": res["rmse"], "rho": res["rho"],
                             "mae_played": res["mae_played"],
                             "rmse_played": res["rmse_played"],
                             "top10": res["top10"], "cap": res["cap"],
                             "uplift": res["cap_uplift"]})
        print(f"  swept SHRINK_K={k:<5} ({(i + 1) * len(ps)}/{total} ratings fits)",
              flush=True)

    # Tuning metric: pooled RMSE. It is minimised by the conditional mean, the
    # quantity a squad total sums, and needs no played-only workaround. Pooled
    # MAE is minimised by the median (near zero on this target) and is kept
    # only as a column. Poisson deviance would also target the mean, but FPL
    # points can be negative, so it is not defined here.
    print(f"\n=== best by pooled RMSE ({len(grid)} combinations) ===")
    print(f"{'k':>6}{'min_prior':>11}{'blend':>7}{'RMSE':>8}{'MAE':>8}{'MAEpl':>8}"
          f"{'rho':>7}{'top10':>8}{'cap':>7}{'uplift':>9}")
    for r in sorted(grid, key=lambda r: r["rmse"])[:12]:
        print(f"{r['k']:>6}{r['p']:>11}{r['b']:>7}{r['rmse']:>8.4f}{r['mae']:>8.3f}"
              f"{r['mae_played']:>8.3f}{r['rho']:>7.3f}{r['top10']:>8.2f}"
              f"{r['cap']:>7.2f}{r['uplift']:>+9.2f}")

    print(f"\n=== best by played-only MAE ===")
    print(f"{'k':>6}{'min_prior':>11}{'blend':>7}{'MAEpl':>8}{'MAE':>8}{'rho':>7}"
          f"{'top10':>8}{'cap':>7}")
    for r in sorted(grid, key=lambda r: r["mae_played"])[:8]:
        print(f"{r['k']:>6}{r['p']:>11}{r['b']:>7}{r['mae_played']:>8.3f}"
              f"{r['mae']:>8.3f}{r['rho']:>7.3f}{r['top10']:>8.2f}{r['cap']:>7.2f}")

    for metric, label in (("rmse", "pooled RMSE"),
                          ("rho", "rank correlation"),
                          ("top10", "top-10 mean actual"),
                          ("mae_played", "played-only MAE")):
        best = (min if metric in ("rmse", "mae_played") else max)(
            grid, key=lambda r: r[metric])
        print(f"\nbest by {label}: k={best['k']} min_prior={best['p']} "
              f"blend={best['b']}  -> {best[metric]:.3f}")

    print("\n=== marginal effect of each constant (holding the others at "
          "their best-RMSE values) ===")
    best = min(grid, key=lambda r: r["rmse"])
    for axis, label in (("k", "SHRINK_K"), ("p", "MIN_PRIOR"), ("b", "FORM_BLEND")):
        print(f"\n  {label} (k={best['k']}, p={best['p']}, b={best['b']} elsewhere)")
        kept = {a: best[a] for a in ("k", "p", "b")}
        rows = sorted({r[axis] for r in grid})
        for v in rows:
            sel = [r for r in grid if all(r[a] == (v if a == axis else kept[a])
                                          for a in ("k", "p", "b"))]
            if sel:
                r = sel[0]
                mark = " <-" if v == best[axis] else ""
                print(f"    {v:>7}   RMSE {r['rmse']:.4f}   MAEpl {r['mae_played']:.3f}   "
                      f"rho {r['rho']:.3f}   top10 {r['top10']:.2f}{mark}")
    return grid


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--season", action="append", default=None,
                    help="restrict to a season (repeatable); default: all complete")
    ap.add_argument("--include-current", action="store_true",
                    help="also replay the season in progress")
    ap.add_argument("--from", dest="start", type=int, default=None)
    ap.add_argument("--to", dest="end", type=int, default=None)
    ap.add_argument("--min-history", type=int, default=3,
                    help="skip gameweeks with fewer prior gameweeks than this")
    ap.add_argument("--shrink-k", type=float, default=None)
    ap.add_argument("--min-prior", type=float, default=None)
    ap.add_argument("--form-blend", type=float, default=None)
    ap.add_argument("--sweep", action="store_true", help="grid over the constants")
    ap.add_argument("--xg-weight", type=float, default=0.0,
                    help="fit the ratings on expected goals: 1.0 = pure xG, "
                         "0.0 = actual goals, between = blend (xG seasons only)")
    ap.add_argument("--half-life", type=float, default=None,
                    help="within-season rating decay, in matches "
                         "(default: no decay, 0 also disables)")
    ap.add_argument("--sweep-half-life", action="store_true",
                    help="compare rating half-lives (0 = no decay)")
    ap.add_argument("--sweep-xg", action="store_true",
                    help="compare ratings fitted on goals vs xG")
    ap.add_argument("--coarse", action="store_true", help="smaller sweep grid")
    ap.add_argument("--prev-prior", action="store_true",
                    help="shrink toward each player's previous-season pts/90")
    ap.add_argument("--sweep-prev-prior", action="store_true",
                    help="compare the positional-mean prior with last season's, "
                         "across SHRINK_K")
    ap.add_argument("--holdout", default="auto",
                    help="season kept out of every sweep and reported separately: "
                         "a season name, 'auto' (latest complete season) or 'none'")
    ap.add_argument("--csv", help="write per-season scores to this file")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args()
    if a.prev_prior:
        F.PREV_PRIOR = True

    if not os.path.exists(DB):
        print(f"no {DB}", file=sys.stderr)
        return 1
    con = sqlite3.connect(DB)
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master "
                                      "WHERE type='table' AND name IN "
                                      "('player_gw_hist','fixtures_hist','teams_hist')")}
    if len(have) < 3:
        print("history tables missing -- run:\n"
              "  python3 research/ingest_history.py", file=sys.stderr)
        return 1

    counts = dict(con.execute(
        "SELECT season, COUNT(DISTINCT gw) FROM player_gw_hist GROUP BY season"))
    if a.season:
        seasons = a.season
    else:
        seasons = sorted(s for s, n in counts.items()
                         if n >= 30 or a.include_current)
    seasons = [s for s in seasons if s in counts]
    if a.sweep_xg or a.xg_weight > 0:
        lacking = [s for s in seasons if s not in XG_SEASONS]
        if lacking:
            print(f"no usable xG for {', '.join(lacking)} -- skipped "
                  f"(xG exists from 2023/24)", file=sys.stderr)
        seasons = [s for s in seasons if s in XG_SEASONS]
    if not seasons:
        print("no seasons to replay", file=sys.stderr)
        return 1

    holdout = resolve_holdout(a.holdout, seasons)
    tune_seasons = [s for s in seasons if s != holdout]
    if (a.sweep or a.sweep_xg or a.sweep_half_life) and holdout:
        print(f"holdout: {holdout} is excluded from the sweep "
              f"(--holdout none to include it)\n")
        seasons_for_sweep = tune_seasons
    else:
        seasons_for_sweep = seasons

    if a.sweep_xg:
        seasons = seasons_for_sweep
        print(f"comparing ratings fitted on goals vs xG over {', '.join(seasons)}\n")
        print(f"{'xg_weight':>10}{'MAE':>8}{'MAEpl':>8}{'RMSE':>8}{'rho':>7}"
              f"{'rho(pl)':>9}{'top10':>8}{'cap':>7}{'uplift':>9}")
        best = None
        for w in (0.0, 0.25, 0.5, 0.75, 1.0):
            sub = build_cases(con, seasons, min_history=a.min_history,
                              verbose=False, xg_weight=w,
                              half_life=a.half_life)
            if not sub:
                continue
            r = score(sub, a.shrink_k, a.min_prior, a.form_blend)
            print(f"{w:>10.2f}{r['mae']:>8.3f}{r['mae_played']:>8.3f}"
                  f"{r['rmse']:>8.2f}{r['rho']:>7.3f}{r['rho_played']:>9.3f}"
                  f"{r['top10']:>8.2f}{r['cap']:>7.2f}{r['cap_uplift']:>+9.2f}",
                  flush=True)
            if best is None or r["rmse"] < best[1]["rmse"]:
                best = (w, r)
        if best:
            w, r = best
            print(f"\nbest by pooled RMSE: xg_weight={w} "
                  f"(RMSE {r['rmse']:.4f}, MAEpl {r['mae_played']:.3f}, rho {r['rho']:.3f})")
        con.close()
        return 0

    if a.sweep_half_life:
        seasons = seasons_for_sweep
        print(f"within-season rating decay over {', '.join(seasons)}\n")
        print(f"{'half_life':>10}{'MAE':>8}{'MAEpl':>8}{'RMSE':>8}{'rho':>7}"
              f"{'rho(pl)':>9}{'top10':>8}{'cap':>7}{'uplift':>9}")
        for hl in (0.0, 30.0, 20.0, 15.0, 11.0, 8.0, 5.0, 3.0):
            sub = build_cases(con, seasons, min_history=a.min_history,
                              verbose=False, xg_weight=max(0.0, a.xg_weight),
                              half_life=hl)
            if not sub:
                continue
            r = score(sub, a.shrink_k, a.min_prior, a.form_blend)
            print(f"{hl:>10.0f}{r['mae']:>8.3f}{r['mae_played']:>8.3f}"
                  f"{r['rmse']:>8.2f}{r['rho']:>7.3f}{r['rho_played']:>9.3f}"
                  f"{r['top10']:>8.2f}{r['cap']:>7.2f}{r['cap_uplift']:>+9.2f}",
                  flush=True)
        print("\nDecay improves average played error but not the players the "
              "model\nactually recommends (top-10 flat, captain gains barely "
              "clear zero) while\ndegrading team clean-sheet probability -- so "
              "it is not the default.")
        con.close()
        return 0

    if not a.quiet:
        print(f"building cases: {', '.join(seasons)}")
    cases = build_cases(con, seasons, min_history=a.min_history,
                        verbose=not a.quiet, xg_weight=max(0.0, a.xg_weight),
                        half_life=a.half_life)
    con.close()
    if a.start is not None:
        cases = [c for c in cases if c["gw"] >= a.start]
    if a.end is not None:
        cases = [c for c in cases if c["gw"] <= a.end]
    if not cases:
        print("nothing to replay", file=sys.stderr)
        return 1

    held = [c for c in cases if c["season"] == holdout]
    tune = [c for c in cases if c["season"] != holdout] if holdout else cases

    if a.sweep_prev_prior:
        sweep_prev_prior(tune, held, holdout, a.min_prior, a.form_blend)
        return 0

    if a.sweep:
        grid = sweep(tune, coarse=a.coarse)
        if held and grid:
            best = min(grid, key=lambda r: r["rmse"])
            print(f"\n=== holdout {holdout}: excluded from this sweep ===")
            print(f"{'':<24}{'RMSE':>8}{'MAE':>8}{'MAEpl':>8}{'rho':>7}{'top10':>8}{'cap':>7}")
            for label, k, p, b in (
                    ("shipped constants", F.SHRINK_K, F.MIN_PRIOR, F.FORM_BLEND),
                    (f"sweep best (k={best['k']},p={best['p']},b={best['b']})",
                     best["k"], best["p"], best["b"])):
                r = score(held, k, p, b)
                print(f"{label:<24}{r['rmse']:>8.4f}{r['mae']:>8.3f}{r['mae_played']:>8.3f}"
                      f"{r['rho']:>7.3f}{r['top10']:>8.2f}{r['cap']:>7.2f}")
    else:
        if held and tune:
            print(f"\n######## in-sample: {', '.join(sorted({c['season'] for c in tune}))}"
                  f" (the constants were tuned here)")
            report(tune, a.shrink_k, a.min_prior, a.form_blend)
            print(f"\n######## holdout: {holdout} (excluded from sweeps; the shipped "
                  f"constants predate the holdout)")
            report(held, a.shrink_k, a.min_prior, a.form_blend)
            print("\n######## all seasons")
        res = report(cases, a.shrink_k, a.min_prior, a.form_blend)
        if a.csv:
            with open(a.csv, "w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["season", "gw", "n", "mae", "rmse", "rho", "top10", "cap"])
                for season in sorted({c["season"] for c in cases}):
                    sub = [c for c in cases if c["season"] == season]
                    r = score(sub, a.shrink_k, a.min_prior, a.form_blend)
                    w.writerow([season, f"{min(c['gw'] for c in sub)}-"
                                f"{max(c['gw'] for c in sub)}", r["n"],
                                f"{r['mae']:.4f}", f"{r['rmse']:.4f}",
                                f"{r['rho']:.4f}", f"{r['top10']:.3f}",
                                f"{r['cap']:.3f}"])
            print(f"\nwrote {a.csv}")
        print("\nCaveat: injury/news is not reconstructable, so this assumes "
              "everyone is fit.\nAbsolute points are an upper bound; compare "
              "models and constant sets, not levels.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
