# FPL API endpoint catalogue

Base: `https://fantasy.premierleague.com/api`. All public, JSON, no key. Send a
normal browser `User-Agent` or requests may be rejected.

## bootstrap-static

`GET /bootstrap-static/` — the main feed. Top-level keys:

| Key | Contents |
|---|---|
| `elements` | every player (see fields below) |
| `element_types` | positions: 1 GK, 2 DEF, 3 MID, 4 FWD |
| `teams` | clubs (`id`, `short_name`, `name`, `strength_*`) |
| `events` | gameweeks (see fields below) |
| `game_settings` | rules, scoring, transfer limits, chips |
| `chips` | available chips |
| `phases` | season phases |
| `total_players` | number of managers (non-zero once the season is live) |

### `elements[]` — key fields

- `id`, `web_name`, `first_name`, `second_name`
- `team` (team id), `element_type` (position id)
- `now_cost`, `cost_change_event`, `cost_change_start` — **tenths of £1m**
- `selected_by_percent` — string, 1 decimal
- `transfers_in`, `transfers_out` — season totals
- `transfers_in_event`, `transfers_out_event` — this gameweek, live until deadline
- `total_points`, `event_points`, `form`, `points_per_game`
- `minutes`, `starts`, `bonus`, `bps`, `ict_index`
- `expected_goals`, `expected_assists`, `expected_goal_involvements`,
  `expected_goals_conceded`
- `status` (`a`/`d`/`i`/`s`/`u`/`n`), `chance_of_playing_next_round`, `news`, `ep_next`

### `events[]` — key fields

- `id`, `name` ("Gameweek N"), `deadline_time`, `finished`, `data_checked`
- `is_current`, `is_previous`, `is_next`
- `average_entry_score`, `highest_score`, `highest_scoring_entry`, `transfers_made`
- `most_selected`, `most_transferred_in`, `top_element`, `most_captained`,
  `most_vice_captained` — **player ids, populated only after the GW is finished**

## element-summary

`GET /element-summary/{element_id}/`

- `fixtures` — upcoming fixtures for that player
- `history` — one row per gameweek played:
  - `round`, `total_points`, `minutes`, `value` (tenths), `selected` (exact count)
  - `transfers_in`, `transfers_out`, `transfers_balance`
  - `opponent_team`, `was_home`, `kickoff_time`, `team_h_score`, `team_a_score`
  - goals, assists, bonus, bps, ict, xG/xA/xGI, defensive stats
- `history_past` — previous seasons

## Entry (manager) endpoints

- `GET /entry/{entry_id}/` — profile, `summary_overall_rank`,
  `summary_overall_points`, `leagues.classic[]`, `leagues.h2h[]`
- `GET /entry/{entry_id}/history/` — per-GW points, rank, chips used
- `GET /entry/{entry_id}/event/{gw}/picks/` — 15 picks, `multiplier`
  (1/2 captain/3 triple captain), `is_vice_captain`, `entry_history` (bank,
  value, points). Returns 404 before the GW deadline.
- `GET /entry/{entry_id}/transfers/` — transfer history

## Leagues

- `GET /leagues-classic/{league_id}/standings/?page_standings={n}` — classic
  league table. Overall league id is `314`.
- `GET /leagues-h2h/{league_id}/standings/` — head-to-head.
- `GET /leagues-classic/{league_id}/` — league settings and `league_entries`.

## Events / fixtures / misc

- `GET /fixtures/` and `GET /fixtures/?event={gw}` — fixtures; `event` field is the GW
- `GET /event/{gw}/live/` — every player's live `stats` for that GW
- `GET /dream-team/{gw}/` — the GW dream team
- `GET /event-status/` — bonus/league data status during a live GW
- `GET /me/` — **requires login cookie**; returns your entry id

## Notes / gotchas

- `event` = gameweek, `element` = player. Don't confuse `event_points` (this GW)
  with `total_points` (season).
- Always divide `now_cost`/`value`/`bank` by 10.
- Most `most_*` fields in `events[]` stay `null` until `data_checked` is true.
