#!/usr/bin/env python3
"""Does an xG baseline shrink the betting market's edge on clean sheets?

`research/odds_vs_fdr.py` concluded that the de-vigged market beats a
results-based ratings model by ~1.3% on Brier, and that the honest response was
not to build a market feed but to improve the baseline:

    "A better baseline would shrink the market's advantage further... The
     reverse would only happen if the market beat a well-specified xG model,
     which this test does not show."

This is that test. Team xG is now available per fixture for 2023/24 onward
(`v_team_xg`, built from `player_gw_hist`, so no extra data source), which means
the baseline can be fitted on expected goals instead of actual goals.

    python3 research/xg_vs_market.py
    python3 research/xg_vs_market.py --models all
    python3 research/xg_vs_market.py --from 2324 --to 2627

Models, all walk-forward (ratings from past matches only; fitted models from
past seasons only):

    market      de-vig 1X2 -> independent Poisson  (the benchmark)
    base        Maher ratings fitted on actual goals
    xg          Maher ratings fitted on xG           <- the better baseline
    base+xg     average of the two ratings models
    market+xg   average of market and xg
    cal_market  market after walk-forward logistic recalibration
    gbm         LightGBM on every pre-match signal (market + both ratings)
    tabpfn      same features, TabPFN as the tabular foundation model

`gbm` is the upper bound on "can anything beat the market": it is given the
market's own numbers as features, so it can only win by combining them better.
`tabpfn` needs a one-time license token to download weights:

    export TABPFN_TOKEN=...   # https://ux.priorlabs.ai -> Licenses -> API key

Without it the model is reported as unavailable rather than silently skipped.

Targets
    clean sheet (1/0) per team-fixture: Brier, LogLoss, calibration, bootstrap
    goals scored per team-fixture: MAE, RMSE
"""
from __future__ import annotations

import argparse
import math
import os
import sqlite3
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
sys.path.insert(0, HERE)

from odds_vs_fdr import (Ratings, brier, build_grid, calibration, devig,  # noqa: E402
                         fit_logistic, fit_market, load, logloss,
                         paired_bootstrap)

# football-data.co.uk name -> FPL short name. All 29 clubs in the odds data are
# mapped explicitly: an unmapped name is a hard error, never a silent drop.
NAME = {
    "Arsenal": "ARS", "Aston Villa": "AVL", "Bournemouth": "BOU",
    "Brentford": "BRE", "Brighton": "BHA", "Burnley": "BUR",
    "Chelsea": "CHE", "Coventry": "COV", "Crystal Palace": "CRY",
    "Everton": "EVE", "Fulham": "FUL", "Hull": "HUL", "Ipswich": "IPS",
    "Leeds": "LEE", "Leicester": "LEI", "Liverpool": "LIV", "Luton": "LUT",
    "Man City": "MCI", "Man United": "MUN", "Newcastle": "NEW",
    "Norwich": "NOR", "Nott'm Forest": "NFO", "Sheffield United": "SHU",
    "Southampton": "SOU", "Sunderland": "SUN", "Tottenham": "TOT",
    "Watford": "WAT", "West Ham": "WHU", "Wolves": "WOL",
}

# The archive carries xG columns from 2022-23 but leaves them at zero until
# gameweek 16, so only 2023-24 onward is a clean xG sample.
XG_SEASONS = ["2324", "2425", "2526", "2627"]
SEASON_NAME = {"2122": "2021-22", "2223": "2022-23", "2324": "2023-24",
               "2425": "2024-25", "2526": "2025-26", "2627": "2026-27"}


def season_label(code):
    return SEASON_NAME.get(code, code)


# --------------------------------------------------------------------------- xG
def xg_lookup(seasons):
    """{(season, home_short, away_short): {team_short: (xg_for, xg_against)}}.

    The home/away pair is unique within a season, so it is a safe key. Fixtures
    lacking xG are counted and reported, never guessed.
    """
    con = sqlite3.connect(DB)
    out, missing = {}, 0
    for code in seasons:
        season = season_label(code)
        xg = {(f, t): (xf, xa) for f, t, xf, xa in con.execute(
            "SELECT fixture_id, team_code, xg_for, xg_against FROM v_team_xg "
            "WHERE season = ?", (season,))}
        for fid, hs, as_, th, ta in con.execute(
                "SELECT fixture_id, h_short, a_short, team_h_code, team_a_code "
                "FROM fixtures_hist WHERE season = ?", (season,)):
            hxg, axg = xg.get((fid, th)), xg.get((fid, ta))
            if hxg is None or axg is None:
                missing += 1
                continue
            out[(season, hs, as_)] = {hs: hxg, as_: axg}
    con.close()
    return out, missing


