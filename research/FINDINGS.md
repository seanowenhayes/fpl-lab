> **Read this first.** Every decision-replay number written before 2026-12-23 is
> wrong: the replay could make illegal transfers and counted one match of each
> double gameweek. The corrected figures, and the claims they withdraw, are in
> the last section, "The replay, corrected". Earlier sections are kept as the
> record of what was believed.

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

> That last sentence was testable, and it has now been tested — see
> **"Does an xG baseline shrink the market's edge?"** below
> (`research/xg_vs_market.py`). Short version: the edge was sample-dependent,
> xG closes it, and xG costs nothing because it can be derived from data we
> already hold.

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

# Does an xG baseline shrink the market's edge?

`research/xg_vs_market.py` reproduces everything below. This is the follow-up
the section above asked for: the baseline is now fitted on **expected goals**
instead of actual goals, which was the specified improvement.

**Data** team xG per fixture for 2023/24–2026/27 from `v_team_xg`, aggregated
from `player_gw_hist` — so no new data source, and no market feed. 2,400
team-fixtures. (xG cannot be used earlier: the archive ships the columns in
2022/23 but leaves them at zero until gameweek 16, and 2021/22 predates xG.)

**Models** all walk-forward: ratings from past matches only, fitted models from
past seasons only.

## Results — clean sheet (Brier, lower is better)

| model | Brier | skill vs guess-0 | LogLoss | vs market |
|---|---|---|---|---|
| always 0 | 0.2338 | — | 3.2294 | |
| market | 0.1712 | 26.8% | 0.5189 | — |
| base (goals) | 0.1713 | 26.7% | 0.5200 | +0.0001 |
| **xg** | **0.1695** | **27.5%** | **0.5162** | **−0.0017** |
| base+xg | 0.1697 | 27.4% | 0.5164 | −0.0015 |
| **market+xg** | **0.1687** | **27.8%** | **0.5134** | **−0.0025** |
| cal_market | 0.1698 | 27.4% | 0.5157 | −0.0014 |
| logit_combo | 0.1706 | 27.0% | 0.5178 | −0.0006 |
| gbm | 0.1707 | 27.0% | 0.5179 | −0.0005 |

Paired bootstrap vs the market:

| model | Brier diff | 95% CI | P(better than market) |
|---|---|---|---|
| xg | −0.00173 | [−0.00452, +0.00136] | 0.873 |
| market+xg | −0.00250 | [−0.00389, −0.00096] | **0.999** |
| logit_combo | −0.00061 | [−0.00284, +0.00175] | 0.683 |
| gbm | −0.00051 | [−0.00293, +0.00208] | 0.641 |

## Three findings

**1. The original 1.3% market edge was sample-dependent.** On this sample the
goals-based baseline is level with the market (0.1713 vs 0.1712, P=0.501),
where it was 1.3% behind on the 2021/22–2025/26 sample. The market's advantage
over a plain ratings model is not a stable quantity worth engineering around.

**2. The xG baseline is better on clean sheets, and still worse on goals.**
Brier improves in **all four seasons** (0.1558/0.1706/0.1794/0.1863 vs
0.1572/0.1732/0.1798/0.1928), though not significantly pooled (P=0.873). On
goals scored it is still behind the market: MAE 0.9336 vs 0.9076 (base 0.9490).
So "xG beats the market" is not a general claim — it is specific to the
clean-sheet target, which is what FPL pays defenders for.

**3. The gain is recalibration, not new information.** This is the part that
matters. `market+xg` beats the market with P=0.999 — but `logit_combo` and
`gbm`, given the same inputs *and* allowed to learn any combination, do **not**
(P=0.683, P=0.641). A 50/50 average of two roughly-equal predictors is a
shrinkage toward the middle, i.e. a recalibration; and `cal_market` recovers
nearly the same gain on its own (0.1698). xG is not telling us anything the
market does not know.

## Where it does earn its place: calibration in the actionable band

| predicted CS | market actual | xg actual | market+xg actual |
|---|---|---|---|
| 0.20–0.30 | 0.202 | 0.238 | 0.230 |
| **0.30–0.40** | **0.268** | **0.345** | 0.305 |
| 0.40–0.50 | 0.394 | 0.426 | 0.413 |

This is the same defect the first study found — the market over-predicts clean
sheets by ~7pp in exactly the band you would act on — and the xG model, with no
recalibration step at all, is essentially unbiased there (0.340 predicted →
0.345 actual). That is the practical result: **xG is a free, well-calibrated
clean-sheet prior in the range that decides defender picks**, available from
data already in `fpl.db`.

## Verdict

Don't build a market feed. Do use `v_team_xg` as the clean-sheet prior and as a
calibration anchor when fixture-targeting defenders — it is derived from
`player_gw_hist`, needs no network beyond the archive, and is better calibrated
than the market precisely where it matters. A GBM and a TabPFN given the same
inputs both failed to beat the market, so there is no evidence the relationship
is more complex than that.

Caveat: eight models were compared, so treat any single 95% interval with
suspicion. `market+xg` at P=0.999 survives a Bonferroni correction over all
eight (0.008); `xg` alone at P=0.873 does not, and is supported instead by
agreeing in direction across four independent seasons.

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

> **Superseded.** Five seasons of match-level history now exist
> (`research/ingest_history.py` -> `player_gw_hist`), and
> `research/backtest_hist.py` replays 174 gameweeks / 84,839 player-gameweeks
> instead of four. On that sample the form blend is unambiguously real -- see
> the next section. The paragraph above is kept because it is the reading that
> four gameweeks supported, and it is wrong.

## Five seasons instead of four gameweeks

