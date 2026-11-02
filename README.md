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

## Weekly workflow

One loop, every gameweek. Refresh state first, then analyse.

```
./weekly refresh     # prints a JS snippet
./weekly install     # installs the my-team.json it downloads
./weekly             # full analysis
```

That's it. `./weekly team|transfers|chips|bench|wildcard` runs one section only,
`./weekly backtest` grades the projection engine against finished gameweeks, and
`./weekly status` shows snapshot age, bank, free transfers and chips.

The refresh is two steps because of DataDome: `/api/my-team/` returns **403 to
curl, Python and any non-browser client**, so the only way to read your bank,
free transfers, selling prices and chip state is from a logged-in browser.
Paste the snippet into the console on any `fantasy.premierleague.com` page; it
downloads `my-team.json`, and `./weekly install` validates and files it.

Everything else (fixtures, prices, points, ownership) comes from the public
API, so the analysis still runs without a fresh snapshot — it just falls back
to the public picks endpoint, which lags a gameweek once you've transferred,
and says `STALE` in the header when it does.

A full run is ~5 seconds and needs no network beyond the FPL API.

## The database

`fpl.db` is a SQLite mirror of everything, so you can query it yourself:

```
./weekly data                              # rebuild (~2 seconds)
./sql "SELECT * FROM v_squad"              # one query
./sql                                       # interactive shell
```

`research/QUERIES.md` has a starter set — value, minutes risk, fixture runs,
gameweek history, de-vigged odds.

| table | rows | what |
|---|---|---|
| `teams` / `elements` / `events` / `fixtures` | 20 / 667 / 38 / 380 | current-season snapshots |
| `player_gw` | 4,550 | one row per player per gameweek |
| `matches` | 1,960 | results + closing odds, 2021/22 → 2026/27 |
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
a single call — 7 requests instead of 700 `element-summary` calls, which is why
the rebuild is fast. `./weekly install` rebuilds the database too, so
`my_squad` stays in sync with your transfers.

## Research

`research/` holds the analysis. `research/FINDINGS.md` has the market verdict.

- `week.py` — the weekly driver behind `./weekly`. Header (deadline, snapshot
  age, free transfers, chips) then squad, transfers, chips, bench, wildcard.
- `refresh_state.py` — `--snippet`, `--install`, `--status` for account state.
- `squad.py` — squad mechanics shared by every tool: the seven legal
  formations, best XI + captain + vice + bench, and a squad optimiser
  (simulated annealing) for wildcards and transfers.
- `wildcard.py` — the best 15 you could own from scratch inside your budget,
  and what it gains over the squad you have. Prices Wildcard and Free Hit.
- `backtest.py` — walk-forward, leak-free grading of the player projection
  against finished gameweeks: RMSE, MAE, Spearman, calibration, captaincy.
- `odds_vs_fdr.py` — does the betting market beat a form-based ratings model at
  predicting clean sheets and team goals? (5 real seasons, paired bootstrap)
- `fernandes_2for1.py` — enumerates every legal 1- and 2-transfer variant,
  projects the next N gameweeks, picks best XI and captain, and prints a
  HOLD / do-it verdict. `--top`, `--horizon`, `--gw`.
- `barry_upgrade.py` — scans every affordable bench upgrade and computes
  break-even against a -4 hit. `--hit`, `--horizon`.
- `chip_calendar.py` — ranks gameweeks for Triple Captain and Free Hit and
  resolves the case where both peak in the same GW. `--from`, `--to`.

Model in one line: an expanding Maher-style attack/defence rating fitted on
finished matches gives each team a goal expectancy and a clean-sheet
probability per fixture; player rates are shrunk toward positional means, scaled
by expected minutes, adjusted by the fixture multiplier, then blended 50/50
with the player's own last-five-gameweek form. Availability follows FPL's
`chance_of_playing_next_round` rather than a flat status flag.

The two constants that matter most are `SHRINK_K` and `MIN_PRIOR` in
`fernandes_2for1.py`; `research/backtest.py` is how they were chosen and how to
re-check them after a rules or data change.

- `build_db.py` — builds `fpl.db` from the public API plus the odds CSVs.
  `--status` prints table sizes.

## Is the projection any good?

`./weekly backtest` replays every finished gameweek using only what was known
before its deadline (player rows `gw < t`, ratings fitted on matches before `t`)
and grades the output against actual points.

Latest run (2026/27 GW4-7, 1,650 player-gameweeks):

| model | RMSE | MAE | Spearman |
|---|---|---|---|
| projection | **2.76** | **1.82** | 0.469 |
| last-3 average | 2.92 | 1.94 | 0.483 |
| points per game | 2.87 | 1.95 | 0.459 |

Paired bootstrap on per-player absolute error: the projection beats the last-3
average by 0.118 MAE, 95% CI [0.069, 0.166], model better in 100% of resamples.

The backtest is also what found two bugs: expected minutes were shrunk toward
72 (a starter's number), which over-projected every rotation player and made
the model *worse* than a naive average; and ignoring recent form. Both are
fixed, and `tests/` now locks the behaviour in.

Caveat: injury/news is not reconstructable from the archive, so the replay
assumes everyone is fit. Trust the ranking comparison, not the absolute points.

The form blend is the least certain part of the model: it improves pooled error
but not clearly the top-10 picks (see `research/FINDINGS.md`). `--form-blend 0`
gives the fixtures-only view, and every transfer recommendation prints what the
move is worth with form switched off — if the gain vanishes, treat it as a
form bet, not a transfer.

## Tests

```bash
./test                          # 23 tests, stdlib unittest, no network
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

All scripts use only the Python standard library and cache API responses for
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
