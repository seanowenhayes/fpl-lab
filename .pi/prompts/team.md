---
description: Show my Fantasy Premier League team
---
Show my current FPL squad. Run this and present the result:

    python3 .agents/skills/fpl-api/scripts/fpl_api.py team

It reads my default entry id from `.fpl.json`. Show the starting XI, the bench
in order, and mark the captain (C) and vice-captain (V), then give bank, squad
value, overall rank and points. If the current gameweek's picks are not
published yet, say so and show the most recent published gameweek instead.