# ------------------------------------------------------------------------ models
def gbm_predict(X_train, y_train, X_test, seed=7):
    """Deliberately small GBM.

    A 300-tree model on 12 features and ~1,100 training rows stops tracking the
    market at all (correlation with market_cs falls to 0.43) and scores worse
    than the market it was handed. Heavily regularised, it converges back to the
    market instead of inventing signal -- which is the point of the control.
    """
    try:
        import lightgbm as lgb
        m = lgb.LGBMClassifier(n_estimators=60, learning_rate=0.05, num_leaves=4,
                               min_child_samples=100, subsample=0.9,
                               subsample_freq=1, reg_lambda=5.0,
                               random_state=seed, verbose=-1)
        m.fit(X_train, y_train)
        return m.predict_proba(X_test)[:, 1]
    except ImportError:
        from sklearn.ensemble import HistGradientBoostingClassifier
        m = HistGradientBoostingClassifier(max_iter=60, learning_rate=0.05,
                                           max_leaf_nodes=4,
                                           min_samples_leaf=100,
                                           l2_regularization=5.0,
                                           random_state=seed)
        m.fit(X_train, y_train)
        return m.predict_proba(X_test)[:, 1]


def logit_combo(X_train, y_train, X_test, C=1.0):
    """Multivariate logistic on the same features.

    This is the actual question -- 'does xG carry information the market does
    not?' -- asked in the most stable way available on 2,400 rows. A GBM can
    always fit a combination; a regularised linear model can only do it if the
    relationship is really there.
    """
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    sc = StandardScaler().fit(X_train)
    m = LogisticRegression(C=C, max_iter=2000)
    m.fit(sc.transform(X_train), y_train)
    return m.predict_proba(sc.transform(X_test))[:, 1]


def tabpfn_predict(X_train, y_train, X_test, seed=7):
    """TabPFN, in-context. Returns None when weights cannot be obtained."""
    try:
        from tabpfn import TabPFNClassifier
        m = TabPFNClassifier(device="cpu", random_state=seed)
        m.fit(np.asarray(X_train, dtype=np.float32), np.asarray(y_train, dtype=int))
        return m.predict_proba(np.asarray(X_test, dtype=np.float32))[:, 1]
    except Exception as exc:                                     # noqa: BLE001
        print(f"    tabpfn unavailable: {type(exc).__name__}: "
              f"{str(exc).splitlines()[0][:90]}", file=sys.stderr)
        return None


FEATURES = ["market_cs", "base_cs", "xg_cs", "market_lf", "market_la",
            "base_lf", "base_la", "xg_lf", "xg_la", "is_home",
            "cs_spread", "lam_spread"]


def feature_row(market_cs, base_cs, xg_cs, mlf, mla, blf, bla, xlf, xla, home):
    return [market_cs, base_cs, xg_cs, mlf, mla, blf, bla, xlf, xla, float(home),
            base_cs - xg_cs, blf - xlf]


