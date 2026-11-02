---
name: fpl-captaincy
description: Find the most-captained player in Fantasy Premier League for a gameweek and estimate captaincy ahead of a deadline. Use for captain picks, "who is most captained", effective ownership (EO), captaincy percentage, differential captains, or captaincy trends. Explains why most-transferred-in is a bad captaincy proxy and how to read the official most_captained field.
---

# FPL captaincy

## The one official field

`bootstrap-static` gives one captaincy field per gameweek inside `events[]`:
`most_captained` (and `most_vice_captained`). It is a player id.

Important: FPL only fills it **after the gameweek finishes**. For an upcoming or
live gameweek it is `null`, even though the deadline has passed. So "most
captained right now" from the API means the **most recent finished gameweek**,
not necessarily the one you are picking.

Run the bundled script:

    python3 scripts/most_captained.py

It prints, for the current and next gameweek: most captained, most
vice-captained, most selected, most transferred in, top scorer, and — when the
upcoming gameweek is still unpublished — a captaincy proxy.

## Captaincy proxies for an unpublished gameweek

There is no free official live captaincy feed. Useful approximations, best
first:

1. Third-party live trackers that aggregate public manager picks and publish
   "captaincy %" or "effective ownership (EO)": LiveFPL, FPL Review,
   fplgameweek.com, Fantasy Football Scout. Use these when precision matters.
2. Highest-owned attacking players from `bootstrap-static` (`element_type` 3 or
   4, sorted by `selected_by_percent`). Captaincy concentrates on a handful of
   high-ceiling players who are already heavily owned — the script prints this
   list. Defenders and cheap midfielders are essentially never captained.
3. The previous gameweek's `most_captained`, as a prior.

## Do not use "most transferred in" as a captaincy proxy

Transfers in are dominated by price changes, injuries, rotation and cheap
enablers, not captaincy. A player being bought by many managers is weak evidence
about captaincy; a player being *owned* by many managers is strong evidence.
In a sampled gameweek the top transfers in were budget defenders/midfielders
while the most-captained player was the premium striker owned by ~76% of
managers.

## Sanity checks

- A captain must be in the XI, so filter out `status != 'a'` and low
  `chance_of_playing_next_round`.
- Check a candidate's ceiling (`expected_goals`, `form`, penalty duty) and
  fixture difficulty from `/fixtures/` before backing a differential.
- Ownership and captaincy are different numbers. Effective ownership combines
  them: `EO = own% * (1 + captaincy%)`.