`research/backtest_hist.py` replays `player_gw_hist` walk-forward across
2021/22-2025/26: 174 gameweeks, 84,839 player-gameweeks. Same leak-free rule as
the live backtest -- for target gameweek t the model sees player rows and
finished fixtures with `gw < t` only -- and the same `project_with` code, so it
scores the model that ships.

model | RMSE | MAE | Spearman | Spearman (played) |
|---|---|---|---|---|
| projection | **2.44** | **1.50** | **0.547** | **0.301** |
| last-3 average | 2.67 | 1.61 | 0.544 | 0.264 |
| points per game | 2.51 | 1.60 | 0.480 | 0.294 |

Paired bootstrap on per-player absolute error: the projection beats the last-3
average by 0.103 MAE, 95% CI [0.095, 0.111], model better in 100% of 2,000
resamples. The live backtest's 0.118 on four gameweeks was, it turns out, close
to right.

### The three constants, re-derived

The grid was `SHRINK_K` 0.5-30 x `MIN_PRIOR` 2-46 x `FORM_BLEND` 0-0.6
(1,092 combinations). `--sweep` reproduces it.

**`FORM_BLEND`: 0.5 -> 0.3, and blending at all is now evidence-based.**

blend | MAE | MAE (played) | rho | top-10 mean | captain |
|---|---|---|---|---|---|
| 0.0 | 1.522 | 1.961 | 0.504 | 4.34 | 5.84 |
| 0.2 | 1.506 | 1.949 | 0.539 | 4.45 | 5.95 |
| **0.3** | **1.505** | 1.955 | 0.547 | **4.46** | **6.25** |
| 0.5 | 1.513 | 1.986 | **0.553** | 4.41 | 6.10 |
| 0.6 | 1.522 | 2.010 | 0.552 | 4.42 | 6.32 |

0.3 beats 0.5 on played-only MAE by 0.031, 95% CI [0.028, 0.034], P=1.000, and
beats turning form off *at all* by 0.006, CI [0.002, 0.009], P=0.998. The old
"noise either way" reading was a 40-player sample. Only rank correlation still
prefers 0.5 (0.553 vs 0.547), which is why 0.3-0.4 is a plateau, not a peak.

**`SHRINK_K`: left at 3.0.** Pooled MAE drifts from 1.448 at k=0.5 to 1.438 at
k=30 -- a 0.010 range over a 60x change in the constant. Rank correlation moves
0.529 -> 0.535, top-10 does not move at all (4.44-4.51, non-monotonic). The
grid edge is a boundary, not an optimum; chasing it would be fitting noise.

**`MIN_PRIOR`: left at 24.0, and the sweep explains why it looks wrong.**
Pooled MAE falls monotonically all the way to `MIN_PRIOR = 2`, which is a trap:
the target is zero-inflated (most player-gameweeks are 0 because the player did
not play), so pooled MAE rewards projecting everyone *lower*. Played-only MAE is
flat from 21 to 30 (1.935-1.936) and rises below 18 (1.946 at 10, 1.958 at 2).
The current 24 is the played-only optimum. Any future sweep should use the
played-only metric, or it will keep walking into that trap.

### Feeding xG into the ratings

The team ratings were fitted on **actual goals**. They are now fitted on **team
xG**, summed from the individual player xG in `player_gw` (current season) or
`player_gw_hist` (past seasons) — see `projection.team_xg_by_fixture` (then `fernandes_2for1`).
Fixtures with no xG fall back to goals, so a partially covered season still
walks forward, and a double gameweek is skipped rather than given the doubled
total, because `/event/{gw}/live/` aggregates the two matches into one row.

`research/backtest_hist.py --sweep-xg` sweeps how much xG to use. Measured on
105 gameweeks (2023/24–2025/26, the xG seasons), 30,529 played player-gameweeks:

xg_weight | played MAE | rho | rho(played) | top-10 mean | captain | uplift
---|---|---|---|---|---|---
0.00 (goals) | 1.927 | 0.549 | 0.315 | 4.41 | 6.07 | +4.37
0.50 | 1.924 | 0.550 | 0.317 | 4.53 | 6.15 | +4.46
**1.00 (xG)** | **1.922** | **0.551** | **0.318** | **4.57** | **6.46** | **+4.76**

Monotone in every column, and the decision metrics are the ones that move most.
Paired bootstrap, xG vs goals:

| metric | diff | 95% CI | P(xG better) |
|---|---|---|---|
| played-only MAE (per player) | −0.0053 | [−0.0069, −0.0037] | 1.000 |
| pooled MAE (per player) | −0.0029 | [−0.0040, −0.0019] | 1.000 |
| top-10 mean actual (per gameweek) | +0.154 | [+0.056, +0.257] | 0.999 |
| captain points (per gameweek) | +0.39 | [+0.000, +0.895] | 0.971 |

The error improvement is tiny but measured on 30,529 rows, so it is precise. The
result worth acting on is **top-10 mean actual +0.154** — the players the model
actually tells you to buy or captain get better, which is the point.

Two honest caveats. First, the captain interval starts at +0.000: it is not
cleanly separated from zero. Second, the current season's own replay (7
gameweeks) agrees on error and ranking — pooled MAE 1.721 → 1.710, P=1.000 — but
shows top-10 **worse** (4.46 → 4.16). Seven gameweeks cannot resolve a 0.15-point
difference; that is the whole reason `backtest_hist.py` exists. Trust the 105.

### What did not change

Captaincy is still the weakest link. The top-projection player averaged 6.25
points against a 1.65 field average (+4.58/wk). That looks better than the
four-gameweek reading (+1.33) mostly because this replay assumes everyone is
fit, so captain picks are not being silently benched. The structural point
stands: the model maximises a mean while hauls are variance, so `P(haul)` is
still the obvious next improvement.

### The form blend is in the wrong units, and that is the right units

The blend is

    pts = (1−b) · rate·mult · exp_min/90 + b · form

