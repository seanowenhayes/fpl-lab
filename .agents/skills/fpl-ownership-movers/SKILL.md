---
name: fpl-ownership-movers
description: Track Fantasy Premier League ownership changes, net transfers in/out, and price rise/fall risk per player across gameweeks. Use for bandwagons, price-change predictions, ownership deltas, transfers in-out rankings, "who is being bought or sold", or comparing a player's ownership week over week.
---

# FPL ownership movers

Two different numbers answer "how is ownership changing":

| Question | Source | Freshness |
|---|---|---|
| Transfers this gameweek | `bootstrap-static` -> `elements[].transfers_in_event`, `transfers_out_event` | Live, accumulates to the deadline |
| Ownership change between gameweeks | `element-summary/{id}/` -> `history[]` rows `selected` (exact count) and `value` (price) | After each gameweek |

`selected_by_percent` is only a rounded snapshot (one decimal), so compute
week-over-week change from the exact `selected` counts divided by
`total_players`.

Run:

    python3 scripts/movers.py --top 15          # latest data
    python3 scripts/movers.py --top 25 --gw 6   # ownership change in GW6
    python3 scripts/movers.py --no-history      # skip the per-player fetches

Notes:

- The live section reflects the current/next gameweek and resets at each deadline.
- Price changes: `cost_change_event` is this gameweek's change; `cost_change_start` is since season start. Both are in tenths of £1m.
- `transfers_balance` in history equals `transfers_in - transfers_out`.
- Fetching history costs one request per player; the script only fetches the union of the top ownership and top mover sets.
- "Most transferred in" is not a captaincy signal — see the `fpl-captaincy` skill.
