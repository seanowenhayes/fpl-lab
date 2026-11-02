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

import fernandes_2for1 as F
from fernandes_2for1 import (get, project_horizon, load_squad, sell_price,
                             best_xi)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--player", default=None,
                    help="web_name to upgrade (default: weakest in the squad)")
    ap.add_argument("--hit", type=int, default=4)
    ap.add_argument("--horizon", type=int, default=8)
    a = ap.parse_args()

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    gw = next(e["id"] for e in boot["events"] if e["is_next"])
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}

    entry = json.load(open(os.path.join(os.path.dirname(HERE), ".fpl.json")))["entry_id"]
    squad, bank, purchases, meta = load_squad(entry)
    selling = meta.get("selling") or {}

    def sell_of(i):
        return selling.get(i) or sell_price(el[i]["now_cost"], purchases.get(i))

    F._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}

    proj, _, _ = project_horizon(boot, fixtures, list(range(gw, gw + a.horizon)))

    # ---- the live squad, no phantom transfers
    post = list(squad)
    if a.player:
        target = next((i for i in squad if el[i]["web_name"].lower() == a.player.lower()), None)
        if target is None:
            print(f"{a.player!r} is not in your squad", file=sys.stderr)
            return 1
    else:
        target = min(squad, key=lambda i: proj.get(i, 0.0))

    name = el[target]["web_name"]
    pos = el[target]["element_type"]
    print(f"squad £{sum(el[i]['now_cost'] for i in squad)/10:.1f}m + bank "
          f"£{bank/10:.1f}m | target: {name} (weakest by projection)")
    print(f"{name}: £{el[target]['now_cost']/10:.1f}m  {el[target]['total_points']}pts  "
          f"{el[target]['minutes']}min  {el[target]['starts']}starts  "
          f"{el[target]['total_points']/max(el[target]['minutes'],1)*90:.2f}pts/90\n")

    budget = el[target]["now_cost"] + bank
    print(f"budget for a replacement: £{budget/10:.1f}m\n")

    clubs = {}
    for x in post:
        if x != target:
            clubs[el[x]["team"]] = clubs.get(el[x]["team"], 0) + 1
    taken = set(post)

    base_xi = best_xi([x for x in post if x], proj)

    cands = [e["id"] for e in boot["elements"]
             if e["element_type"] == pos and e["id"] not in taken
             and e["now_cost"] <= budget and proj[e["id"]] > 0]
    rows = []
    for c in cands:
        ids = [x for x in post if x != target] + [c]
        cl = dict(clubs)
        cl[el[c]["team"]] = cl.get(el[c]["team"], 0) + 1
        if max(cl.values()) > 3:
            continue
        rows.append((best_xi(ids, proj) - base_xi, c, el[c]["now_cost"] - el[target]["now_cost"]))
    rows = [r for r in rows if r[0] > 0.005]
    rows.sort(reverse=True)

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
    print(f"  -> {'WORTH A HIT' if g*a.horizon > a.hit * 1.5 else 'NOT worth a hit; wait for a free transfer'}")


if __name__ == "__main__":
    main()
