# Methodology

What each script in `research/` does, how the projection works and how it is
graded. The full record of experiments is in
[FINDINGS.md](../research/FINDINGS.md).

## Research

`research/` holds the analysis. `research/FINDINGS.md` has the market verdict.

- `week.py` — the weekly driver behind `./weekly`. Header (deadline, snapshot
  age, free transfers, chips) then squad, transfers, chips, bench, wildcard.
- `ui/receiver.py` — takes the team from the Chrome extension, on this Mac only.
- `refresh_state.py` — `--snippet`, `--install`, `--status` for account state.
- `squad.py` — squad mechanics shared by every tool: the eight legal
  formations, best XI + captain + vice + bench, and a squad optimiser
  (simulated annealing) that picks the replay's opening squad.
- `wildcard.py` — the best 15 you could own from scratch inside your budget,
  and what it gains over the squad you have. Prices Wildcard and Free Hit.
  Solved exactly (`planner.best_squad`), as is the Free Hit in `chip_calendar.py`.
- `backtest.py` — walk-forward, leak-free grading of the player projection
  against finished gameweeks: RMSE, MAE, Spearman, calibration, captaincy.
- `backtest_hist.py` — the same, over five complete seasons from
  `player_gw_hist` (174 gameweeks), plus `--sweep` to re-derive the constants.
- `ds_model.py` — an alternative decision-support model (xG team ratings,
  component player projections, Monte Carlo ceilings, MILP squad optimiser).
  `./weekly ds` prints its recommendation; `./weekly ds --backtest` grades it
  walk-forward on the season in progress with the same metrics as
  `backtest.py`, so it has to earn a recommendation rather than assume one.
- `hybrid.py` (`./weekly hybrid`) — the shipped projection and `ds_model.py`
  averaged, following recent minutes. On trial: no advice uses it, but
  `./weekly data` records its projections in `journal.db` beside the shipped
  ones, and the Model lab compares them once a gameweek finishes. `--backtest`
  grades it on this season.
- `hybrid_hist.py` — the hybrid against the shipped model on the three xG
  seasons. `--policy planner` replays the real transfer verdict (~7 minutes).
- `ml_model.py`, `ml_hist.py` — an experiment: ridge regression, boosted trees and
  a small neural network against the hybrid. Better forecasts, no proven better
  decisions, so no advice uses them. The trees are on trial like the hybrid, if
  scikit-learn is installed (see `requirements.txt`) and the past seasons are too.
- `odds_vs_fdr.py` — does the betting market beat a form-based ratings model at
  predicting clean sheets and team goals? (5 real seasons, paired bootstrap)
- `xg_vs_market.py` — the follow-up: the same test with the baseline fitted on
  expected goals (`v_team_xg`) instead of actual goals. Also scores a GBM and
  TabPFN as extra rows.
- `projection.py` — the shipped projection model (ratings, shrunk rates,
  form). Every other tool imports it. Formerly `fernandes_2for1.py`.
- `ds_hist.py` — grades `ds_model.py` on the three xG seasons, paired
  against the shipped model on identical player-gameweeks, plus a decision
  replay of the two head to head.
- `planner.py` (`./weekly plan`) — solves the next N gameweeks at once as a
  MILP. This is the transfer verdict in `./weekly`; act on this week's row only.
- `policies.py` — the transfer rules `decision_replay.py --policy` compares.
- `transfers.py` (`./weekly moves`) — prices every legal 1- and 2-transfer
  variant over the next N gameweeks. Alternatives, not the verdict. `--top`, `--horizon`, `--gw`.
- `journal.py` (`./weekly review`) — the append-only record behind the review.
- `chips.py` — which chip set is in play in a given gameweek.
- `barry_upgrade.py` — scans every affordable bench upgrade and computes
  break-even against a -4 hit. `--hit`, `--horizon`.
- `chip_calendar.py` — ranks gameweeks for Triple Captain and Free Hit and
  resolves the case where both peak in the same GW. `--from`, `--to`.

