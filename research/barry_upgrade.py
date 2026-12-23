#!/usr/bin/env python3
"""Is one of my cheap players worth upgrading -- and does it clear a hit?

Takes the live squad (no hard-coded transfers), picks a target -- the player
named with ``--player``, otherwise the weakest by projected points -- and tests
every affordable replacement in the same position, reporting the break-even
against a -4.

Usage:
    python3 research/barry_upgrade.py [--player Barry] [--hit 4] [--horizon 8]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import projection as P
import squad as S
from projection import get, project_horizon, load_squad


def scan(boot, fixtures, state, target=None, horizon=8):
    """Every affordable replacement for one of your players, best first. Fast.

    ``state`` is what `load_squad` returns. ``target`` is an element id and
    defaults to your weakest player by projection. Each entry of ``rows`` is
    (points gained per gameweek, element id, extra cost in 0.1m). Money is what
    FPL pays you for the player, which can be less than their price.
    """
    gw = next(e["id"] for e in boot["events"] if e["is_next"])
    el = {e["id"]: e for e in boot["elements"]}
    squad, bank, purchases, meta = state
    proj, _, _ = project_horizon(boot, fixtures, list(range(gw, gw + horizon)))
    pos = {i: e["element_type"] for i, e in el.items()}
    if target is None:
        target = min(squad, key=lambda i: proj.get(i, 0.0))
    sell = P.selling_prices([target], el, purchases, meta)[target]
    budget = sell + bank

    keep = [x for x in squad if x != target]
    clubs = {}
    for x in keep:
        clubs[el[x]["team"]] = clubs.get(el[x]["team"], 0) + 1
    base = S.score_ids(squad, proj, pos)
    rows = []
    for c, e in el.items():
        if (pos[c] != pos[target] or c in squad or e["now_cost"] > budget
                or proj[c] <= 0 or clubs.get(e["team"], 0) >= 3):
            continue
        rows.append((S.score_ids(keep + [c], proj, pos) - base, c,
                     e["now_cost"] - sell))
    rows = sorted((r for r in rows if r[0] > 0.005), reverse=True)
    return {"gw": gw, "target": target, "sell": sell, "budget": budget, "proj": proj, "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--player", default=None,
                    help="web_name to upgrade (default: weakest in the squad)")
    ap.add_argument("--hit", type=int, default=4)
    ap.add_argument("--horizon", type=int, default=8)
    a = ap.parse_args()

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}

    entry = json.load(open(os.path.join(os.path.dirname(HERE), ".fpl.json")))["entry_id"]
    state = load_squad(entry)
    squad, bank = state[0], state[1]

    # ---- the live squad, no phantom transfers
    target = None
    if a.player:
        target = next((i for i in squad if el[i]["web_name"].lower() == a.player.lower()), None)
        if target is None:
            print(f"{a.player!r} is not in your squad", file=sys.stderr)
            return 1
    got = scan(boot, fixtures, state, target, a.horizon)
    target, rows = got["target"], got["rows"]

    name = el[target]["web_name"]
    print(f"squad £{sum(el[i]['now_cost'] for i in squad)/10:.1f}m + bank "
          f"£{bank/10:.1f}m | target: {name} (weakest by projection)")
    print(f"{name}: £{el[target]['now_cost']/10:.1f}m  {el[target]['total_points']}pts  "
          f"{el[target]['minutes']}min  {el[target]['starts']}starts  "
          f"{el[target]['total_points']/max(el[target]['minutes'],1)*90:.2f}pts/90\n")

    print(f"budget for a replacement: £{got['budget']/10:.1f}m "
          f"(sells for £{got['sell']/10:.1f}m + bank)\n")

    if not rows:
        print(f"  nothing affordable gains points -> keep {name}\n")
        return

    print(f"{'gain/GW':>8}{'net £':>7}{'own%':>6}  replacement")
    for g, c, net in rows[:8]:
        e = el[c]
        print(f"{g:>+8.2f}{net/10:>+7.1f}{float(e['selected_by_percent']):>6.1f}  "
              f"{e['web_name']:<14} {short[e['team']]:<4} £{e['now_cost']/10:>4.1f}m "
              f"{e['total_points']:>3}pts {e['starts']:>2}st "
              f"{e['total_points']/max(e['minutes'],1)*90:>5.2f}/90")

    g, c, net = rows[0]
    e = el[c]
    print(f"\nBest: {name} -> {e['web_name']}  (+{g:.2f} pts/GW, net £{net/10:+.1f}m)")
    if g <= 0:
        print("  -> not worth it at any horizon")
        return
    be = a.hit / g
    print(f"  hit of -{a.hit} paid back after {be:.1f} gameweeks "
          f"({int(be)+1} GWs to be net positive)")
    print(f"  cumulative over {a.horizon} GWs: +{g*a.horizon:.1f} gross, "
          f"net {g*a.horizon - a.hit:+.1f} after the hit")
    print("  -> for a free transfer only: hits lost the decision replay")


if __name__ == "__main__":
    main()