which mixes a minutes-scaled number with a per-*game* one. Read literally it is
a units error, so it was fixed: put the blend in rate space,

    rate = (1−b) · rate·mult + b · (form·90/observed_minutes)
    pts  = rate · exp_min/90

so minutes are applied exactly once. `observed_minutes` comes from the last-five
window the points were actually earned in. When the observed minutes equal the
expected minutes this is *algebraically identical* to the old formula — it only
differs for players whose role has changed, which is precisely the case the form
blend was added to handle.

It is worse. 105 gameweeks, four xG seasons, blending both ways at every weight:

blend | played MAE (points) | played MAE (per-90) | rho (points) | rho (per-90) | top-10 (points) | top-10 (per-90)
---|---|---|---|---|---|---
0.0 | 1.917 | 1.917 | 0.505 | 0.505 | 4.50 | 4.50
0.1 | 1.911 | **1.915** | 0.526 | 0.512 | 4.50 | 4.51
0.3 | **1.922** | 1.919 | **0.551** | 0.519 | **4.57** | 4.44
0.5 | 1.959 | 1.932 | 0.560 | 0.491 | 4.46 | 4.41

Played-only MAE cannot tell the two apart (flat within 0.004 at its optimum).
Rank correlation and top-10 mean actual both prefer the points blend, and no
blend weight rescues the per-90 version. The reason is measurable: recent
points-per-90 is **5.16** for players averaging under 45 min/GW against **3.55**
for 75+, so rescaling by observed minutes inflates the rate of exactly the
players whose role is in flux — a substitute is fresher, faces weaker
opposition, and his per-90 is computed from a handful of minutes.

So the coupling stays: `form` is blended as points per *expected* game. The
practical reading is not "units don't matter" but that **per-90 is the wrong
rate statistic when the population has heterogeneous roles**. `FORM_BLEND`
stays 0.3 and 0.3–0.4 remains a plateau; a test
(`test_form_is_blended_per_expected_game_not_per_observed_90`) pins the units so
this cannot be "fixed" again without re-running the backtest.

### Rating decay: the fixture term cannot be improved without breaking clean sheets

The ratings were an **expanding** window: `Ratings.decay()` was only called at
season boundaries, so a match in August carried exactly the same weight in May.
For a model whose job is "what happens next gameweek" that is a specification
error, and it is worst in the weeks where decisions are actually made.

The fix is a half-life in matches: before each update, every accumulated count
is multiplied by `0.5**(1/half_life)`, which caps memory at
`1/(1 - 0.5**(1/h))` matches instead of letting it grow all season — 16 matches
at a half-life of 11, 12 at 8, 4.8 at 3. 174 gameweeks, five seasons, 84,839
player-gameweeks, ratings `k=4`:

half-life | none | 20 | 11 | 8 | 5 | 3
---|---|---|---|---|---|---
played MAE | 1.955 | 1.952 | 1.950 | 1.949 | 1.948 | 1.947
rho | 0.547 | 0.549 | 0.550 | 0.550 | 0.551 | 0.552
top-10 mean actual | 4.460 | 4.51 | 4.50 | 4.47 | 4.49 | 4.50
captain points | 6.25 | 6.36 | 6.62 | 6.75 | 6.61 | 6.55

Every column improves on error and rank. At half-life 8 played MAE improves by
0.0056, gameweek-clustered 95% CI [0.0021, 0.0090], P=0.998 — the same order as
every other real effect in this project.

It does not survive the decision test. Top-10 mean actual — the players the model
actually tells you to own — moves by **+0.007, 95% CI [−0.105, +0.117],
P=0.560**. Captain points move +0.500 but with CI [+0.046, +0.983], P=0.984,
which barely clears zero on 174 captains. So the gain is spread across players
who are never recommended: the pooled-MAE trap in a new costume.

Meanwhile the same fit also produces P(clean sheet), and there decay is clearly
harmful. `research/xg_vs_market.py` on 2,400 team-fixtures, with decay on:

model | Brier | vs market | before decay
---|---|---|---
market | 0.1712 | — | 0.1712
base (goals) | 0.1811 | +0.0099, P=0.000 worse | level, P=0.501
xg | 0.1788 | +0.0076, P=0.001 worse | 0.1695, P=0.873
market+xg | 0.1712 | −0.0001, P=0.517 | 0.1687, P=0.999
cal_market | 0.1698 | −0.0014, P=0.907 | unchanged

The xG baseline goes from "statistically competitive with the betting market" to
clearly worse, and its calibration in the actionable 0.30–0.40 band — the one
place it beat the market — is lost (0.329 predicted against 0.264 actual). Goals
MAE for xG also degrades, 0.9336 → 0.9889 against a market at 0.9076.

So the two targets want opposite memory: clean-sheet probability is a *level*
that benefits from a long average, while player points benefit from tracking
recent form. They cannot be separated here, because `lambda_against` is both the
clean-sheet driver and the defender multiplier. One fit, two consumers, no way
to give each what it wants.

**Verdict: implemented, tested, not enabled.** `DEFAULT_HALF_LIFE = None`; use
`Ratings(half_life=8)` or `backtest_hist.py --sweep-half-life` to reproduce.
This also means the xG-vs-market numbers above are conditional on an expanding
rating window — that is the window the shipped model uses, so they stand, but
the window is part of the result, not a detail.

Two process notes worth keeping. First, the sweep initially reported four
identical columns across `k` = 1, 2, 4, 16: `_RAW_CACHE` keyed on the case but
not on the ratings parameters, so each `k` reused the first one's projections.
The key now covers every ratings parameter, and a test
(`test_ratings_parameters_reach_the_projection_cache_key`) pins it. That is the
third cache-coherence bug in this project, and all three were silent.

## Scoring the advice, not the forecast

