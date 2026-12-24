# Fantasy Premier League workspace

Project skills for FPL live in `.agents/skills/` (Agent Skills format: a
directory containing `SKILL.md`). Pi discovers them automatically when working
in this directory; force one with `/skill:name`.

| Skill | Use it for |
|---|---|
| `fpl-api` | Raw data from the official FPL API: players, prices, ownership, fixtures, a manager's team, live points |
| `fpl-captaincy` | Most-captained player, captaincy %, effective ownership, captain picks (and why transfers-in is not captaincy) |
| `fpl-ownership-movers` | Week-over-week ownership change, net transfers in/out, price rise/fall risk |
| `fpl-captain-stats` | Which stats predict next-GW points/captaincy hauls, plus a data-driven captain watchlist |

## The dashboard

It needs Python 3.12 and runs on this Mac only. The first time:

```bash
pip install -r requirements.txt
./weekly data            # builds fpl.db, about 10 seconds
./weekly ui              # opens http://localhost:8501
```

After that, `./weekly ui` is enough. Press Ctrl+C in the terminal to stop it.

It is set up for the team in `.fpl.json`: change `entry_id` there to use another.
Pages about your own team need a snapshot of it, which only a logged-in browser
can fetch. Set up the [Chrome extension](#refreshing-your-team-from-chrome), or
follow **Refresh your team** on the Tasks page. The other pages work without one.
To see past seasons and run decision replays, also run
`python3 research/ingest_history.py` once.

| page | what it shows |
|---|---|
| Overview | the deadline, your account, the model's XI and captain, the transfer verdict |
| My team | your picks against that XI, with projections over five gameweeks |
| Players | everyone's price against projection. Pick one to see how it was reached, step by step, with past seasons and history |
| Fixtures | eight gameweeks by expected goals, clean-sheet chance or FPL difficulty, club ratings, and each club's xG |
| Transfers and chips | the verdict with its five-week plan, then alternatives: other moves, chip timing, a wildcard squad, single upgrades |
| Model lab | tests of the projection on this season, decision replays, and three models that give no advice: `ds`, and the hybrid and boosted trees on trial |
| Review | past advice against what you did, for XI, captain and transfers, with a running total |
| Tasks | runs the `./weekly` commands in the background, one at a time, with live output and a history |
| Status | the season, your squad and the databases |

A job keeps running if you close the page or stop the dashboard. Pages only read:
Review uses picks that are already saved, and its **Fetch results** button runs
`./weekly review --all` to save new ones. Advice is only there to review if
`./weekly`, or Full analysis on the Tasks page, ran before the deadline.
`docs/ui-plan.md` is the plan the dashboard was built from.

## Weekly workflow

One loop, every gameweek. Refresh state first, then analyse.

```
./weekly refresh     # prints a JS snippet
./weekly install     # installs the my-team.json it downloads
./weekly             # full analysis
```

That's it. `./weekly team|lineup|transfers|chips|bench|wildcard` runs one
section only, `./weekly backtest` grades the projection engine against finished
gameweeks, `./weekly replay` scores the decisions the tool would have made,
`./weekly plan` and `./weekly moves` show the transfer planner and its
alternatives, `./weekly review` looks back, `./weekly ds` runs the alternative decision-support model (`./weekly ds
--backtest` grades it on the current season), and `./weekly status` shows
snapshot age, bank, free transfers and chips.

`./weekly ui` opens all of this as a [dashboard](#the-dashboard).

### Refreshing your team from Chrome

The extension in `extension/` replaces the snippet and the install step. While
`./weekly ui` is running, loading any page on the FPL site sends your team to the
dashboard. A changed team is installed as a job, which rebuilds `fpl.db`. An
unchanged one only updates when it was last checked.

To set it up, once:

1. Run `./weekly ui`. The first run creates a private key in `.fpl-receiver-key`,
   which git ignores.
2. Open `chrome://extensions`, turn on Developer mode, click **Load unpacked** and
   choose the `extension` folder.
3. Run `pbcopy < .fpl-receiver-key`, click the extension's icon, paste the key and
   click **Save and check**.

The icon shows the result, and hovering over it gives the detail: `OK`, `WAIT`
(another job is running, so reload the FPL page when it ends), `OFF` (the
dashboard is not running), `KEY` (no key saved yet) or `!` (a problem).

It sends once per page load, so reload the page after making a transfer. It only
reads: it does not read cookies or passwords, and changes nothing on FPL. It
depends on how FPL's site works today, so keep the snippet as the backup.

`./weekly lineup` is the one to read first each week. It re-scores your **current
picks** against the model's best legal selection from the same fifteen players
and prints the swaps, the armband and the autosub order. The transfer optimiser
has always computed that XI internally, but until now nothing told you to move
the players — which cost about 7.9 projected points in GW11 alone, when two new
signings sat on the bench and the armband was on a 4.0 projection instead of a
6.1 one. It is free, and it is the step that makes the replay numbers real.

The refresh is two steps because of DataDome: `/api/my-team/` returns **403 to
curl, Python and any non-browser client**, so the only way to read your bank,
free transfers, selling prices and chip state is from a logged-in browser.
Paste the snippet into the console on any `fantasy.premierleague.com` page; it
downloads `my-team.json`, and `./weekly install` validates and files it.

Everything else (fixtures, prices, points, ownership) comes from the public
API, so the analysis still runs without a fresh snapshot — it just falls back
to the public picks endpoint, which lags a gameweek once you've transferred,
and says `STALE` in the header when it does.

A full run is ~8 seconds and needs no network beyond the FPL API.

### Looking back

`fpl.db` is rebuilt every time, so it only knows today. `journal.db` keeps what
cannot be recovered later: availability, news, prices, projections and your
squad at each `./weekly data`, and the advice each `./weekly` gave. It is
append-only and gitignored. **Back it up, and never delete it.**

```
./weekly review          # last finished gameweek: advice vs you vs actual
./weekly review 17       # one gameweek
./weekly review --all    # running total
```

The review splits points into XI, captain and transfers, and only uses advice
recorded before the deadline. Your team comes from FPL's public picks. Run
`./weekly data` after the last match so the gameweek counts as finished.
The dashboard's Review page charts the same figures.

## The database

`fpl.db` is a SQLite mirror of everything, so you can query it yourself:

```
./weekly data                              # rebuild, refetch this season (~10 seconds)
./sql "SELECT * FROM v_squad"              # one query
./sql                                       # interactive shell
```

`research/QUERIES.md` has a starter set — value, minutes risk, fixture runs,
gameweek history, de-vigged odds.

| table | rows | what |
|---|---|---|
| `teams` / `elements` / `events` / `fixtures` | 20 / 686 / 38 / 380 | current-season snapshots |
| `player_gw` | ~10,600 | one row per player per gameweek, current season |
| `player_gw_hist` | ~145,600 | the same, six seasons back (2021/22 →), keyed on `elements.code` |
| `matches` | ~2,060 | results + closing odds, 2021/22 → 2026/27 |
| `my_squad` / `my_state` / `my_chips` | 15 / 6 / 4 | your account |

Views: `v_squad` (your 15 priced and ranked), `v_form` (per-player aggregates
with pts/90 and xGI90), `v_fixtures_next` (unplayed fixtures only),
`v_captain_board` (your squad vs each upcoming fixture) and `v_captain_top`
(every player). `player_proj` and `team_fixture_proj` hold the model output as
tables, so you can join them to anything:

```sql
-- who should wear the armband this week
SELECT web_name, team, opponent, venue, fdr, team_xg, p_cs, proj, is_captain
FROM v_captain_board WHERE event = 8 ORDER BY proj DESC;

-- armband audit: is my current captain the best option?
SELECT (SELECT web_name FROM v_captain_board
        WHERE event = 8 AND is_captain = 1) AS captain_now,
       (SELECT web_name FROM v_captain_board
        WHERE event = 8 ORDER BY proj DESC LIMIT 1) AS captain_best;
```

Per-gameweek data comes from `/event/{gw}/live/`, which returns every player in
a single call — one request per gameweek instead of 700 `element-summary` calls, which is why
the rebuild is fast. `./weekly install` rebuilds the database too, so
`my_squad` stays in sync with your transfers.

### Past seasons

`player_gw` only holds the season in progress, because that is all the API
serves at match level. `player_gw_hist` fills the gap:

```
python3 research/ingest_history.py --status          # coverage + integrity
python3 research/ingest_history.py                   # 2021/22 → now
python3 research/ingest_history.py --from 2016-17    # no xG before 2022/23
python3 research/ingest_history.py --rebuild         # refetch + reload
python3 research/ingest_history.py --current         # this season only
```

It reads the vaastav/Fantasy-Premier-League archive, caches the ~230 CSVs under
`research/cache/history/`, and keys everything on the stable player and team
`code` rather than the season-local `id`, so history joins to live data with no
name matching:

```sql
-- a player's whole career in the data, by stable code
SELECT h.season, SUM(h.total_points) pts, SUM(h.goals_scored) goals
FROM player_gw_hist h JOIN elements e ON e.code = h.element_code
WHERE e.web_name = 'Haaland' GROUP BY h.season;

-- team xG per fixture (2023/24 onward; see v_team_xg)
SELECT season, gw, team, ROUND(xg_for, 2), ROUND(xg_against, 2)
FROM v_team_xg WHERE season = '2024-25' AND gw = 12 ORDER BY xg_for DESC;
```

`v_team_xg` aggregates the player rows: `xg_for` is a straight `SUM`, because a
player's xG is his own, but `expected_goals_conceded` is credited to every
player on the pitch, so `xg_against` divides by player-minutes to get back on a
90-minute scale. It is only populated from 2023/24 — the archive carries the
columns in 2022/23 but leaves them at zero until gameweek 16.

`--status` ends with a reconciliation: player goals plus own goals must equal
the real match totals in `matches`. It does, to the goal, in all six seasons —
which is what catches a dropped gameweek or a bad join. The primary key is
`(season, element_code, fixture_id)`, not `(season, element_code, gw)`: history
has 5,531 double-gameweek player-rows, and a player can play twice in one week.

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

## Tests

```bash
pip install -r requirements.txt
./test                          # stdlib unittest, no network
./test -v
./test TestNoLeakage
```

The suite covers the things that are easy to get quietly wrong: only legal
formations, the captain must be in the XI, budget and 3-per-club limits, the
optimiser never returning an illegal squad, double gameweeks stacking instead
of overwriting, `chance_of_playing` scaling the projection, and — most
importantly — the backtest never reading the gameweek it predicts.

## Quick start

    python3 .agents/skills/fpl-api/scripts/fpl_api.py bootstrap
    python3 .agents/skills/fpl-api/scripts/fpl_api.py team      # uses the default entry id
    python3 .agents/skills/fpl-captaincy/scripts/most_captained.py
    python3 .agents/skills/fpl-ownership-movers/scripts/movers.py --top 10
    python3 .agents/skills/fpl-captain-stats/scripts/analyze_captain_stats.py

The skill scripts use only the Python standard library and cache API responses for
5 minutes in `$TMPDIR/fpl_skill_cache`.

## Default entry id

`.fpl.json` holds the default manager id. Entry commands resolve it from
`$FPL_ENTRY_ID` first, then the nearest `.fpl.json`. The project prompt
template `.pi/prompts/team.md` exposes a `/team` command that renders the
default squad. `.pi/prompts/captain.md` exposes `/captain`, which runs
`fpl-captain-stats/scripts/captain_brief.py` for the default entry.

## Adding a skill
Create `.agents/skills/<name>/SKILL.md` with frontmatter (`name`,
`description`) and instructions, and bundle helper scripts beside it.