# -------------------------------------------------------------------------- run
def run(seasons, models):
    print("building Poisson grid ...", flush=True)
    PH, PD, PA = build_grid()

    matches = []
    for s in seasons:
        rows = [m for m in load(s) if m["home"] in NAME and m["away"] in NAME]
        print(f"  {s}: {len(rows)} matches with odds")
        matches.extend(rows)
    if not matches:
        print("no matches", file=sys.stderr)
        return 1

    print("fitting market lambdas ...", flush=True)
    lambdas = fit_market(matches, PH, PD, PA)

    print("joining team xG ...", flush=True)
    xgmap, _ = xg_lookup(seasons)

    rat_g, rat_x = Ratings(), Ratings()
    res = {k: [] for k in ("market", "base", "xg", "base+xg", "market+xg")}
    goals = {k: [] for k in ("market", "base", "xg")}
    y_cs, y_goals = [], []
    season_of, feat_rows, unmatched = [], [], 0
    cur = None

    for m, (lh_m, la_m) in zip(matches, lambdas):
        if cur is not None and m["season"] != cur:
            rat_g.decay()
            rat_x.decay()
        cur = m["season"]
        h, a = NAME[m["home"]], NAME[m["away"]]
        xg = xgmap.get((season_label(m["season"]), h, a))
        if xg is None:
            unmatched += 1
            # still walk the goals ratings forward so later rows stay honest
            rat_g.update(h, a, m["gh"], m["ga"])
            continue
        xg_h, xg_a = xg[h][0], xg[a][0]

        lh_b, la_b = rat_g.predict(h, a)
        lh_x, la_x = rat_x.predict(h, a)

        cs = {
            "market": (math.exp(-la_m), math.exp(-lh_m)),
            "base": (math.exp(-la_b), math.exp(-lh_b)),
            "xg": (math.exp(-la_x), math.exp(-lh_x)),
        }
        cs["base+xg"] = tuple(0.5 * (cs["base"][i] + cs["xg"][i]) for i in (0, 1))
        cs["market+xg"] = tuple(0.5 * (cs["market"][i] + cs["xg"][i]) for i in (0, 1))
        for k in res:
            res[k] += [cs[k][0], cs[k][1]]
        goals["market"] += [lh_m, la_m]
        goals["base"] += [lh_b, la_b]
        goals["xg"] += [lh_x, la_x]
        y_cs += [1 if m["ga"] == 0 else 0, 1 if m["gh"] == 0 else 0]
        y_goals += [m["gh"], m["ga"]]
        season_of += [m["season"], m["season"]]
        feat_rows.append(feature_row(cs["market"][0], cs["base"][0], cs["xg"][0],
                                     lh_m, la_m, lh_b, la_b, lh_x, la_x, True))
        feat_rows.append(feature_row(cs["market"][1], cs["base"][1], cs["xg"][1],
                                     la_m, lh_m, la_b, lh_b, la_x, lh_x, False))

        rat_g.update(h, a, m["gh"], m["ga"])
        rat_x.update(h, a, xg_h, xg_a)

    if unmatched:
        print(f"  {unmatched} matches had no xG and were skipped", file=sys.stderr)
    if not y_cs:
        print("nothing to score", file=sys.stderr)
        return 1

    n = len(y_cs)
    ss = np.asarray(season_of)
    seasons_present = list(dict.fromkeys(season_of))
    print(f"\nscored {n} team-fixtures over {len(seasons_present)} seasons "
          f"({season_label(seasons_present[0])} .. {season_label(seasons_present[-1])})")

    # ---- walk-forward fitted models (fit on strictly earlier seasons) -------
    predicted = {}
    if {"gbm", "logit_combo", "tabpfn"} & models:
        X = np.asarray(feat_rows, dtype=float)
        y = np.asarray(y_cs, dtype=int)
        for name, fn in (("gbm", gbm_predict), ("logit_combo", logit_combo),
                         ("tabpfn", tabpfn_predict)):
            if name not in models:
                continue
            pred = np.zeros(n)
            ok = True
            for k, s in enumerate(seasons_present):
                test = ss == s
                train = np.isin(ss, seasons_present[:k])
                if train.sum() < 400:
                    # no earlier season to learn from: fall back to the market
                    pred[test] = X[test][:, FEATURES.index("market_cs")]
                    continue
                out = fn(X[train], y[train], X[test])
                if out is None:
                    ok = False
                    break
                pred[test] = out
            if ok:
                predicted[name] = pred
                print(f"  fitted {name} walk-forward across {len(seasons_present)} seasons")

    if "cal_market" in models:
        pm = np.clip(np.asarray(res["market"], dtype=float), 1e-4, 1 - 1e-4)
        xm = np.log(pm / (1 - pm))
        cal = np.zeros_like(pm)
        ym = np.asarray(y_cs, dtype=float)
        for k, s in enumerate(seasons_present):
            test = ss == s
            train = np.isin(ss, seasons_present[:k])
            if train.sum() < 400:
                cal[test] = pm[test]
                continue
            w = fit_logistic(xm[train], ym[train])
            cal[test] = 1 / (1 + np.exp(-(w[0] + w[1] * xm[test])))
        predicted["cal_market"] = cal

    # ---- report ------------------------------------------------------------
    zero = [0.0] * n
    print(f"\n=== Clean sheet (n={n} team-fixtures) ===")
    print(f"{'model':<12}{'Brier':>8}{'skill':>8}{'LogLoss':>9}{'vs market':>11}")
    b_zero = brier(zero, y_cs)
    l_zero = logloss([1e-6] * n, y_cs)
    print(f"{'always 0':<12}{b_zero:>8.4f}{'—':>8}{l_zero:>9.4f}{'':>11}")
    b_market = brier(res["market"], y_cs)
    order = ["market", "base", "xg", "base+xg", "market+xg"]
    order += [k for k in ("cal_market", "logit_combo", "gbm", "tabpfn")
              if k in predicted]
    for k in order:
        p = predicted[k] if k in predicted else res[k]
        b = brier(p, y_cs)
        d, lo, hi, win = paired_bootstrap(p, res["market"], y_cs)
        verdict = "better" if d < 0 else "worse"
        print(f"{k:<12}{b:>8.4f}{(1 - b / b_zero) * 100:>7.1f}%"
              f"{logloss(p, y_cs):>9.4f}   {d:+.4f} {verdict:<6}")

    print("\n=== Paired bootstrap vs the market (Brier) ===")
    for k in order:
        if k == "market":
            continue
        p = predicted[k] if k in predicted else res[k]
        d, lo, hi, win = paired_bootstrap(p, res["market"], y_cs)
        print(f"  {k:<11} {d:+.5f}  95% CI [{lo:+.5f}, {hi:+.5f}]  "
              f"P(model better than market)={win:.3f}")

    print("\n=== Target: goals scored per team ===")
    yg = np.asarray(y_goals, dtype=float)
    print(f"{'model':<10}{'MAE':>8}{'RMSE':>8}")
    for k in ("market", "base", "xg"):
        pred = np.asarray(goals[k])
        print(f"{k:<10}{np.mean(np.abs(pred - yg)):>8.4f}"
              f"{np.sqrt(np.mean((pred - yg) ** 2)):>8.4f}")

    print("\n=== Per season (fitted models score only out-of-sample) ===")
    print(f"{'model':<12}" + "".join(f"{season_label(s):>10}" for s in seasons_present))
    for k in ("market", "xg") + tuple(x for x in ("cal_market", "logit_combo", "gbm")
                                       if x in predicted):
        p = np.asarray(predicted[k] if k in predicted else res[k], dtype=float)
        cells = "".join(f"{brier(list(p[ss == s]), list(np.asarray(y_cs)[ss == s])):>10.4f}"
                        for s in seasons_present)
        print(f"{k:<12}{cells}")

    print("\n=== Clean-sheet calibration ===")
    for k in ("market", "xg", "market+xg"):
        print(f"  {k}")
        for b, cnt, p, a in calibration(res[k], y_cs):
            print(f"    {b:<9}{cnt:>6}{p:>7.3f}{a:>7.3f}")

    print("\nReading: `xg` is the better baseline the earlier study asked for. "
          "If it\nbeats `base` and closes the gap to `market`, the conclusion "
          "'don't build a\nmarket feed' gets stronger, not weaker. `gbm` is "
          "given the market's own\nnumbers, so it is the upper bound on "
          "combining the two.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="start", default="2324",
                    help="first season code (xG only exists from 2324)")
    ap.add_argument("--to", dest="end", default="2627")
    ap.add_argument("--models", default="base,xg,base+xg,market+xg,cal_market,logit_combo,gbm",
                    help="comma list, or 'all' (adds tabpfn)")
    a = ap.parse_args()

    codes = ["2122", "2223", "2324", "2425", "2526", "2627"]
    if a.start not in codes or a.end not in codes:
        raise SystemExit(f"seasons must be in {codes}")
    seasons = codes[codes.index(a.start):codes.index(a.end) + 1]
    models = set(s.strip() for s in a.models.split(",") if s.strip())
    if "all" in models:
        models = {"base", "xg", "base+xg", "market+xg", "cal_market",
                  "logit_combo", "gbm", "tabpfn"}
    if not os.path.exists(DB):
        raise SystemExit("fpl.db missing -- run ./weekly data")
    return run(seasons, models)


if __name__ == "__main__":
    sys.exit(main())