Every result above grades predictions. That is the wrong instrument for a tool
whose output is "pick these fifteen and captain him". It is not a pedantic
distinction: **twice in one week a change improved the prediction metric and
failed the decision it feeds.**

- The per-90 form blend left played MAE flat (1.915 against 1.917) while
  dropping top-10 mean actual from 4.57 to 4.44.
- Rating decay improved played MAE by 0.006 (P=0.998) and moved top-10 by
  nothing at all (+0.007, P=0.560).

`research/decision_replay.py` (`./weekly replay`) closes that gap. It replays
105 gameweeks with the real constraints — 100.0m budget, 2/5/5/3, three per
club, prices from `player_gw_hist.value`, half-profit selling, free transfers
banking to 5, no chips, no hits — and scores what the tool would have told you,
applying FPL's autosub rules. Squads are re-selected each week and transfers
taken only when they clear a projected-gain threshold.

| | model | last-3 | delta | 95% CI | P |
|---|---|---|---|---|---|
| selection only (squad held all season) | 48.35 | 44.65 | **+3.70** | [+1.71, +5.76] | 1.000 |
| with transfers, threshold +1.5 | **55.04** | 51.43 | **+3.61** | [+1.03, +6.17] | 0.997 |
| with transfers, threshold +0.5 (old) | 54.24 | 51.43 | +2.81 | [+0.11, +5.56] | 0.979 |

Per season with the shipped threshold: +2.89, +2.14, +5.80. The stability is the
interesting part — the MAE-based comparisons in this document wobble by more
than that between seasons. The hindsight ceiling is 151.6 pts/GW, so the tool
leaves 64% on the table; that is the headroom, not a defect, since the ceiling
knows every haul in advance and ignores budget.

The `last-3` row runs identical machinery, so the gap between rows is the
projection model's contribution measured in **league points** rather than in
error units: about +3.6/GW, or +137 over a 38-gameweek season.

### The replay immediately found a real error

The transfer threshold had been a guess (`+0.5` projected XI points). Model
points per gameweek by threshold:

threshold | 0.0 | 0.5 | 1.0 | 1.5 | 2.0 | 2.5 | 3.0
---|---|---|---|---|---|---|---
pts/GW | 54.57 | 54.24 | 54.98 | **55.04** | 54.42 | 53.63 | 52.38
transfers/GW | 0.97 | 0.95 | 0.91 | 0.80 | 0.62 | 0.44 | 0.30

1.0–1.5 is a plateau; 0.5 sits in the noise and 2.5+ is too strict. The default
is now 1.5, worth about +0.8 pts/GW over the old value, roughly 30 points a
season. This is the single largest measured improvement in the project and it
came from scoring the decisions rather than the forecasts.

### A fourth silent misalignment

Worth recording because it is now a pattern. The first version of the replay
compared the two runs with `zip`. The `last-3` run could not build a legal
opening squad in 2024-25 GW4 — every priced player was kept, but players with no
projection yet were filtered out, so no affordable 15 existed — and silently
`continue`d, leaving 104 records against the model's 105. `zip` then compared
mismatched gameweeks and shifted the headline delta by 0.2 pts/GW with no error
anywhere.

Both halves are fixed: the opening pool floors every priced player at epsilon so
a legal squad always exists, and `report()` keys on `(season, gameweek)`, uses
only the intersection, and prints a warning listing the unmatched weeks. That is
the fourth silent cache-or-alignment bug here (after `xg_weight`, the blend
weight, and the ratings `k`), and the lesson is the same each time: derive the
key from the parameter set, never assemble it by hand.

### The gap between computed and entered

The replay above sets the model's own XI every week. Nothing, until now, told
*you* to — the transfer optimiser computed a best XI internally and then
reported a transfer recommendation, leaving the selection to the user.

That gap is not theoretical. On 2026-11-17 the squad held two players just
bought with a hit, Konsa and N. Jackson, and both were on the bench: the FPL app
parks new signings there by default and they need moving. The armband was on a
4.47-projection midfielder instead of a 6.09 forward, and the XI was a 4-5-1 the
model would not have chosen. Re-scoring the stored picks against the model's best
legal selection from the same fifteen players:

    model 58.09  vs  picks 50.96   gap +7.13 over GW11-14, +7.40 in GW11 alone

`research/lineup.py` (`./weekly lineup`) closes it. It re-scores your picks with
the same function the model uses for its own, then prints the swaps, armband and
autosub order. Free, no transfer, no hit.

This is the cheapest thing in the project and on measured impact the largest:
+7.4 projected points in a single gameweek, against +0.006 played MAE for the
best modelling change tried here. Two lessons, both recurring: the binding
constraint is usually the step between the analysis and the action, and a
model that is right about the players is still wrong if nobody applies it.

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

Availability (injury/news) cannot be reconstructed from the archive, so every
replay assumes everyone is fit. Two consequences:

* **Absolute levels are an upper bound**, and comparing them across the live
  backtest (four gameweeks) and the historical one (five seasons) is not fair --
  the live one benches injured players implicitly, the historical one does not.
* **Ranking and relative comparisons are the meaningful output.** Constant
  sets, models and features should be judged on MAE/rho against each other, not
  on the raw number of points a captain was worth.

Ratings also start from zero each season, matching `build_ratings()`, so the
first few gameweeks of each season are weaker than the rest; `--min-history 3`
skips them.

Re-run after every rules or data change:

    ./weekly data && ./weekly backtest      # season in progress, 4-10 gameweeks
    python3 research/backtest_hist.py       # five seasons, ~174 gameweeks
    python3 research/backtest_hist.py --sweep

One trap found the hard way: **use the played-only metric when choosing
constants.** Pooled MAE on a zero-inflated target drives every parameter toward
under-projecting everyone.

---

# Review follow-up (2026-12-17): the metric, a holdout, and a last-season prior

