#!/usr/bin/env python3
"""Is Barry (£5.7m) worth upgrading — and does it clear a -4 hit?

Assumes the top recommendation from research/fernandes_2for1.py has been applied
(B.Fernandes + Konsa -> Palmer + Tarkowski), then tests every affordable
replacement for Barry and reports the break-even gameweek versus a hit.

Usage:
    python3 research/barry_upgrade.py [--hit 4] [--horizon 8]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fernandes_2for1 as F
from fernandes_2for1 import (FWD, get, project_horizon, load_squad, sell_price,
                             best_xi)

OUTS = (("B.Fernandes", "MUN"), ("Konsa", "ARS"))
INS = (("Palmer", "CHE"), ("Tarkowski", "EVE"))
BENCH_TARGET = ("Barry", "EVE")


def main():
    ap = argparse.ArgumentParser()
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
    selling = meta["selling"]

    def sell_of(i):
        return selling.get(i) or sell_price(el[i]["now_cost"], purchases.get(i))

    F._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}

    idx = {}
    for e in boot["elements"]:
        idx[(e["web_name"], short[e["team"]])] = e["id"]

    # ---- apply the recommended 2-for-1
    outs = [idx[o] for o in OUTS]
    ins = [idx[i] for i in INS]
    if all(i in squad for i in ins) and not any(o in squad for o in outs):
        post = list(squad)
        bank_post = bank
        print("2-for-1 already applied -- evaluating on the live squad")
    else:
        post = [x for x in squad if x not in outs] + ins
        bank_post = (bank + sum(sell_of(x) for x in outs)
                     - sum(el[x]["now_cost"] for x in ins))
    print(f"applied: {'+'.join(o[0] for o in OUTS)} -> {'+'.join(i[0] for i in INS)}"
          f"   bank now £{bank_post/10:.1f}m")

    barry = idx[BENCH_TARGET]
    print(f"Barry: £{el[barry]['now_cost']/10:.1f}m  {el[barry]['total_points']}pts  "
          f"{el[barry]['minutes']}min  {el[barry]['starts']}starts  "
          f"{el[barry]['total_points']/max(el[barry]['minutes'],1)*90:.2f}pts/90\n")

    budget = el[barry]["now_cost"] + bank_post
    print(f"budget for a Barry replacement: £{budget/10:.1f}m\n")

    clubs = {}
    for x in post:
        if x != barry:
            clubs[el[x]["team"]] = clubs.get(el[x]["team"], 0) + 1
    taken = set(post)

    proj, _, _ = project_horizon(boot, fixtures, list(range(gw, gw + a.horizon)))
    base_xi = best_xi([x for x in post if x], proj)

    cands = [e["id"] for e in boot["elements"]
             if e["element_type"] == FWD and e["id"] not in taken
             and e["now_cost"] <= budget and proj[e["id"]] > 0]
    rows = []
    for c in cands:
        ids = [x for x in post if x != barry] + [c]
        cl = dict(clubs)
        cl[el[c]["team"]] = cl.get(el[c]["team"], 0) + 1
        if max(cl.values()) > 3:
            continue
        rows.append((best_xi(ids, proj) - base_xi, c, el[c]["now_cost"] - el[barry]["now_cost"]))
    rows = [r for r in rows if r[0] > 0.005]
    rows.sort(reverse=True)

    if not rows:
        print("  nothing affordable gains points -> keep Barry\n")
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
    print(f"\nBest: Barry -> {e['web_name']}  (+{g:.2f} pts/GW, net £{net/10:+.1f}m)")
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