Model in one line: an expanding Maher-style attack/defence rating gives each
team a goal expectancy and a clean-sheet probability per fixture; player rates
are shrunk toward positional means, scaled by expected minutes, adjusted by the
fixture multiplier, then blended with the player's own last-five-gameweek form.
Availability follows FPL's `chance_of_playing_next_round` for the next gameweek.
Later gameweeks read the return date in FPL's news ("Suspended until 30 Dec"),
assume a doubt is resolved, and keep a player out when there is no date.

The ratings are fitted on **team xG, not goals** — `team_xg_by_fixture` sums the
individual player xG already in `player_gw`, with a per-fixture fallback to goals
and double gameweeks skipped (the live endpoint aggregates them). Worth a
played-only MAE of 0.005 and +0.154 on the top-10 mean actual over 105
gameweeks; `F.USE_XG = False` reverts it, and `backtest_hist.py --sweep-xg`
re-measures. See `research/FINDINGS.md`.

The three constants that matter most are `SHRINK_K`, `MIN_PRIOR` and
`FORM_BLEND` in `projection.py`. All three are now set from five seasons of
history rather than four gameweeks — `python3 research/backtest_hist.py --sweep`
is how, and `research/FINDINGS.md` has the grid. `SHRINK_K` and `MIN_PRIOR` are
deliberately not tuned to the grid edge: their surfaces are flat, so moving them
would be fitting noise. `FORM_BLEND` did move, 0.5 → 0.3.

The ratings use an **expanding** window: no within-season decay, so a match in
August counts as much as last week's. That was tested and kept deliberately —
`Ratings(half_life=8)` down-weights older matches, and it improves average
played error (P=0.998) without moving the players the model actually recommends
(top-10 flat, P=0.560) while degrading the team clean-sheet probabilities the
same fit produces. `backtest_hist.py --sweep-half-life` reproduces the table in
`research/FINDINGS.md`.

- `build_db.py` — builds `fpl.db` from the public API plus the odds CSVs.
  `--status` prints table sizes.
- `ingest_history.py` — backfills `player_gw_hist` with match-level player
  stats for past seasons, from the vaastav/Fantasy-Premier-League archive
  (`./weekly data` does not touch this table).

## Is the projection any good?

Two backtests, same leak-free rule: for a target gameweek the model sees player
rows with `gw < t` and ratings fitted only on finished matches before `t`.

`./weekly backtest` replays the season in progress (four to ten gameweeks).
`research/backtest_hist.py` replays five complete seasons from `player_gw_hist`
— 174 gameweeks, 84,839 player-gameweeks — which is the sample that can tell a
real 0.1 MAE apart from noise.

Five seasons (2021/22–2025/26), ratings fitted on actual goals — xG does not
exist before 2023/24, so this is the longest clean window:

| model | RMSE | MAE | Spearman | Spearman (played) |
|---|---|---|---|---|
| projection | **2.49** | **1.50** | **0.571** | **0.340** |
| last-3 average | 2.76 | 1.65 | 0.544 | 0.263 |
| points per game | 2.61 | 1.65 | 0.480 | 0.293 |

Paired bootstrap: the projection beats the last-3 average by 0.147 MAE, 95% CI
[0.139, 0.156], model better in 100% of resamples.

The shipped model fits its ratings on **xG**, so the three xG seasons are the
configuration that actually runs — `--xg-weight 1` replays it, and it is the one
to compare against the row above:

| model | RMSE | MAE | Spearman | Spearman (played) |
|---|---|---|---|---|
| projection (xG, 2023/24–2025/26) | **2.46** | **1.49** | **0.567** | **0.346** |
| last-3 average | 2.71 | 1.62 | 0.560 | 0.273 |
| points per game | 2.56 | 1.62 | 0.491 | 0.303 |

```bash
python3 research/backtest_hist.py            # five seasons, current constants
python3 research/backtest_hist.py --sweep    # re-derive SHRINK_K/MIN_PRIOR/form
python3 research/backtest_hist.py --sweep-xg # ratings on goals vs xG
python3 research/backtest_hist.py --sweep-prev-prior  # last-season prior vs positional
python3 research/backtest_hist.py --season 2023-24
python3 research/backtest_hist.py --holdout none      # no holdout split
```