## The tuning metric was targeting the median

Pooled MAE is minimised by the **median** of the outcome. Most player-gameweeks
score 0, so the median is near 0 and MAE rewards projecting everyone low. That
is the real cause of the "pooled-MAE trap" above; played-only MAE was a
workaround. Squad value is a sum of expected points, so the target is the
**mean**, and the loss that targets the mean is squared error. Poisson deviance
would too, but FPL points can be negative, so it is not defined here.
`backtest_hist.py --sweep` now ranks by pooled RMSE, and the report adds an MSE
bootstrap next to the MAE one.

Coarse sweep, goals ratings, 2021/22–2024/25 (2025-26 held out):

* **`MIN_PRIOR = 24` is an interior RMSE optimum** (2.4112 at 4, 2.4033 at 24,
  2.4039 at 38). Under RMSE the trap is gone without any played-only filter. In
  the same grid pooled MAE still prefers 12, which is the median effect.
* RMSE would push `SHRINK_K` to the grid edge (30) and `FORM_BLEND` to 0.4 (the
  edge of the coarse grid). On the holdout that setting improves RMSE
  (2.526 → 2.511) and rank correlation (0.534 → 0.546), but **worsens** top-10
  actual (4.22 → 4.17) and captain points (5.57 → 5.26).
* **Verdict: constants unchanged.** This is the same pattern as decay and the
  per-90 blend: better forecasts, not better picks.

## A holdout season

`--holdout` (default: the latest complete season, 2025-26) is excluded from every
sweep and reported separately in `backtest_hist.py` and `decision_replay.py`.
Caveat: the shipped constants and the +1.5 threshold were chosen before the
holdout existed, using every season, so it is only fully clean for changes from
here on.

xG ratings, shipped constants:

| | in-sample (2023/24–2024/25) | holdout 2025-26 |
|---|---|---|
| RMSE / played-only MAE | 2.398 / 1.889 | 2.520 / 1.988 |
| top-10 mean actual | 4.71 | 4.29 |
| captain uplift | +5.29 | +3.71 |
| replay delta vs last-3 | +2.51 pts/GW | **+5.80 pts/GW** |

The model beats last-3 and PPG on the holdout on both MSE and MAE (P=1.000). The
headline replay edge holds up out of sample: 2025-26 is in fact its best season.

## A last-season prior: implemented, tested, not enabled

`F.PREV_PRIOR` shrinks each player toward his own previous-season pts/90 (itself
shrunk to the positional mean by `PREV_PRIOR_K = 5` pseudo-90s), not toward the
positional mean. `--sweep-prev-prior` and `--prev-prior` reproduce the numbers.

xG seasons, `FORM_BLEND = 0.3`, `MIN_PRIOR = 24`:

prior | k | tune RMSE | tune top-10 | holdout RMSE | holdout top-10 | holdout cap
---|---|---|---|---|---|---
position | 3 | 2.3979 | 4.71 | 2.5202 | 4.29 | 5.57
last season | 3 | 2.3970 | 4.73 | 2.5211 | 4.23 | 5.57
position | 15 | 2.3921 | 4.70 | 2.5113 | 4.22 | 5.63
last season | 15 | 2.3895 | 4.81 | 2.5135 | 4.32 | 5.77
position | 30 | 2.3920 | 4.71 | 2.5092 | 4.26 | 4.97
last season | 30 | 2.3883 | 4.84 | 2.5122 | 4.41 | 5.31

At the shipped `k = 3` it makes no difference to the forecasts, and the decision
replay is clearly worse: 55.04 → 54.37 pts/GW overall, and the holdout delta
falls from +5.80 to +4.11. **Off.**

Two reasons this is not the last word. First, the prior is most informative with
heavier shrinkage: at k=15–30 it lifts top-10 on both the tune seasons and the
holdout. So the next experiment is a replay at k=15 with the prior on, not k=3.
Second, the case it should help most (GW1–3, new signings) is not replayed:
`--min-history 3` skips those gameweeks, and players with 0 minutes this season
still project to 0.

## ds_model fixes

The Monte Carlo now draws coherent matches. The player starts only if he plays,
on-pitch minutes are 90, 25 or 0, and the clean sheet comes from the single
goals-conceded draw. Before this, a defender could keep a clean sheet and
concede two in the same draw, and rotation players' ceilings were discounted for
P(play) twice. Defensive contributions are now per appearance, so `pany` is not
a second discount. The penalty bonus is off because xG already includes
penalties. Seasons are derived, not hardcoded.

Season in progress, GW4–15: MAE 1.84 → 1.87, captain 5.83 → 6.83 pts/GW (81st →
87th percentile). That is twelve gameweeks, so read it as noise-level. ds_model
still needs the five-season and decision-replay treatment before it can be
compared fairly with the shipped model.

---

# ds_model against the shipped model, five-season harness (2026-12-17)

`research/ds_hist.py` replays ds_model's own `replay_gw`, unchanged, on the
three xG seasons. It builds an in-memory database per season, with each
player's club and position as of each deadline. Both models are scored on the
identical 51,687 player-gameweeks, so every comparison is paired.

| model | RMSE | MAE | played MAE | rho | top-10 | captain |
|---|---|---|---|---|---|---|
| **shipped** | **2.438** | **1.497** | 1.922 | **0.551** | **4.57** | **6.46** |
| ds_model | 2.477 | 1.657 | **1.907** | 0.483 | 4.50 | 6.29 |

ds_model − shipped: MSE +0.188, CI [+0.153, +0.223], P(ds better)=0.000. Top-10
−0.07 (P=0.28), captain −0.17 (P=0.34). It is level or worse everywhere except
played-only MAE, the one metric this project has learned not to tune on. It is
also *less* calibrated at the top end, where picks come from: −1.32 in the 5–6
bin and −2.84 in 6–8, against −0.83 and −1.66 for the shipped model. The
season-in-progress backtest had suggested the opposite. That was twelve
gameweeks.

