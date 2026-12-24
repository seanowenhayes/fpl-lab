#!/usr/bin/env python3
"""Grade the learned models against the hybrid, the best of the formulas so far.

    python3 research/ml_hist.py                                  # forecasts
    python3 research/ml_hist.py --model trees-stats --fresh      # a new squad weekly
    python3 research/ml_hist.py --model trees-stats --policy planner
    python3 research/ml_hist.py --model trees-stats --policy planner --holdout

Walk-forward: a model predicting a gameweek has seen every earlier season and the
earlier gameweeks of this one, and is refitted every four gameweeks.

Choose on the tuning seasons, 2023-24 and 2024-25. ``--holdout`` grades 2025-26 and
wants the one chosen ``--model``: trying them all there would make it another tuning
season. It is already weaker than it was, since the hybrid was checked on it too.

Models are named by kind and input, "trees-stats" or "net-stacked". "+hybrid" is the
plain average with the hybrid. See ml_model.py.
"""
from __future__ import annotations

import os

# one thread each: the work is spread over processes. Set before numpy loads.
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_v, "1")

import argparse  # noqa: E402
import sqlite3  # noqa: E402
import sys  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402

import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import backtest as B  # noqa: E402
import backtest_hist as BH  # noqa: E402
import decision_replay as R  # noqa: E402
import hybrid_hist as HH  # noqa: E402
import ml_model as M  # noqa: E402
import planner as PL  # noqa: E402
import squad as S  # noqa: E402

TUNING, HOLDOUT = ("2023-24", "2024-25"), "2025-26"
REFIT = 4                        # gameweeks between fits
KINDS = [f"{m}-{i}" for i in ("stats", "stacked") for m in M.MODELS] + ["trees-ahead"]
NAMES = KINDS + [f"{m}-stats+hybrid" for m in M.MODELS]


def _table(job):
    """{(season, gw): `ml_model.match_rows` for the next five weeks}, one season."""
    season, hybrid = job
    con = HH._read_only()
    data = M.Season(con, season)
    cases = BH.build_cases(con, [season], verbose=False,
                           xg_weight=1.0 if data.has_xg else 0.0)
    con.close()
    out = {}
    for case in cases:
        X, y, who, dc = M.match_rows(data, case, hybrid.get((season, case["gw"])),
                                     HH.WEEKS)
        out[season, case["gw"]] = X, y, who, dc
    return out


def training_rows(table, season, start, ahead):
    """(X, y) from every deadline before ``start``. With ``ahead``, matches up to five
    weeks after each deadline count too, but only those played before ``start``."""
    Xs, ys = [], []
    for (s, gw0) in sorted(table):
        if (s, gw0) >= (season, start):
            continue
        X, y, who, _dc = table[s, gw0]
        keep = np.array([gw == gw0 or (ahead and (s, gw) < (season, start))
                         for _i, gw in who])
        Xs.append(X[keep])
        ys.append(y[keep])
    return np.vstack(Xs), np.concatenate(ys)


_TABLE = {}


def _share(table):
    _TABLE.update(table)


def _fit(job):
    """Fit one model on everything before ``start`` and project the block after it."""
    kind, season, start = job
    name, inputs = kind.split("-")
    model = M.Fitted(name, inputs,
                     *training_rows(_TABLE, season, start, inputs == "ahead"))
    out = {}
    for gw in range(start, start + REFIT):
        if (season, gw) in _TABLE:
            X, _y, who, dc = _TABLE[season, gw]
            out[season, gw] = M.gather(who, model.predict(X) + dc)
    return kind, out


def forecasts(kinds, seasons, hybrid, jobs):
    """{kind: {(season, gw): {target gw: {element: points}}}}, as `hybrid_hist`."""
    con = HH._read_only()
    known = [s for (s,) in con.execute("SELECT DISTINCT season FROM player_gw_hist")]
    con.close()
    # training stops at the last season graded, so nothing later can leak in
    known = sorted(s for s in known if s <= max(seasons))
    table, got = {}, {k: {} for k in kinds}
    with ProcessPoolExecutor(jobs) as pool:
        for part in pool.map(_table, [
                (s, {k: v for k, v in hybrid.items() if k[0] == s}) for s in known]):
            table.update(part)
    work = [(k, s, gw) for k in kinds for s in seasons for gw in range(4, 39, REFIT)]
    with ProcessPoolExecutor(jobs, initializer=_share, initargs=(table,)) as pool:
        for kind, part in pool.map(_fit, work):
            got[kind].update(part)
    return got


