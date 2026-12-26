# Agent skills

Project skills for FPL live in `.agents/skills/` (Agent Skills format: a
directory containing `SKILL.md`). Pi discovers them automatically when working
in this directory; force one with `/skill:name`.

| Skill | Use it for |
|---|---|
| `fpl-api` | Raw data from the official FPL API: players, prices, ownership, fixtures, a manager's team, live points |
| `fpl-captaincy` | Most-captained player, captaincy %, effective ownership, captain picks (and why transfers-in is not captaincy) |
| `fpl-ownership-movers` | Week-over-week ownership change, net transfers in/out, price rise/fall risk |
| `fpl-captain-stats` | Which stats predict next-GW points/captaincy hauls, plus a data-driven captain watchlist |

## Quick start

    python3 .agents/skills/fpl-api/scripts/fpl_api.py bootstrap
    python3 .agents/skills/fpl-api/scripts/fpl_api.py team      # uses the default entry id
    python3 .agents/skills/fpl-captaincy/scripts/most_captained.py
    python3 .agents/skills/fpl-ownership-movers/scripts/movers.py --top 10
    python3 .agents/skills/fpl-captain-stats/scripts/analyze_captain_stats.py

The skill scripts use only the Python standard library and cache API responses for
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