Decision replay, same machinery and same +1.5 threshold, ds_model against the
shipped model:

| season | ds_model | shipped | delta |
|---|---|---|---|
| 2023-24 | 49.06 | 54.94 | −5.89 |
| 2024-25 | 51.97 | 54.14 | −2.17 |
| 2025-26 (holdout) | 54.31 | 56.03 | −1.71 |
| all | 51.78 | 55.04 | **−3.26 pts/GW** |

**Verdict: the shipped model stays.** ds_model's structure (scoring split into
components, a last-season prior, a Monte Carlo ceiling) is sound. Its roughly
fifteen hand-set constants were never fitted, and on this evidence that matters
more than the structure. The useful thing to take from it is the Monte Carlo:
P(haul) as a captaincy tiebreak on top of the shipped mean. That should be
tested in the decision replay before it is adopted.

## Also measured: the last-season prior at heavier shrinkage

Decision replay, pts/GW (all 105 GWs / 2025-26 holdout):

| SHRINK_K | prior | all | holdout |
|---|---|---|---|
| **3 (shipped)** | off | **55.04** | **56.03** |
| 3 | on | 54.37 | 54.34 |
| 15 | off | 53.45 | 53.34 |
| 15 | on | 54.70 | 54.63 |

The prior helps at k=15 (+1.25), but k=15 itself costs 1.6, so the shipped
setting wins. Pooled RMSE prefers heavy shrinkage (k=30) and the decisions
prefer light shrinkage. That is the fourth time a forecast-metric improvement
has failed the decision test in this project.

## Open issues, fixed (2026-12-17)

* **Mid-season transfers and team xG.** Team xG used to credit a player's xG
  to his club *today* (`elements.team_id`), so a mover's earlier xG went with
  him. `build_db.py` now stores `player_gw.team_id`, the club that gameweek.
  `/event/{gw}/live/` names the fixture in its `explain` block but not the
  player's side, so `gameweek_clubs` picks the side that recurs in his
  neighbouring gameweeks (weighted 1/distance). That follows a mover across
  the switch, including an early game against his future club.
  `team_xg_by_fixture`, ds_model's `fit_team_ratings`, `backtest.snapshot_before`
  (the club at the time) and `ds_hist` all use it. This season it moves six
  played rows (late-August deadline moves: Grealish, Ndiaye, Enzo, Muñoz,
  Iroegbunam). Live backtest MAE diff: −0.1404 → −0.1405. It matters after
  January.
