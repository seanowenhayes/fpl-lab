# Should we use prediction markets for FPL decisions?

Tested, not assumed. `research/odds_vs_fdr.py` reproduces everything below.

**Data** football-data.co.uk closing 1X2 odds, Premier League, 2021/22–2025/26
= 1,900 matches, 3,800 team-fixtures. Real data, no synthetic seasons.

**Question** Does the market price of a match beat a plain form-based ratings
model (the thing FPL's FDR is a crude stand-in for) at predicting the outcomes
FPL pays for — clean sheets and team goals?

**Models**

| | |
|---|---|
| `market` | de-vig closing 1X2 → independent-Poisson fit of (λ_home, λ_away) → P(CS) = exp(−λ_opponent) |
| `base` | Maher-style expanding attack/defence ratings, shrinkage k=4, 0.5 season decay, walk-forward |
| `blend` | 50/50 average |

## Results — clean sheet

| model | Brier | skill vs guess-0 | LogLoss |
|---|---|---|---|
| always 0 | 0.2495 | — | 3.4466 |
| **market** | **0.1762** | **29.4%** | **0.5300** |
| base | 0.1785 | 28.4% | 0.5363 |
| blend | 0.1760 | 29.5% | 0.5295 |

Paired bootstrap over 3,800 fixtures: Brier(market) − Brier(base) = **−0.00232**,
95% CI [−0.00442, −0.00016], market better in 98.5% of resamples.

So the market genuinely wins — by **1.3%**, not by an order of magnitude.

## Goals scored

MAE 0.911 (market) vs 0.945 (baseline) — 3.6% better. Same picture.

## The two findings that actually matter

**1. `blend` ≈ `market`.** Adding your own ratings on top of the market adds
nothing. The market already contains essentially all the fixture information a
goals-based ratings model has. Anything you build from results/xG is
re-deriving the same signal from a worse source.

**2. The raw market is miscalibrated exactly where FPL players care.**

| predicted CS | actual CS |
|---|---|
| 0.345 | 0.272 |
| 0.444 | 0.412 |
| 0.539 | 0.445 |

Independent Poisson, no Dixon-Coles low-score correction and no re-normalisation.
It **over**-predicts clean sheets by ~7pp in exactly the case you'd act on it:
a defender facing a weak team. A naive "market says 54% clean sheet, buy him"
pipeline would systematically over-buy defenders in lopsided fixtures.

A walk-forward logistic recalibration (fit on past seasons only) fixes it:
Brier 0.1740, and the gap over the baseline widens to −0.00454
(CI [−0.00635, −0.00272]).

## Verdict

Use markets as a **recalibrated tiebreaker on fixture targeting and captaincy**,
not as a projection engine. But the honest reading of the 1.3–2.5% is that the
edge is small enough that building a market feed is probably worth less than
spending the same effort improving the ratings model (add xG, split home/away,
Dixon-Coles) — which recovers the same information for free.

Do **not** build: player-prop caches, live price polling, per-player market
implied points. The information isn't there.

Worth keeping: the team-level P(CS)/team-goals conversion, once recalibrated,
as an input alongside your own model. And the chaos-narrative screen
(Polymarket lists Man City points-deduction/punishment markets), which is a
different job — risk management, not projection.

## Caveat

The baseline here is deliberately crude. A better baseline would shrink the
market's advantage further, strengthening the "don't build it" conclusion. The
reverse would only happen if the market beat a well-specified xG model, which
this test does not show.

---

# Are the player projections any good?

Tested the same way as the market question, not assumed. `research/backtest.py`
replays every finished gameweek using only information available before its
deadline, then scores the projection against actual points.

**Data** `fpl.db` player rows and fixtures, 2026/27 GW4-7 = 1,650\*
player-gameweeks (only gameweeks with 3+ prior weeks of history).

| model | RMSE | MAE | Spearman | Spearman (players who featured) |
|---|---|---|---|---|
| projection | **2.76** | **1.82** | 0.469 | 0.305 |
| last-3 average | 2.92 | 1.94 | **0.483** | 0.299 |
| points per game | 2.87 | 1.95 | 0.459 | 0.303 |

Paired bootstrap over players, absolute error: projection − last-3 =
**−0.118**, 95% CI [−0.166, −0.070], model better in 100% of resamples. So the
projection is the better point estimate, while the naive last-3 average ranks
marginally better on rank correlation. They are close enough that the honest
conclusion is: **the fixture/ratings layer adds calibration, not ranking skill,
at four gameweeks of history.**

## What the backtest changed

Three findings, all acted on:

1. **Expected minutes were shrunk toward 72** (a starter's number) for every
   player, so a substitute averaging 20 minutes was projected at ~50. The
   projection over-predicted the field badly (mean 2.73 vs actual 1.33) and
   *lost* to a naive last-3 average. Prior moved to 24, chosen by sweeping it
   on the replay (MAE 2.32 → 1.79).
2. **Recent form was ignored.** Blending the model 50/50 with FPL's own
   last-five-gameweek `form` improved RMSE (2.84 → 2.76) and rank correlation
   (0.443 → 0.469) over the model alone.
3. **Captaincy is the weakest link.** The top-projection player averaged 3.50
   points against a field average of 2.17 (+1.33/wk, 68th percentile) -- real
   but small. Hauls are dominated by variance, so a captain pick that only
   maximises the mean leaves points on the table; weighing ownership and a
   ceiling (P(haul)) is the obvious next improvement.

## Where the form blend is not evidence-based

Blending in last-five-gameweek `form` improved pooled RMSE (2.84 -> 2.76) and
rank correlation (0.443 -> 0.469), but on the decisions that matter the
evidence is flat: the ten highest projections averaged 5.15 actual points with
no form term versus 4.88 at weight 0.5 (and 4.47 at 0.25) -- a 40-player sample,
i.e. noise either way. Captain points moved 3.25 -> 3.50 on four gameweeks.

So form is exposed rather than trusted: `--form-blend` sets the weight, and
every transfer recommendation prints what the same move is worth with the form
term switched off. A move whose gain disappears without form is not a move.

## Chip structure

Every one of the 38 gameweeks has exactly 10 fixtures in this data, so there are
no blank or double gameweeks to plan around. Triple Captain and Free Hit are
therefore pure fixture/ceiling plays:

* TC: best week is worth ~7.3 pts against a ~5.7 floor -- timing is worth ~1.6
  points, i.e. pick the best premium fixture, do not wait for a peak.
* FH: worth ~18-21 pts in any week once a Free Hit is forced to buy a legal
  15-man squad (pricing a free-floating XI overstated it by ~4 pts). Timing is
  worth ~3 points.

## Caveat

Four gameweeks is a small sample, and availability (injury/news) cannot be
reconstructed from the archive, so the replay assumes everyone is fit. Treat
this as a regression test and a way to see a change's direction, not as a
precise estimate of edge. Re-run it after every rules or data change:

    ./weekly data && ./weekly backtest