def with_hybrid(forecast, hybrid):
    """The plain average of the two, gameweek by gameweek."""
    return {key: {gw: {i: (p + hybrid[key][gw].get(i, 0.0)) / 2 for i, p in week.items()}
                  for gw, week in weeks.items()} for key, weeks in forecast.items()}


def grade(cases, forecast):
    """Forecast metrics, and the squared error of each gameweek for pairing."""
    pred, act, played, tops, caps, weekly = [], [], [], [], [], []
    for case in cases:
        gw = case["gw"]
        mine = forecast[case["season"], gw].get(gw, {})
        rows = [(mine.get(e["id"], 0.0), *case["actual"].get(e["id"], (0, 0)))
                for e in case["elements"]]
        rows.sort(key=lambda r: -r[0])
        tops.append(B.mean([r[1] for r in rows[:10]]))
        caps.append(rows[0][1])
        weekly.append(B.mean([(r[0] - r[1]) ** 2 for r in rows]))
        pred += [r[0] for r in rows]
        act += [r[1] for r in rows]
        played += [r[2] > 0 for r in rows]
    on = [(p, a) for p, a, f in zip(pred, act, played) if f]
    high = [(p, a) for p, a in zip(pred, act) if p >= 5]
    return {"rmse": B.rmse(pred, act), "mae": B.mae(pred, act),
            "rho": B.spearman(pred, act), "rho_played": B.spearman(*zip(*on)),
            "top10": B.mean(tops), "captain": B.mean(caps),
            "high": B.mean([a - p for p, a in high]) if len(high) >= 20 else float("nan"),
            "weekly": weekly, "tops": tops}


def report(cases, models, base="hybrid"):
    got = {name: grade(cases, f) for name, f in models.items()}
    print(f"\n{len(cases)} gameweeks, identical players. 'high' is actual minus "
          f"projected for\nplayers projected at 5 or more. Differences are against the "
          f"{base}, 95% CI over\ngameweeks: below zero is better for MSE, above for "
          f"top-10.\n")
    print(f"{'model':<21}{'RMSE':>7}{'MAE':>7}{'rho':>7}{'rho pl':>8}{'top10':>7}"
          f"{'capt':>6}{'high':>7}   {'MSE difference':<26}top-10 difference")
    for name, g in got.items():
        line = (f"{name:<21}{g['rmse']:>7.3f}{g['mae']:>7.3f}{g['rho']:>7.3f}"
                f"{g['rho_played']:>8.3f}{g['top10']:>7.2f}{g['captain']:>6.2f}"
                f"{g['high']:>+7.2f}")
        if name != base:
            for key, form in (("weekly", "+.3f"), ("tops", "+.2f")):
                d, lo, hi, _p = R.paired_ci(
                    [a - b for a, b in zip(g[key], got[base][key])])
                line += f"   {f'{d:{form}} [{lo:{form}}, {hi:{form}}]':<23}"
        print(line.rstrip())
    return got


def report_ahead(cases, models):
    """RMSE by how many weeks away the gameweek is, which is what a planner uses."""
    actual = {(c["season"], c["gw"]): c["actual"] for c in cases}
    print(f"\n{'RMSE, weeks ahead':<21}" + "".join(f"{h:>8}" for h in range(HH.WEEKS)))
    for name, forecast in models.items():
        cells = []
        for h in range(HH.WEEKS):
            pred, act = [], []
            for c in cases:
                key = c["season"], c["gw"]
                week = actual.get((key[0], key[1] + h))
                if week is None:
                    continue
                mine = forecast[key].get(key[1] + h, {})
                for e in c["elements"]:
                    pred.append(mine.get(e["id"], 0.0))
                    act.append(week.get(e["id"], (0, 0))[0])
            cells.append(f"{B.rmse(pred, act):>8.3f}")
        print(f"{name:<21}" + "".join(cells))


