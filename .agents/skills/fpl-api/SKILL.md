---
name: fpl-api
description: Query the official Fantasy Premier League public API for players, prices, ownership, fixtures, gameweeks, and managers' teams. Use when you need raw FPL data, a player/element id, a manager's picks and chips, the fixture list, live gameweek points, or to build any FPL analysis. Covers bootstrap-static, element-summary, entry/picks, leagues-classic, fixtures, event live, and dream-team endpoints.
---

# FPL public API

The API is free, needs no key for public data, and returns JSON. Base URL:
`https://fantasy.premierleague.com/api`.

Run the bundled helper with `python3 scripts/fpl_api.py <command>` (stdlib only):

| Command | Returns |
|---|---|
| `bootstrap` | summary of the main feed: current/next GW, total players |
| `find NAME` | players matching a name (id, price, position, team, ownership) |
| `player NAME\|ID` | player detail + per-gameweek history |
| `team [ENTRY_ID] [--gw N]` | a manager's picks, captain, bank, chip. With a session, shows the live under-the-hood squad instead |
| `my-team [ENTRY_ID]` | **authenticated** current squad: pending transfers, bank, FT status, chips |
| `fixtures [--gw N]` | fixtures, optionally for one gameweek |
| `leagues ENTRY_ID` | classic leagues a manager is in |
| `live [--gw N]` | live points for every player |
| `dreamteam [--gw N]` | the gameweek dream team |

Read `references/endpoints.md` for the full endpoint catalogue and field meanings.

## Authenticated access (`my-team`)

FPL hides the upcoming gameweek's picks until the deadline, but the logged-in
account can see its own live squad via `GET /api/my-team/{entry_id}/`. FPL now
uses OAuth: the call needs an `x-api-authorization: Bearer <JWT>` header (the
JWT lasts ~1 hour) plus the site cookies. The scripts read them from, in order:

1. `FPL_AUTHORIZATION` (a Bearer value) and/or `FPL_COOKIE` (a full Cookie value), or
2. a `.fpl-session.json` file in the current directory or any parent:
   `{"authorization": "Bearer eyJ...", "cookie": "...", "refresh_token": "..."}`

The access token expires after ~1 hour. `fpl_api.py refresh` attempts the OAuth
refresh grant, but FPL currently rejects out-of-band refreshes (`invalid_grant`),
so the reliable fix is to re-capture the token from a logged-in browser.
`fetch(..., auth=True)` never caches authenticated responses.

Keep that file private (`chmod 600`, add it to `.gitignore`) — it is a
password-equivalent credential.

## Default entry id

Entry commands accept an optional id. When omitted, the script uses the
`FPL_ENTRY_ID` environment variable, else the first `entry_id` in a `.fpl.json`
found in the current directory or any parent. This project sets it to a single
manager, and `/team` (`.pi/prompts/team.md`) shows that squad.

## Rules that avoid mistakes

- Prices are in **tenths** (`now_cost: 156` = £15.6m). Divide by 10.
- `selected_by_percent` is a string and rounded to one decimal. For exact counts use `element-summary` history `selected` or `transfers_*`.
- Only fetch `/api/me/` with an authenticated session cookie; every other endpoint here is public.
- `event` is the API's word for gameweek; `element` means player.
- Positions: 1 GK, 2 DEF, 3 MID, 4 FWD (`element_types`).
- Player `status`: `a` available, `d` doubtful, `i` injured, `s` suspended, `u` unavailable, `n` not in squad. Always check `chance_of_playing_next_round` and `news` before recommending a player.
- The helper caches responses for 5 minutes in the system temp dir. Pass a lower TTL in code if you need fresher live data.