**Holdout.** The latest complete season (2025-26) is held out by default: every
sweep tunes on the earlier seasons only, then scores its winner on the holdout
once, and the plain report prints in-sample and holdout separately.
`decision_replay.py` marks it with `*` and prints its delta on its own line.
The constants that shipped before this existed were chosen on every season, so
the holdout is only fully clean for changes made from here on.

Until 2026-12-23 every away team was given its opponent's expected goals. The
figures above are with that fixed. FINDINGS.md has the before and after.

The backtest is also what found two bugs: expected minutes were shrunk toward
72 (a starter's number), which over-projected every rotation player and made
the model *worse* than a naive average; and ignoring recent form. Both are
fixed, and `tests/` now locks the behaviour in.

Caveat: injury/news is not reconstructable from the archive, so both replays
assume everyone is fit. Trust the ranking comparison, not the absolute points —
and note the five-season numbers are not comparable to the live ones, because
the live replay implicitly benches injured players and this one does not.

### The constants

`FORM_BLEND` is now evidence-based rather than exposed. On 174 gameweeks,
turning form off costs 0.006 played-only MAE (P=0.998) and drops rank
correlation from 0.547 to 0.504; the weight itself is 0.3, down from 0.5
(`research/backtest_hist.py --sweep`). `SHRINK_K` and `MIN_PRIOR` were left
alone: the surface is flat over a 60× range in `SHRINK_K`, and `MIN_PRIOR = 24`
is the played-only optimum.

One trap, worth knowing before you touch the sweep: **tune on pooled RMSE, not
MAE.** MAE is minimised by the median, and on a target that is mostly zeros the
median is near zero, so pooled MAE rewards projecting everyone lower and drives
`MIN_PRIOR` to the bottom of any grid. RMSE is minimised by the mean, which is
what a squad total adds up; under it `MIN_PRIOR = 24` is an interior optimum and
no played-only workaround is needed. (Poisson deviance would also target the
mean, but FPL points can be negative.) The sweep now ranks by RMSE.

`--form-blend 0` still gives the fixtures-only view, and `./weekly moves`
prints what the best move is worth with form switched off — if the gain
vanishes, the move is a form bet, not a transfer.

### Does any of that improve the decisions?

Error metrics are the wrong instrument for a tool whose output is "pick these
fifteen". `./weekly replay` answers the right question: it replays 105
gameweeks with the real constraints — 100.0m budget, 2/5/5/3, three per club,
prices from `player_gw_hist.value`, half-profit selling, free transfers banking
to 5 — and scores what the tool would have told you, using FPL's autosub rules.

| points per gameweek, net of hits | all | 2025-26 holdout |
|---|---|---|
| last-3 averages, one-week rule | 53.40 | 50.64 |
| the model, one-week rule | 56.32 | 54.51 |
| **the model, planner (shipped)** | **57.26** | **55.34** |
| the planner with hits allowed (before the away-team fix) | - | 53.94 |

The planner scores +0.94 over the one-week rule, 95% CI [-0.45, +2.37], so it gives
the transfer verdict, but the lead is not conclusive. On the holdout it is +0.83.
Hits lost points on both the tuning seasons and the holdout, so they are off by default.

```bash
./weekly replay                                        # model vs last-3, one squad a season
./weekly replay --policy one-week --policy planner     # compare rules (~3 minutes)
./weekly replay --json                                 # also save it for the Model lab
```

`--policy` averages five staggered squads per season, because a single squad's
luck swamps a one-point difference. These figures were corrected on 2026-12-23;
older ones came from a replay that allowed illegal transfers.

Every row assumes every player is available, because injury and team news cannot
be reconstructed. Absolute points are an upper bound; the differences are the
useful part. The replay fields the model's own XI every week, so `./weekly
lineup` is what makes the gain achievable in your actual team.

See `research/FINDINGS.md`.