def _fresh(job):
    """Points for the best 100.0m squad of one gameweek, bought from nothing."""
    name, key, proj, roster, prices, actual = job
    pool = []
    for pos in S.SQUAD_SHAPE:
        mine = sorted(({"id": i, "pos": p, "club": club, "cost": prices[i],
                        "proj": max(proj.get(i, 0.0), 1e-6)}
                       for i, (club, p) in roster.items() if p == pos and prices[i]),
                      key=lambda p: -p["proj"])
        # the best, and the cheapest of the rest to fill the bench
        pool += mine[:30] + sorted(mine[30:], key=lambda p: p["cost"])[:4]
    xi = S.best_xi(PL.best_squad(pool, R.BUDGET, bench_weight=0.1))
    return name, key, R.score_xi(xi.xi, xi.bench, xi.captain["id"], xi.vice["id"],
                                 actual)[0]


def report_fresh(cases, models, prices, jobs, base="hybrid"):
    """A less noisy decision test than a season of transfers: every gameweek stands
    alone, so one early move cannot colour the rest. It ignores transfer limits."""
    work = []
    for c in cases:
        key = c["season"], c["gw"]
        cost = {i: R.price_at(prices[key[0]], i, key[1]) for i in c["roster"]}
        work += [(n, key, f[key][key[1]], c["roster"], cost, c["actual"])
                 for n, f in models.items()]
    got = {n: {} for n in models}
    with ProcessPoolExecutor(jobs) as pool:
        for name, key, pts in pool.map(_fresh, work, chunksize=4):
            got[name][key] = pts
    print("\na new 100.0m squad every gameweek, points per gameweek:")
    for name, weeks in got.items():
        d, lo, hi, p = R.paired_ci([weeks[k] - got[base][k] for k in weeks])
        print(f"{name:<21}{B.mean(list(weeks.values())):>7.2f}" + (
            "" if name == base else f"   {d:+.2f} [{lo:+.2f}, {hi:+.2f}] P={p:.3f}"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model", action="append", choices=NAMES, default=None,
                    help="grade only this one (repeatable; default all)")
    ap.add_argument("--policy", default=None, help="also replay decisions with this "
                    "transfer rule, e.g. planner (a few minutes a model)")
    ap.add_argument("--fresh", action="store_true",
                    help="also score the best new squad of each gameweek")
    ap.add_argument("--holdout", action="store_true",
                    help=f"grade {HOLDOUT} instead; needs exactly one --model")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    a = ap.parse_args()
    if a.holdout and len(a.model or []) != 1:
        ap.error("--holdout needs exactly one --model: choose on the tuning seasons")

    names, seasons = a.model or NAMES, [HOLDOUT] if a.holdout else list(TUNING)
    print(f"learned models: {', '.join(seasons)}", flush=True)
    # the tuning seasons too: "stacked" models train on the hybrid's past projections
    hybrid = HH.forecasts(list(TUNING) + [HOLDOUT] * a.holdout, a.jobs)
    kinds = list(dict.fromkeys(n.removesuffix("+hybrid") for n in names))
    raw = forecasts(kinds, seasons, hybrid, a.jobs)
    learned = {n: with_hybrid(raw[n.removesuffix("+hybrid")], hybrid)
               if n.endswith("+hybrid") else raw[n] for n in names}

    con = HH._read_only()
    cases = BH.build_cases(con, seasons, verbose=False, xg_weight=1.0)
    prices = R.load_prices(con, seasons)
    con.close()
    shipped = {(c["season"], c["gw"]): {
        gw: BH.project(c, gw=gw) for gw in range(c["gw"], min(c["gw"] + HH.WEEKS, 39))}
        for c in cases}
    models = {"shipped": shipped, "hybrid": hybrid, **learned}
    report(cases, models)
    report_ahead(cases, models)
    if a.fresh:
        report_fresh(cases, models, prices, a.jobs)
    if a.policy:
        print(f"\ndecision replay, {a.policy}, five squads a season:", flush=True)
        R.report_policies(R.summarise_policies(
            HH.replays({"hybrid": hybrid, **learned}, a.policy, seasons, a.jobs),
            "hybrid", HOLDOUT), "hybrid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
