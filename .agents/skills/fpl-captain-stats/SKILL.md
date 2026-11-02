---
name: fpl-captain-stats
description: Measure which pre-gameweek FPL stats actually predict next-gameweek points and captaincy hauls. Use when asked what stats correlate with high scorers, which metric best identifies a captain, whether xG/ICT/ownership/threat/bonus predict points, how to pick a captain or vice-captain with data, or for a data-driven captain watchlist for the upcoming gameweek.
---

# Do stats predict next-gameweek FPL points?

Run:

    python3 scripts/analyze_captain_stats.py
    python3 scripts/analyze_captain_stats.py --window 3 --min-minutes 60 --positions MID,FWD
    python3 scripts/analyze_captain_stats.py --refresh        # ignore the cache

For a ready-made decision sheet for one manager, run `captain_brief.py`. It
uses the default entry from `.fpl.json` / `$FPL_ENTRY_ID` and prints the squad
with next-fixture difficulty, a captain shortlist, injury flags, and affordable
transfer suggestions that respect the max-3-per-club rule:

    python3 scripts/captain_brief.py
    python3 scripts/captain_brief.py --entry 123456 --gw 7 --window 3
    python3 scripts/captain_brief.py --plan --fts 4    # multi-transfer plan

The `--plan` flag (with `--fts N`, default 1) proposes up to N one-for-one
moves. It ranks your squad by the same score, sells flagged or low-score
players first, picks the best affordable same-position replacement that does
not break the max-3-per-club rule, and protects popular (>30% owned) players
and goalkeepers from churn. It is greedy, not a global optimizer.

It builds a player x gameweek panel from the public API (`/event/{gw}/live/` for
per-GW stats, `element-summary` for point-in-time ownership, `fixtures/` for
difficulty) and reports correlations, ceiling analysis, precision@10, a captain
simulation, and a watchlist for the next gameweek.

## Findings from 2026/27 GW1-6 (478 attacking-starter gameweeks)

Correlation of pre-GW stat with **next**-GW points (Spearman):

| Stat (prior 3 GW mean) | rho |
|---|---|
| ownership % | +0.22 |
| minutes | +0.19 |
| ICT | +0.17 |
| threat | +0.15 |
| xGI | +0.13 |
| xA | +0.12 |
| fixture difficulty | -0.12 |
| xG | +0.12 |
| BPS | +0.10 |

Ceiling (hauls, >=10 pts, were 7% of player-weeks):

| Stat | haul | non-haul |
|---|---|---|
| ownership % | 13.4 | 5.6 |
| threat | 21.8 | 15.8 |
| ICT | 6.1 | 5.1 |
| xG | 0.27 | 0.20 |

Precision@10 (does the stat's top-10 contain the real top-10 scorers?):
ownership 12/50, xG/threat/BPS 9/50, points 8/50, ICT 6/50, xGI 4/50.

Captain simulation (average points of the player each rule would captain):
**highest-owned 8.6**, best mean xG 5.8, best mean points 4.6, best ICT 3.0,
versus an actual best-possible 16.6. No rule gets close.

## Conclusions

- **Nothing strongly predicts next-gameweek points.** Correlations are weak
  (rho ~0.1-0.2) and the single top scorer is essentially unpickable: in 3 of
  the 6 gameweeks the top scorer was owned by under 10% of managers.
- **Availability and ownership beat skill metrics.** Minutes (i.e. being a
  nailed starter) and crowd ownership correlate best; xG and xGI are weaker
  than expected.
- **For ceiling, weight ownership and goal threat.** The haul/non-haul gap is
  largest for ownership and threat; xG barely separates.
- **FDR matters a little** (rho -0.12): easier fixtures help, modestly.
- **Position base rates (GW1-6):** midfielders filled 31/60 top-10 slots,
  defenders 20, forwards only 7. Mean points: DEF 1.55, MID 1.47, FWD 1.34,
  GKP 0.99. Captains skew to midfielders.

## Caveats
- A season-to-date sample is tiny; treat the numbers as directional, not causal.
- `mean_minutes` dominates pooled correlations across all players because
  non-starters score zero. The script filters to regular attacking starters to
  remove that artifact.
- Ownership is not a skill signal, it is crowd wisdom plus price momentum;
  using it as a *predictor of points* is fine, but it is also what makes a
  player a bad differential.
- The watchlist composite is a transparent heuristic, not a fitted model:
  z(xG) + z(ICT) + z(ownership) - 0.5 * z(FDR) over regular attacking starters.
