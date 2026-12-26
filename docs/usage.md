# Usage

Every command and page, and the database behind them. Run commands from the
repo root. For how the models work, see [methodology.md](methodology.md).

## The dashboard

It needs Python 3.12 and only listens on your own machine. The first time:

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
