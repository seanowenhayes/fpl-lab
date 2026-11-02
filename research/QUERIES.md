# fpl.db — queries to start from

Rebuild: `./weekly data` (about 2 seconds). Then `./sql "SELECT …"`, or just
`./sql` for an interactive shell.

## Tables

| table | rows | what |
|---|---|---|
| `teams` | 20 | club table, strengths, form |
| `elements` | 667 | every player, all season totals + xG/xA/ICT/defcon |
| `events` | 38 | gameweeks, deadlines, most-captained |
| `fixtures` | 380 | all fixtures with FDR and scores |
| `player_gw` | 4550 | one row per player per gameweek (650 × 7) |
| `matches` | 1960 | results + closing odds, 2021/22 → 2026/27 |
| `my_squad` | 15 | your squad, with selling price and armband |
| `my_state` | 6 | bank, value, free transfers, hit taken |
| `my_chips` | 4 | chip status |

Views: `v_squad` (your 15, priced and ranked), `v_form` (per-player aggregates,
pts/90, xGI90), `v_fixtures_next` (unplayed fixtures only), `v_captain_board`
(your squad against each upcoming fixture) and `v_captain_top` (every player).

## Captain board

`team_xg` and `p_cs` come from the same ratings model the optimiser uses, so the
board and `./weekly` cannot disagree. `player_proj` and `team_fixture_proj` are
stored tables, so you can join them to anything.

```sql
-- who should wear the armband this week
SELECT web_name, team, opponent, venue, fdr, team_xg, p_cs, proj, is_captain
FROM v_captain_board WHERE event = 8 ORDER BY proj DESC;

-- same, but for any player you could buy
SELECT web_name, team, pos, price, opponent, venue, proj, owned
FROM v_captain_top WHERE event = 8 ORDER BY proj DESC LIMIT 15;

-- armband audit: is my current captain the best option?
SELECT (SELECT web_name FROM v_captain_board
        WHERE event = 8 AND is_captain = 1) AS captain_now,
       (SELECT web_name FROM v_captain_board
        WHERE event = 8 ORDER BY proj DESC LIMIT 1) AS captain_best;
```

## Your team

```sql
-- your squad
SELECT * FROM v_squad;

-- your next four fixtures
SELECT s.web_name, s.team,
       group_concat(CASE WHEN f.team_h = t.id THEN f.away || '(H' || f.fdr_home || ')'
                         ELSE f.home || '(A' || f.fdr_away || ')' END, ' ') AS next4
FROM v_squad s
JOIN elements e ON e.id = s.element_id
JOIN teams t ON t.id = e.team_id
LEFT JOIN (SELECT fx.event, th.short_name AS home, ta.short_name AS away,
                  fx.team_h, fx.team_a,
                  fx.team_h_difficulty AS fdr_home, fx.team_a_difficulty AS fdr_away
           FROM fixtures fx
           JOIN teams th ON th.id = fx.team_h
           JOIN teams ta ON ta.id = fx.team_a
           WHERE fx.event BETWEEN 8 AND 11) f
  ON f.team_h = t.id OR f.team_a = t.id
GROUP BY s.element_id ORDER BY s.position;
```

## Value

```sql
-- best points per 90, minimum 300 minutes
SELECT web_name, team, pos, price, mins, pts, pts_per_90, xgi90
FROM v_form WHERE mins >= 300 AND pts > 0
ORDER BY pts_per_90 DESC LIMIT 20;

-- worst money in the game: price per point, playing regulars only
SELECT web_name, team, pos, price, pts, ROUND(price / MAX(pts, 1), 3) AS gbp_per_pt
FROM v_form WHERE mins >= 500 ORDER BY gbp_per_pt DESC LIMIT 20;

-- is my player underperforming his xGI?
SELECT e.web_name, e.goals_scored + e.assists AS returns,
       ROUND(e.expected_goal_involvements, 2) AS xgi,
       ROUND(e.goals_scored + e.assists - e.expected_goal_involvements, 2) AS delta
FROM elements e WHERE e.minutes >= 400
ORDER BY delta DESC;
```

## Minutes risk

```sql
-- started every game or rotated?
SELECT web_name, team, pos, price, gws, starts,
       ROUND(minutes * 1.0 / NULLIF(starts, 0), 0) AS min_per_start
FROM elements WHERE minutes >= 300
ORDER BY min_per_start ASC LIMIT 25;
```

## Fixtures

```sql
-- easiest runs over the next four gameweeks
SELECT t.short_name AS team,
       ROUND(AVG(CASE WHEN f.team_h = t.id THEN f.team_h_difficulty
                      ELSE f.team_a_difficulty END), 2) AS avg_fdr,
       COUNT(*) AS games
FROM teams t
JOIN fixtures f ON (f.team_h = t.id OR f.team_a = t.id)
WHERE f.event BETWEEN 8 AND 11
GROUP BY t.id ORDER BY avg_fdr;

-- who has a good captain fixture this week
SELECT * FROM v_fixtures_next WHERE event = 8;
```

## Gameweek history

```sql
-- your squad, week by week
SELECT p.gw, e.web_name, p.minutes, p.total_points, p.bonus, p.bps
FROM player_gw p
JOIN elements e ON e.id = p.element_id
JOIN my_squad s ON s.element_id = p.element_id
ORDER BY p.gw, s.position;

-- who actually scored, by week
SELECT p.gw, e.web_name, e.team_id, p.total_points
FROM player_gw p JOIN elements e ON e.id = p.element_id
WHERE p.total_points >= 15 ORDER BY p.gw, p.total_points DESC;
```

## Market vs model

```sql
-- closing odds implied probability, de-vigged, for the current season
WITH m AS (
  SELECT season, match_date, home_team, away_team, fthg, ftag,
         1.0/odds_h AS ih, 1.0/odds_d AS id, 1.0/odds_a AS ia
  FROM matches WHERE odds_h IS NOT NULL)
SELECT home_team, away_team, fthg, ftag,
       ROUND(ih/(ih+id+ia), 3) AS p_home,
       ROUND(id/(ih+id+ia), 3) AS p_draw,
       ROUND(ia/(ih+id+ia), 3) AS p_away
FROM m WHERE season = '2627' ORDER BY match_date LIMIT 20;
```

## Handy

```sql
-- every table and view
SELECT type, name FROM sqlite_master WHERE type IN ('table','view') ORDER BY type, name;

-- current bank and free transfers
SELECT * FROM my_state;
SELECT * FROM my_chips;
```