* **5-2-3 is legal.** The official rule is 1 GK, at least 3 DEF, 2 MID and
  1 FWD ([premierleague.com, "FPL basics: managing your team"](https://www.premierleague.com/en/news/2174899)),
  which gives eight formations, not seven. A test had pinned the wrong rule
  (`test_forward_cannot_cover_a_midfielder_with_five_defenders`); it now says
  the opposite. Autosubs and the lineup legality check use all eight.
  *Choosing* 5-2-3 is a different question, and the decision replay answers it:

  | formations the model may pick | pts/GW vs last-3 | in-sample | holdout | captain |
  |---|---|---|---|---|
  | old seven, old autosub rule | +3.61 | +2.51 | +5.80 | 6.46 |
  | all eight | +3.01 | +2.24 | +4.54 | 6.19 |
  | seven, autosubs on the real rule (shipped) | **+3.64** | +2.53 | +5.86 | 6.46 |

  Picking 5-2-3 lost in both seasons where it changed anything (2024-25
  −0.57, 2025-26 −1.26). A third forward beats a third midfielder on mean
  projection and loses on the pitch, which hints that forward projections run
  high against midfielders'. One chain of decisions per season makes it noisy.
  `squad.SELECT_FORMATIONS` (and the planner's MID ≥ 3) leaves it out.
* **Goalkeeper captains.** `squad.CAPTAIN_GK = False`: no armband on a keeper
  in `best_xi`, the planner or ds_model's MILP. History cannot test it: in five
  seasons of replay the chosen armband never went to a keeper (they topped
  4,413 of ~2.4M candidate XIs, by 0.21 projected points on average), so both
  settings score the same. Off is a judgement: the expected cost is that 0.21,
  and a keeper's ceiling is far below an attacker's. It moved the live plan's
  GW16–20 armbands from Tzolakis to Haaland/Wirtz; the moves are unchanged.
  `decision_replay.py --gk-captain yes` restores the old behaviour.

---

# The replay, corrected (2026-12-23)

Five faults, all in the scoring harness, none in the live model:

* **Illegal transfers.** `transfer_step` could sell a goalkeeper and buy a
  forward, so replayed squads drifted off 2/5/5/3. This inflated every "with
  transfers" number. `check_squad` now stops the replay on any illegal squad.
* **Double gameweeks were half counted.** Actual points were keyed on
  (gameweek, player) while the archive has a row per match: 666 wrong actuals
  in the xG seasons.
* **Clubs and positions came from the last season loaded**, so 2023-24 enforced
  three-per-club on 2025-26 clubs.
* **Players without a fixture were projected on form** by the harness. The live
  model already gave them 0.
* **The squad optimiser could give up when a legal squad existed**, by spending
  on stars and then hitting the club limit.

## A less noisy replay

One squad per season is a sample of three, and its luck compounds: single-chain
results moved by over 2 pts/GW on changes that should not matter. `--policy`
runs five squads a season, opened at GW4, 8, 12, 16 and 20, and averages them
per gameweek before comparing. All figures below use it, net of hits, over 105
gameweeks. Intervals resample gameweeks, so read borderline ones as wider.

## Results

| policy | all | tuning seasons | 2025-26 holdout |
|---|---|---|---|
| last-3 averages, one-week rule | 53.40 | 54.78 | 50.64 |
| one-week rule, +1.5 (the old replay rule) | 55.72 | 56.44 | 54.29 |
| the same, using every banked transfer | 56.36 | 56.91 | 55.26 |
| four-week mean, 0.25/GW (old `transfers.py`) | 56.16 | 56.68 | 55.10 |
| **planner, no hits (shipped)** | **57.48** | **58.42** | **55.61** |
| planner, hits allowed | - | 57.59 | 53.94 |

* **The model against last-3**, same rule: +2.32, CI [-0.05, +4.73]; using every
  banked transfer +2.96, CI [+0.55, +5.46]. Real, but smaller than the +3.61
  this document used to claim.
* **The planner against the one-week rule**: +1.76, CI [+0.27, +3.30]. On the
  holdout alone +1.32, CI [-1.79, +4.41]: same direction, not conclusive.
* **Hits lose** in both sets: -0.83 on the tuning seasons, -1.67 on the holdout.
* Planner settings, tuning seasons only: decay 0.8 / 0.9 / 1.0 gives 58.23 /
  58.42 / 58.39, bench weight 0.05 / 0.1 / 0.2 gives 58.22 / 58.42 / 58.25. Flat.
  Three weeks ahead (57.49) is worse than five.
* The XI on this week's projection against a four-week mean: +0.24, CI [-0.37,
  +0.84]. `lineup.py` now uses this week, because changing it is free.

The planner sees the final fixture list, so it knows of doubles and blanks a
little earlier than a manager would have.

## Claims withdrawn

* "Selection alone is worth +3.70": +0.72, CI [-0.71, +2.12].
* "The +1.5 threshold is worth +0.8 over +0.5": 0.0, 0.5, 1.0 and 1.5 score
  55.82, 55.73, 55.81 and 55.72. Only 2.0 and above are worse.
* "5-2-3 loses" and "`SHRINK_K` 15 costs 1.6": both are +0.28 against shipped,
  inside the noise. The settings stay because nothing beats them.
* "Forward projections run high against midfielders'": they do not (bias at 4-5
  projected points: FWD -0.22, MID -0.11; holdout +0.17, -0.53).

Still true: xG ratings beat goals (+1.03, P=0.95); a last-season prior does not
help (-0.59, P=0.15); `ds_model` does not beat the shipped model (52.43 against
54.48, CI [-5.65, +1.63], single chain) and is worse on MSE.

Forecasts, xG ratings: RMSE 2.47, MAE 1.50, rho 0.563, top-10 4.96, captain
7.03. Goals ratings over five seasons: 2.50, 1.50, 0.568, 5.05, 7.21.

## Experiments that did not earn a place

Tuning seasons only. None cleared zero, so the holdout was not spent on them.

| change | under one-week | under the planner |
|---|---|---|
| form counted once per fixture in a double | +0.02 | +0.33, P=0.81 |
| no form term for keepers and defenders | +0.50, P=0.71 | -0.14 |
| captain by P(haul), within 1 point of the top | +0.19, P=0.71 | +0.09, P=0.62 |
| captain by P(haul), anyone in the XI | +0.55, P=0.90 | +0.16, P=0.65 |

Two calibration facts worth keeping, both the same on the holdout:

* **Doubles are under-projected** by 0.8 to 1.5 points for players projected at
  3 or more. Counting form once per fixture closes about half of that at 3-5
  points and slightly overshoots above 5. It is the most likely of these to be
  worth revisiting once 2026-27 has doubles.
* **Defenders and keepers projected at 4-5 score about 1 point less.** Dropping
  their form term did not turn that into better decisions.

# Away teams had their opponent's goals (2026-12-23)

`project_with` called `rat.predict(team, opponent)` for both sides of a match.
`predict` takes the home side first, so for an away team it returned the match at
the wrong ground, and the swap that followed gave the team its **opponent's**
expected goals. Its clean-sheet chance came from its **own** goals, so a strong
attack away from home looked like a weak defence. It dates from the first commit and touched every projection for
an away player. It showed up as Arsenal expecting fewer goals at Crystal Palace
(0.96) than Palace did (1.22). Fixed, Arsenal expect 1.97.

It survived because fixtures only move a projection by a few tenths, and because
the tests used fake ratings that ignore which team is which.

| replay | | RMSE | MAE | rho | rho (played) | top-10 | captain |
|---|---|---|---|---|---|---|---|
| five seasons, goals ratings | before | 2.50 | 1.50 | 0.568 | 0.324 | 5.05 | 7.21 |
| | after | 2.49 | 1.50 | 0.571 | 0.340 | 5.12 | 6.96 |
| 2023-24 on, xG ratings (shipped) | before | 2.47 | 1.50 | 0.563 | 0.330 | 4.96 | 7.03 |
| | after | 2.46 | 1.49 | 0.567 | 0.346 | 5.12 | 7.02 |
| 2026-27 to GW16 | before | 2.63 | 1.69 | 0.516 | 0.312 | - | 3.85 |
| | after | 2.62 | 1.68 | 0.516 | 0.316 | - | 4.46 |

Ranking and top-10 picks improve in both archives. The captain column is one
player a week, so it is noisy, and it moves both ways.

Forecast figures in earlier sections were measured with the fault. So were the
constants: `ATT_ELASTICITY` and `CS_ELASTICITY` have not been re-tuned since.

The decision replay, points per gameweek net of hits, five squads a season:

| policy | | all | tuning seasons | 2025-26 holdout |
|---|---|---|---|---|
| one-week rule | before | 55.72 | 56.44 | 54.29 |
| | after | 56.32 | 57.22 | 54.51 |
| planner (shipped) | before | 57.48 | 58.42 | 55.61 |
| | after | 57.26 | 58.22 | 55.34 |

So the fix did not measurably improve the planner's decisions: -0.22, well inside
the noise of these replays (no paired interval was run). It stays because the old
numbers were wrong, not because it scores more. The planner's lead over the
one-week rule shrinks from +1.76 to +0.94, CI [-0.45, +2.37], P=0.91, so that lead
is **no longer conclusive**. Other replay figures in earlier sections were not rerun.

# A hybrid of the two models, on trial (2026-12-24)

`research/hybrid.py`; `research/hybrid_hist.py --policy planner` reproduces the
main tables.

## ds_model, looked at again

Two faults in how it was graded:

* It paid for defensive contributions in every season. FPL introduced them in
  2025-26 (`ds_model.DC_FROM`). Without them its one-week replay on the tuning
  seasons falls from 53.91 to 51.67 points per gameweek, against 57.22 shipped.
* `ds_hist.py` crashed before printing its decision replay.

It is better calibrated at the top: over 105 gameweeks its ten highest projections
averaged 5.04 and scored 4.94, against 5.67 and 5.12 for the shipped model. That
did not make its picks better. Under the planner it scored 57.89 on 2025-26
against 55.34 shipped, +2.55, CI [-0.94, +5.67].

## The hybrid

Average ds_model and the shipped projection without form, scale ds_model's half
by the last five gameweeks of minutes, then blend in form at 0.2. About a dozen
variants were compared on 2023-24 and 2024-25. This one was then run once on
2025-26.

| | RMSE | rho | top-10 | captain |
|---|---|---|---|---|
| shipped | 2.456 | 0.567 | 5.12 | 7.02 |
| hybrid | **2.429** | **0.583** | 5.17 | 6.95 |

MSE -0.131, CI [-0.144, -0.117]. Top-10 +0.05, CI [-0.10, +0.21]: level. Players
projected at 6 to 8 miss by -0.13, against -1.01 for the shipped model.

Points per gameweek with the planner, five squads a season:

| | all | tuning seasons | 2025-26 holdout |
|---|---|---|---|
| shipped | 57.26 | 58.22 | 55.34 |
| hybrid | **58.96** | **59.75** | **57.40** |
| difference | +1.70 [+0.31, +3.07] | +1.52 [-0.24, +3.25] | +2.06 [-0.16, +4.25] |

Under the one-week rule the two are level (+0.03 tuning, +0.21 holdout).

**Verdict: on trial.** The holdout agrees with the tuning seasons, but its
interval includes zero. The interval over all seasons does not, but it includes
the seasons the hybrid was picked on, and every interval here is a little too
narrow. Replays also assume everyone is fit, so recent minutes may be standing in
for injury news the live model already has.

2025-26 is spent for this model. The next fair test is live: `./weekly data`
records both models in `journal.db`, and the Model lab scores them on the last
record before each deadline.

Recent minutes also cut the shipped model's RMSE (2.430 to 2.410 on the tuning
seasons) without improving its replays.

# Learned models: better forecasts, no proven better decisions (2026-12-24)

`research/ml_model.py`, graded by `research/ml_hist.py`. Ridge regression, boosted
trees and a small neural network, trained on every earlier match and refitted every
four gameweeks. Tuning seasons only (2023-24 and 2024-25, 70 gameweeks). The rule set
beforehand was to beat the hybrid on forecast error **and** planner points before
looking at 2025-26. **None did both, so 2025-26 was not used.**

| | RMSE | rho | top-10 | MSE against the hybrid |
|---|---|---|---|---|
| shipped | 2.421 | 0.573 | 5.32 | +0.119 [+0.097, +0.142] |
| hybrid | 2.397 | 0.587 | 5.32 | |
| ridge | 2.347 | 0.634 | 5.70 | -0.240 [-0.278, -0.203] |
| neural network | 2.336 | 0.645 | **5.77** | -0.288 [-0.332, -0.244] |
| **boosted trees** | **2.330** | **0.651** | 5.67 | -0.318 [-0.364, -0.274] |

* **Most of the gain is recent minutes.** Without those columns ridge falls back to
  2.395 and the trees to 2.365. Removing ownership and price costs 0.003.
* **The network does not beat the trees**, and a straight line gets most of the way.
* Adding the shipped and hybrid projections as inputs changes nothing (2.331).
  Averaging with the hybrid is worse than the trees alone (2.344).
* No leak found: scrambling every result from the deadline on changed no input.

Decisions, points per gameweek against the hybrid:

| | hybrid | trees | trees, five weeks ahead |
|---|---|---|---|
| a new 100.0m squad every week | 64.27 | 66.74, +2.47 [-0.86, +5.81] | 66.74, +2.47 [-0.80, +6.00] |
| one-week rule | 57.25 | 56.26, -0.99 [-3.76, +2.07] | 54.43, -2.82 [-5.62, +0.11] |
| planner | 59.75 | 58.39, -1.35 [-4.54, +1.92] | 58.56, -1.19 [-4.00, +1.56] |

The trees learned only the next gameweek, and their lead is gone four weeks out
(RMSE 2.495 against 2.481). "Five weeks ahead" also trains on later matches and keeps
the lead (2.468), but did not fix the planner result. It was added after seeing that
result, so it is one more try on the same seasons.

Every interval includes zero, so the replays cannot say whether the trees decide
better or worse. Why the two kinds of test point in opposite directions is not known.

**Verdict: on trial.** No advice uses them. Injury news is missing from every replay, so
part of the recent-minutes gain may already be in the live model. `./weekly data` now
records the trees (trained on the next gameweek, the version chosen above) beside the
hybrid, and the Model lab scores them. They read this season from `player_gw`, not the
archive, which stops at GW10; on those ten gameweeks the two give identical inputs apart
from price and ownership, which are today's.
