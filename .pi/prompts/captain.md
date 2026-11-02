---
description: Captain and transfer brief for my FPL team
argument-hint: "[--gw N]"
---
Run my FPL captain brief and summarise it:

    python3 .agents/skills/fpl-captain-stats/scripts/captain_brief.py $@

(If I pass `--plan --fts N`, it also proposes up to N one-for-one transfers.)

Then give me, briefly:
- a captain and vice-captain with one line of reasoning each
- any injury/doubt flags I should act on
- the single best affordable transfer (respecting max 3 players per club), or say to roll the transfer

Base it on the output; do not invent stats.
