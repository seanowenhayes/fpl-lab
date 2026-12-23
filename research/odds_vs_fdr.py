#!/usr/bin/env python3
"""Does the betting/prediction market beat a form-based ratings baseline at the
thing FPL actually pays for: clean sheets and team goals?

This is the kill-switch test for the "use prediction markets for FPL" idea.

Data   football-data.co.uk closing 1X2 + over/under 2.5 odds, E0 (Premier League)
Target clean sheet achieved (1/0) per team-fixture, plus goals scored

Model A ("market")   de-vigged 1X2 -> independent Poisson fit -> P(CS)=exp(-lambda)
Model B ("baseline") Maher-style expanding attack/defence ratings (what FDR stands in for)
Model C ("blend")    average of the two

Usage:
    python3 research/odds_vs_fdr.py                 # 2021/22-2025/26
    python3 research/odds_vs_fdr.py --holdout       # also score 2026/27 if present

Stdlib + numpy. CSVs cached in research/cache/.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import sys
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
BASE = "https://www.football-data.co.uk/mmz4281"
UA = "Mozilla/5.0 (compatible; fpl-research/1.0)"

SEASONS = ["2122", "2223", "2324", "2425", "2526"]
HOLDOUT = ["2627"]

MAXG = 12          # Poisson truncation
GRID = np.arange(0.15, 4.05, 0.05)


# --------------------------------------------------------------------------- data
def season_csv(code: str) -> str:
    os.makedirs(CACHE, exist_ok=True)
    fp = os.path.join(CACHE, f"{code}_E0.csv")
    if not os.path.exists(fp) or os.path.getsize(fp) < 1000:
        req = urllib.request.Request(f"{BASE}/{code}/E0.csv", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r, open(fp, "wb") as fh:
            fh.write(r.read())
    return fp


def num(row, *names):
    for n in names:
        v = row.get(n)
        if v not in (None, ""):
            try:
                return float(v)
            except ValueError:
                continue
    return None


def load(code):
    """Yield dicts with teams, goals and closing odds (falls back to opening)."""
    out = []
    with open(season_csv(code), newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            gh, ga = num(row, "FTHG"), num(row, "FTAG")
            if gh is None or ga is None:
                continue
            oh = num(row, "AvgCH", "B365CH", "AvgH", "B365H")
            od = num(row, "AvgCD", "B365CD", "AvgD", "B365D")
            oa = num(row, "AvgCA", "B365CA", "AvgA", "B365A")
            if not (oh and od and oa and oh > 1 and od > 1 and oa > 1):
                continue
            out.append({
                "season": code, "home": row["HomeTeam"], "away": row["AwayTeam"],
                "gh": int(gh), "ga": int(ga),
                "oh": oh, "od": od, "oa": oa,
            })
    return out


# ------------------------------------------------------------------------ market
def devig(oh, od, oa):
    """Multiplicative de-vig of 1X2."""
    inv = np.array([1.0 / oh, 1.0 / od, 1.0 / oa])
    return inv / inv.sum()


def build_grid():
    """Precompute p_home/p_draw/p_away for every (lambda_h, lambda_a) on the grid."""
    k = np.arange(MAXG + 1)
    lh = GRID[:, None]
    la = GRID[:, None]
    pmf_h = np.exp(-lh) * lh ** k / np.array([math.factorial(i) for i in k])   # (G, MAXG+1)
    pmf_a = np.exp(-la) * la ** k / np.array([math.factorial(i) for i in k])
    joint = pmf_h[:, None, :, None] * pmf_a[None, :, None, :]                  # (G,G,MAXG+1,MAXG+1)
    idx = np.arange(MAXG + 1)
    home_win = (idx[:, None] > idx[None, :])
    draw = (idx[:, None] == idx[None, :])
    ph = joint.sum(axis=(2, 3), where=home_win[None, None]).astype(np.float32)
    pd = joint.sum(axis=(2, 3), where=draw[None, None]).astype(np.float32)
    pa = joint.sum(axis=(2, 3), where=(idx[:, None] < idx[None, :])[None, None]).astype(np.float32)
    return ph, pd, pa


def fit_market(matches, PH, PD, PA):
    """Fit (lambda_h, lambda_a) per match by least squares against de-vigged 1X2."""
    probs = np.array([devig(m["oh"], m["od"], m["oa"]) for m in matches])
    out = []
    step = 400
    for i in range(0, len(matches), step):
        chunk = probs[i:i + step]
        cost = ((PH[None] - chunk[:, 0, None, None]) ** 2
                + (PD[None] - chunk[:, 1, None, None]) ** 2
                + (PA[None] - chunk[:, 2, None, None]) ** 2)
        flat = cost.reshape(len(chunk), -1).argmin(axis=1)
        for f in flat:
            gi, gj = divmod(int(f), len(GRID))
            out.append((float(GRID[gi]), float(GRID[gj])))
    return out


# ---------------------------------------------------------------------- baseline
DEFAULT_HALF_LIFE = None     # matches. None = expanding window (no within-season
                             # decay). Within-season decay is implemented,
                             # tested and *rejected as a default* -- see below.
                             #
                             # The motive was real: without decay a match in
                             # August counted exactly as much in May. With
                             # half_life=h every earlier match is down-weighted
                             # by 0.5**((gw_now-gw)/h), so memory saturates at
                             # ~1/(1-0.5**(1/h)) matches instead of growing all
                             # season (16 at h=11, 12 at h=8).
                             #
                             # It helps the player projection slightly and hurts
                             # team clean-sheet probability clearly. 174
                             # gameweeks / 84,839 player-gameweeks, five seasons,
                             # ratings k=4:
                             #
                             #   half_life      none    20    11     8     5
                             #   played MAE    1.955 1.952 1.950 1.949 1.948
                             #   rho           0.547 0.549 0.550 0.550 0.551
                             #   top-10 mean   4.460 4.51  4.50  4.467 4.49
                             #   captain       6.25  6.36  6.62  6.75  6.61
                             #
                             # at half_life 8: played MAE -0.0056, 95% CI
                             # [-0.0090, -0.0021] (gameweek-clustered), P=0.998.
                             #
                             # But the metric that decides anything -- which
                             # players the model actually tells you to own or
                             # captain -- does not move: top-10 mean gain +0.007,
                             # 95% CI [-0.105, +0.117], P=0.560. The captain gain
                             # is +0.500 with CI [+0.046, +0.983], P=0.984, i.e.
                             # it barely clears zero. So the average-error win
                             # sits in players that are never recommended, which
                             # is the pooled-MAE trap again.
                             #
                             # Against that, the same ratings fit also produces
                             # P(clean sheet), and there decay is clearly worse
                             # (research/xg_vs_market.py, 2,400 team-fixtures):
                             # xG ratings' Brier goes 0.1695 -> 0.1788 against a
                             # market at 0.1712, i.e. from 'competitive' (P=0.873)
                             # to significantly worse (P=0.001), and the
                             # well-calibrated 0.30-0.40 band where the market
                             # over-predicts is lost.
                             #
                             # One fit serves both targets and lambda_against is
                             # both the clean-sheet driver and the defender
                             # multiplier, so they cannot be decayed separately
                             # without incoherence. Net: not worth it. Use
                             # `Ratings(half_life=8)` or backtest_hist --half-life
                             # to reproduce; revisit only if k is re-tuned against
                             # both targets jointly.


class Ratings:
    """Attack/defence ratings with shrinkage, expiring at a half-life.

    ``half_life`` is in matches: before each update every accumulated count is
    multiplied by ``0.5 ** (1 / half_life)``, so a match ``half_life`` games ago
    carries half the weight of the last one. ``None`` disables it and gives the
    old expanding window, in which a match in August counted the same in May.

    Decay caps the effective sample at ``1 / (1 - f)`` matches -- about 16 at a
    half-life of 11 -- which is deliberate: it stops a side's rating resting on
    a run of form it no longer has. It also interacts with ``k``, because the
    shrinkage in :meth:`_rates` is expressed in units of decayed games.

    Season boundaries still call :meth:`decay` explicitly (halving the counts,
    which resets the effective sample to about one match), on the view that a
    promoted side is not the side that went down.
    """

    def __init__(self, k=4.0, half_life=DEFAULT_HALF_LIFE):
        self.k = k
        self.half_life = half_life
        self.teams = {}          # team -> [gf, ga, games]
        self.hg = 0.0            # total home goals
        self.ag = 0.0
        self.n = 0

    def decay(self, f=0.5):
        for v in self.teams.values():
            for i in range(3):
                v[i] *= f
        self.hg *= f
        self.ag *= f
        self.n *= f

    def _rates(self, team):
        gf, ga, g = self.teams.get(team, (0.0, 0.0, 0.0))
        lg = (self.hg + self.ag) / (2 * self.n) if self.n else 1.35
        att = (gf + self.k * lg) / (g + self.k) / lg
        dfn = (ga + self.k * lg) / (g + self.k) / lg
        return att, dfn, lg

    def strengths(self, team):
        """(attack, defence) against a league average of 1. Attack is goals
        scored, so higher is better; defence is conceded, so lower is better."""
        return self._rates(team)[:2]

    def predict(self, home, away):
        ah, dh, lg = self._rates(home)
        aa, da, _ = self._rates(away)
        # home advantage from observed home/away goal split, shrunk to 1.10
        boost = (self.hg / self.n) / (self.ag / self.n) if self.n > 8 and self.ag > 0 else 1.10
        boost = 1.0 + 0.5 * (boost - 1.0)
        lh = lg * ah * da * boost
        la = lg * aa * dh / boost
        return max(lh, 0.05), max(la, 0.05)

    def update(self, home, away, gh, ga):
        if self.half_life:
            # expire first, so the match just played carries full weight
            self.decay(0.5 ** (1.0 / self.half_life))
        for t, gf, ga_ in ((home, gh, ga), (away, ga, gh)):
            v = self.teams.setdefault(t, [0.0, 0.0, 0.0])
            v[0] += gf
            v[1] += ga_
            v[2] += 1
        self.hg += gh
        self.ag += ga
        self.n += 1


# ----------------------------------------------------------------------- metrics
def brier(p, y):
    return float(np.mean((np.asarray(p) - np.asarray(y)) ** 2))


def logloss(p, y):
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    y = np.asarray(y, dtype=float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def calibration(p, y, bins=10):
    p, y = np.asarray(p), np.asarray(y)
    rows = []
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        m = (p >= lo) & (p < hi) if i < bins - 1 else (p >= lo) & (p <= hi)
        if m.sum() >= 20:
            rows.append((f"{lo:.1f}-{hi:.1f}", int(m.sum()), p[m].mean(), y[m].mean()))
    return rows


def paired_bootstrap(pA, pB, y, iters=2000, seed=7):
    """95% CI for Brier(A) - Brier(B) on the same fixtures. Negative = A better."""
    rng = np.random.default_rng(seed)
    y = np.asarray(y, dtype=float)
    d = (np.asarray(pA) - y) ** 2 - (np.asarray(pB) - y) ** 2
    n = len(d)
    idx = rng.integers(0, n, size=(iters, n))
    boot = d[idx].mean(axis=1)
    return float(d.mean()), float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5)), \
        float((boot < 0).mean())


def fit_logistic(x, y, iters=60, l2=1e-6):
    """Tiny 2-parameter logistic fit (intercept + slope) by Newton steps."""
    X = np.column_stack([np.ones_like(x), x])
    w = np.zeros(2)
    for _ in range(iters):
        z = X @ w
        p = 1 / (1 + np.exp(-np.clip(z, -30, 30)))
        g = X.T @ (p - y) + l2 * w
        H = (X * (p * (1 - p))[:, None]).T @ X + l2 * np.eye(2)
        w -= np.linalg.solve(H, g)
    return w


# -------------------------------------------------------------------------- main
def run(seasons, holdout=False):
    print("building Poisson grid ...", flush=True)
    PH, PD, PA = build_grid()

    matches = []
    for s in seasons:
        rows = load(s)
        print(f"  {s}: {len(rows)} matches with odds")
        matches.extend(rows)

    print(f"fitting market lambdas for {len(matches)} matches ...", flush=True)
    lambdas = fit_market(matches, PH, PD, PA)

    # Walk forward: baseline ratings only ever see past matches.
    rat = Ratings()
    res = {"market": [], "base": [], "blend": []}
    goals = {"market": [], "base": []}
    y_cs, y_goals = [], []
    seasons_seen = []
    cur_season = None

    for m, (lh_m, la_m) in zip(matches, lambdas):
        if cur_season is not None and m["season"] != cur_season:
            rat.decay()
        cur_season = m["season"]
        seasons_seen += [m["season"], m["season"]]

        lh_b, la_b = rat.predict(m["home"], m["away"])

        cs_home_m, cs_away_m = math.exp(-la_m), math.exp(-lh_m)   # opponent blanks
        cs_home_b, cs_away_b = math.exp(-la_b), math.exp(-lh_b)

        res["market"] += [cs_home_m, cs_away_m]
        res["base"] += [cs_home_b, cs_away_b]
        res["blend"] += [0.5 * (cs_home_m + cs_home_b), 0.5 * (cs_away_m + cs_away_b)]

        y_cs += [1 if m["ga"] == 0 else 0, 1 if m["gh"] == 0 else 0]

        goals["market"] += [lh_m, la_m]
        goals["base"] += [lh_b, la_b]
        y_goals += [m["gh"], m["ga"]]

        rat.update(m["home"], m["away"], m["gh"], m["ga"])

    print("\n=== Target: clean sheet (n=%d team-fixtures) ===" % len(y_cs))
    base_rate = float(np.mean(y_cs))
    print(f"base rate {base_rate:.3f}\n")
    print(f"{'model':<8} {'Brier':>8} {'vs base':>9} {'LogLoss':>9} {'vs base':>9}")
    print(f"{'always0':<8} {brier([0.0]*len(y_cs), y_cs):>8.4f} {'':>9} "
          f"{logloss([1e-6]*len(y_cs), y_cs):>9.4f}")
    for k in ("market", "base", "blend"):
        print(f"{k:<8} {brier(res[k], y_cs):>8.4f} "
              f"{(1-brier(res[k],y_cs)/brier([0.0]*len(y_cs),y_cs))*100:>8.1f}% "
              f"{logloss(res[k], y_cs):>9.4f} "
              f"{(1-logloss(res[k],y_cs)/logloss([1e-6]*len(y_cs),y_cs))*100:>8.1f}%")

    print("\n=== Target: goals scored by a team ===")
    yg = np.array(y_goals, dtype=float)
    print(f"{'model':<8} {'MAE':>8} {'RMSE':>8}")
    for k in ("market", "base"):
        pred = np.array(goals[k])
        print(f"{k:<8} {np.mean(np.abs(pred-yg)):>8.4f} {np.sqrt(np.mean((pred-yg)**2)):>8.4f}")

    print("\n=== Market calibration on clean sheets ===")
    print(f"{'bin':<9} {'n':>6} {'pred':>7} {'actual':>7}")
    for b, n, p, a in calibration(res["market"], y_cs):
        print(f"{b:<9} {n:>6} {p:>7.3f} {a:>7.3f}")

    # ---- is the market-vs-baseline gap real? -------------------------------
    print("\n=== Paired bootstrap, Brier(market) - Brier(baseline) ===")
    d, lo, hi, pneg = paired_bootstrap(res["market"], res["base"], y_cs)
    print(f"  diff {d:+.5f}  95% CI [{lo:+.5f}, {hi:+.5f}]  P(market better)={pneg:.3f}")
    print(f"  per-fixture Brier improvement: {abs(d)/brier(res['base'], y_cs)*100:.2f}%")

    # ---- recalibrated market (walk-forward logistic, past seasons only) ----
    pm = np.asarray(res["market"], dtype=float)
    ym = np.asarray(y_cs, dtype=float)
    xm = np.log(np.clip(pm, 1e-4, 1 - 1e-4) / (1 - np.clip(pm, 1e-4, 1 - 1e-4)))
    cal = np.zeros_like(pm)
    ss = np.asarray(seasons_seen)
    for s in np.unique(ss):
        fit = ss < s
        if fit.sum() < 200:
            cal[ss == s] = pm[ss == s]
            continue
        w = fit_logistic(xm[fit], ym[fit])
        cal[ss == s] = 1 / (1 + np.exp(-(w[0] + w[1] * xm[ss == s])))
    print("\n=== Market after walk-forward logistic recalibration ===")
    print(f"  Brier {brier(cal, y_cs):.4f}  (raw market {brier(pm, y_cs):.4f}, "
          f"baseline {brier(res['base'], y_cs):.4f})")
    print(f"  LogLoss {logloss(cal, y_cs):.4f}")
    d2, lo2, hi2, _ = paired_bootstrap(cal, res["base"], y_cs)
    print(f"  recalibrated vs baseline: diff {d2:+.5f} CI [{lo2:+.5f}, {hi2:+.5f}]")

    if holdout:
        print("\n=== Holdout 2026/27 ===")
        try:
            rows = load(HOLDOUT[0])
        except Exception as exc:                                # noqa: BLE001
            print(f"  unavailable: {exc}")
            return
        if not rows:
            print("  no rows")
            return
        hl = fit_market(rows, PH, PD, PA)
        pm, pb, yy = [], [], []
        for m, (lh_m, la_m) in zip(rows, hl):
            pm += [math.exp(-la_m), math.exp(-lh_m)]
            pb += [math.exp(-la_m) * 1.0, math.exp(-lh_m)]
            yy += [1 if m["ga"] == 0 else 0, 1 if m["gh"] == 0 else 0]
        print(f"  n={len(yy)}  market Brier {brier(pm, yy):.4f}  base-rate "
              f"{brier([0.0]*len(yy), yy):.4f}  actual CS rate {np.mean(yy):.3f}")
        print("  (baseline ratings need history; market-only check)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args()
    run(SEASONS, holdout=a.holdout)


if __name__ == "__main__":
    main()
