#!/usr/bin/env python3
"""Optimal squad from scratch: the Wildcard / Free Hit question.

Your transfer tool only searches 1- and 2-transfer variants of the squad you
already own. That answers "what is the best small move?" but not "what would I
own if I started today?" -- and the gap between the two is exactly what a
Wildcard or Free Hit is worth.

    python3 research/wildcard.py                 # best 15 under your budget
    python3 research/wildcard.py --horizon 6     # judge on six gameweeks
    python3 research/wildcard.py --free-hit      # also price the Free Hit week

Budget = your squad's selling value + bank, so the squad is affordable. Every
15 obeys the real constraints: 2 GK / 5 DEF / 5 MID / 3 FWD, at most 3 per
club, and a legal starting formation.

Projections are averaged over the horizon (default 4 gameweeks) so the squad is
not built around one soft fixture.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import chips as C  # noqa: E402
import squad as S  # noqa: E402
import projection as F  # noqa: E402
from projection import get, load_squad, project_horizon, sell_price  # noqa: E402


def build_pool(boot, proj, pos_of=None):
    """Turn bootstrap elements + a projection dict into optimiser players."""
    pos_of = pos_of or {e["id"]: e["element_type"] for e in boot["elements"]}
    return [
        {
            "id": e["id"],
            "name": e["web_name"],
            "pos": pos_of[e["id"]],
            "club": e["team"],
            "cost": e["now_cost"],
            "proj": proj.get(e["id"], 0.0),
        }
        for e in boot["elements"]
        if proj.get(e["id"], 0.0) > 0
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=4,
                    help="gameweeks to average projections over (default 4)")
    ap.add_argument("--gw", type=int, default=None)
    ap.add_argument("--entry", type=int, default=None)
    ap.add_argument("--free-hit", action="store_true",
                    help="also report the Free Hit gain (best XI vs your XI)")
    ap.add_argument("--iterations", type=int, default=15000)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    F._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}
    gw = a.gw or next(e["id"] for e in boot["events"] if e["is_next"])

    horizon = list(range(gw, gw + a.horizon))
    proj, mean_cs, mean_lam = project_horizon(boot, fixtures, horizon)

    entry = a.entry
    if entry is None:
        fp = os.path.join(ROOT, ".fpl.json")
        entry = json.load(open(fp))["entry_id"] if os.path.exists(fp) else 1454612
    squad_ids, bank, purchases, meta = load_squad(entry)
    selling = meta.get("selling") or {}
    sell_of = lambda i: selling.get(i) or sell_price(el[i]["now_cost"], purchases.get(i))

    budget = sum(sell_of(i) for i in squad_ids) + bank
    pool = build_pool(boot, proj)

    # --- what you already own ------------------------------------------------
    mine = [{"id": i, "pos": el[i]["element_type"], "proj": proj.get(i, 0.0),
             "club": el[i]["team"], "cost": el[i]["now_cost"], "name": el[i]["web_name"]}
            for i in squad_ids]
    my_xi = S.best_xi(mine)
    my_cost = sum(sell_of(i) for i in squad_ids)

    # --- the optimised squad -------------------------------------------------
    best, score = S.optimise_squad(
        pool, budget=budget, max_per_team=3,
        bench_weight=0.15,          # bench cover is not worthless
        iterations=a.iterations, seed=a.seed,
    )
    if not best:
        print("could not build a legal squad inside the budget", file=sys.stderr)
        return 1
    xi = S.best_xi(best, bench_weight=0.15)
    cost = sum(p["cost"] for p in best)
    gain = xi.score - (my_xi.score if my_xi else 0.0)

    frm = "-".join(str(n) for n in xi.formation)
    print(f"GW{gw}-{gw + a.horizon - 1} avg pts/GW | budget £{budget / 10:.1f}m "
          f"(squad £{my_cost / 10:.1f}m + bank £{bank / 10:.1f}m)")
    print(f"fixtures: mean P(CS) {mean_cs:.3f}, mean lambda {mean_lam:.2f} | "
          f"state: {meta.get('source')}")

    by_id = {p["id"]: p for p in best}
    print(f"\n{'#':<3}{'player':<16}{'tm':<5}{'pos':<5}{'£':>6}{'proj':>7}  role")
    for i, p in enumerate(xi.xi, 1):
        role = "C" if p["id"] == xi.captain["id"] else (
            "V" if xi.vice and p["id"] == xi.vice["id"] else "")
        print(f"{i:<3}{el[p['id']]['web_name']:<16}{short[p['club']]:<5}"
              f"{S.POS_NAME[p['pos']]:<5}{p['cost'] / 10:>6.1f}{p['proj']:>7.2f}  {role}")
    print(f"    {'BENCH':<16}{'':<5}{'':<5}{'':>6}{'':>7}")
    for i, p in enumerate(xi.bench, 12):
        print(f"{i:<3}{el[p['id']]['web_name']:<16}{short[p['club']]:<5}"
              f"{S.POS_NAME[p['pos']]:<5}{p['cost'] / 10:>6.1f}{p['proj']:>7.2f}")

    print(f"\nsquad £{cost / 10:.1f}m, bank left £{(budget - cost) / 10:.1f}m, "
          f"formation {frm} (legal)")
    print(f"projected {xi.score:.2f}/GW  vs your squad {my_xi.score if my_xi else 0:.2f}/GW"
          f"  ->  {gain:+.2f}/GW over {a.horizon} GWs = {gain * a.horizon:+.1f} pts")

    # --- what changes ---------------------------------------------------------
    out_ids = [i for i in squad_ids if i not in by_id]
    in_ids = [p["id"] for p in best if p["id"] not in set(squad_ids)]
    if out_ids:
        print(f"\n{len(in_ids)} changes if you wildcard:")
        for i in out_ids:
            print(f"  OUT {el[i]['web_name']:<16}{short[el[i]['team']]:<5}"
                  f"{S.POS_NAME[el[i]['element_type']]:<5}"
                  f"£{sell_of(i) / 10:>5.1f}m  proj {proj.get(i, 0.0):>5.2f}")
        for i in in_ids:
            p = by_id[i]
            print(f"  IN  {el[i]['web_name']:<16}{short[p['club']]:<5}"
                  f"{S.POS_NAME[p['pos']]:<5}"
                  f"£{p['cost'] / 10:>5.1f}m  proj {p['proj']:>5.2f}")

    if a.free_hit:
        print(f"\nFree Hit is worth the same {gain:+.2f}/GW this week "
              f"({gain:.2f} pts on the single gameweek, before hits).")
        print("  a Wildcard keeps that edge; a Free Hit rents it for one GW.")

    chip = C.in_gameweek(meta.get("chips"), boot["chips"], gw).get("wildcard")
    if chip and not C.held(chip):
        print(f"\nVERDICT: no Wildcard to play ({chip}). Read this as where the "
              "squad could head.")
    elif gain < 0.25:
        print("\nVERDICT: your squad is already close to optimal on this "
              "projection -- save the chip.")
    elif gain < 1.0:
        print("\nVERDICT: small edge. A free transfer may capture most of it; "
              "hold the chip unless it expires.")
    else:
        print("\nVERDICT: a Wildcard is worth real points on this projection. "
              "Check the chip expiry in ./weekly status before playing it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
