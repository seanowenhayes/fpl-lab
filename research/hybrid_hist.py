#!/usr/bin/env python3
"""Grade the hybrid model on past seasons, paired against the shipped model.

    python3 research/hybrid_hist.py                       # forecasts, one-week rule
    python3 research/hybrid_hist.py --policy planner      # the real verdict, ~7 minutes
    python3 research/hybrid_hist.py --season 2024-25 --no-replay

Both models see the same information, player-gameweeks, prices and rules. The
replay averages five squads a season, like `decision_replay.py --policy`.
`hybrid.py` says which seasons its settings were picked on.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import backtest as B  # noqa: E402
import backtest_hist as BH  # noqa: E402
import decision_replay as R  # noqa: E402
import ds_hist as H  # noqa: E402
import hybrid as Y  # noqa: E402
import policies as PO  # noqa: E402

WEEKS = 5                        # gameweeks ahead, as far as the planner looks


def _read_only():
    return sqlite3.connect(f"file:{H.DB}?mode=ro", uri=True)


def _forecast_part(job):
    """{(season, gw): {target gw: projections}} for every n-th gameweek."""
    season, (i, n) = job
    src = _read_only()
    cases = BH.build_cases(src, [season], verbose=False, xg_weight=1.0)
    db, rows = H.season_db(src, season)
    out = {}
    try:
        for case in cases[i::n]:
            gw = case["gw"]
            H.set_elements(db, rows, gw)
            targets = list(range(gw, min(gw + WEEKS, 39)))
            second, expected = Y.ds_forecast(db, targets, before_gw=gw)
            recent = Y.recent_minutes(db, gw)
            elements = [{**e, "form": case["form"][e["id"]]} for e in case["elements"]]
            out[season, gw] = {
                t: Y.combine(elements, BH.project(case, form_blend=0.0, gw=t), second[t],
                             expected, recent, BH.playing(case, t), case["team_games"])
                for t in targets}
    finally:
        db.close()
        src.close()
    return out


def forecasts(seasons, jobs):
    out = {}
    with ProcessPoolExecutor(jobs) as pool:
        for part in pool.map(_forecast_part,
                             [(s, (i, jobs)) for s in seasons for i in range(jobs)]):
            out.update(part)
    return out


_MODELS, _WORK = {}, {}


def _share(models):
    _MODELS.update(models)


def _chain(job):
    """One (model, rule, season, opening gameweek) chain, in a worker process."""
    model, rule, season, start = job
    if season not in _WORK:
        con = _read_only()
        _WORK[season] = (BH.build_cases(con, [season], verbose=False, xg_weight=1.0),
                         R.load_prices(con, [season]))
        con.close()
    cases, prices = _WORK[season]
    cases = [c for c in cases if c["gw"] >= start]
    if _MODELS[model]:
        cases = [{**c, "forecast": _MODELS[model][season, c["gw"]]} for c in cases]
    recs = R.replay(cases, prices, [season], lambda c: PO.ahead(c, 1)[0], None,
                    policy=PO.parse(rule))
    return model, [((season, r["gw"]), [r["pts"], r["moves"], r["hits"]]) for r in recs]


def replays(models, rule, seasons, jobs):
    """{model: {(season, gw): [mean points, moves, hits]}}. ``models`` is {name: what
    `forecasts` returns}, or None for the shipped projection."""
    got = {name: {} for name in models}
    work = [(m, rule, s, start) for s in seasons for start in R.STARTS for m in got]
    with ProcessPoolExecutor(jobs, initializer=_share, initargs=(models,)) as pool:
        for model, recs in pool.map(_chain, work):
            for key, vals in recs:
                got[model].setdefault(key, []).append(vals)
    return {m: {k: [B.mean(col) for col in zip(*v)] for k, v in weeks.items()}
            for m, weeks in got.items()}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--season", action="append", default=None)
    ap.add_argument("--policy", default="one-week", help="transfer rule for the replay")
    ap.add_argument("--no-replay", action="store_true", help="forecast metrics only")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    a = ap.parse_args()

    con = _read_only()
    counts = dict(con.execute(
        "SELECT season, COUNT(DISTINCT gw) FROM player_gw_hist GROUP BY season"))
    seasons = a.season or sorted(s for s, n in counts.items()
                                 if n >= 30 and s in BH.XG_SEASONS)
    print(f"hybrid replay: {', '.join(seasons)}", flush=True)
    hybrid = forecasts(seasons, a.jobs)
    cases = BH.build_cases(con, seasons, verbose=False, xg_weight=1.0)
    con.close()
    H.paired_report(cases, {k: v[k[1]] for k, v in hybrid.items()}, "hybrid")
    if not a.no_replay:
        print(f"\ndecision replay, {a.policy}, five squads a season:", flush=True)
        R.report_policies(R.summarise_policies(
            replays({"shipped": None, "hybrid": hybrid}, a.policy, seasons, a.jobs), "shipped",
            BH.resolve_holdout("auto", seasons)), "shipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
