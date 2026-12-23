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
from projection import get, load_squad, project_horizon  # noqa: E402

BENCH_WEIGHT = 0.15         # bench cover is not worthless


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


def prepare(boot, fixtures, state, gw=None, horizon=4):
    """Everything :func:`search` needs. ``state`` is what `load_squad` returns."""
    gw = gw or next(e["id"] for e in boot["events"] if e["is_next"])
    proj, mean_cs, mean_lam = project_horizon(boot, fixtures,
                                              list(range(gw, gw + horizon)))
    squad, bank, purchases, meta = state
    el = F.slim(boot)
    sell = F.selling_prices(squad, el, purchases, meta)
    value = sum(sell.values())
    return {"gw": gw, "horizon": horizon, "proj": proj, "pool": build_pool(boot, proj),
            "squad": squad, "sell": sell, "value": value, "bank": bank,
            "budget": value + bank, "mean_cs": mean_cs, "mean_lam": mean_lam,
            "mine": [{"id": i, "pos": el[i]["element_type"], "proj": proj.get(i, 0.0)}
                     for i in squad],
            "chip": C.in_gameweek(meta.get("chips"), boot["chips"], gw).get("wildcard")}


def search(case, iterations=15000, seed=7):
    """The best fifteen for a :func:`prepare` case, or None if none is affordable.

    ``gain`` is per gameweek. The new squad's score counts a share of its bench
    (``bench_share``, in points) and your squad's does not.
    """
    best, _score = S.optimise_squad(
        case["pool"], budget=case["budget"], max_per_team=3,
        bench_weight=BENCH_WEIGHT, iterations=iterations, seed=seed)
    if not best:
        return None
    mine, xi = S.best_xi(case["mine"]), S.best_xi(best, bench_weight=BENCH_WEIGHT)
    my_score, new = mine.score if mine else 0.0, {p["id"] for p in best}
    return {"xi": xi, "cost": sum(p["cost"] for p in best), "my_score": my_score,
            "gain": xi.score - my_score,
            "bench_share": BENCH_WEIGHT * sum(p["proj"] for p in xi.bench),
            "out": [i for i in case["squad"] if i not in new],
            "in": [p["id"] for p in best if p["id"] not in set(case["squad"])]}


def verdict(chip, gain):
    """Whether the Wildcard is worth playing, in one or two sentences."""
    if chip and not C.held(chip):
        return (f"no Wildcard to play ({chip}). Read this as where the "
                "squad could head.")
    if gain < 0.25:
        return ("your squad is already close to optimal on this "
                "projection -- save the chip.")
    if gain < 1.0:
        return ("small edge. A free transfer may capture most of it; "
                "hold the chip unless it expires.")
    return ("a Wildcard is worth real points on this projection. "
            "Check the chip expiry in ./weekly status before playing it.")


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
    entry = a.entry
    if entry is None:
        fp = os.path.join(ROOT, ".fpl.json")
        entry = json.load(open(fp))["entry_id"] if os.path.exists(fp) else 1454612
    state = load_squad(entry)
    squad_ids, bank, _purchases, meta = state
    case = prepare(boot, fixtures, state, a.gw, a.horizon)
    gw, proj, budget, sell = case["gw"], case["proj"], case["budget"], case["sell"]
    found = search(case, a.iterations, a.seed)
    if found is None:
        print("could not build a legal squad inside the budget", file=sys.stderr)
        return 1
    xi, cost, gain = found["xi"], found["cost"], found["gain"]

    frm = "-".join(str(n) for n in xi.formation)
    print(f"GW{gw}-{gw + a.horizon - 1} avg pts/GW | budget £{budget / 10:.1f}m "
          f"(squad £{case['value'] / 10:.1f}m + bank £{bank / 10:.1f}m)")
    print(f"fixtures: mean P(CS) {case['mean_cs']:.3f}, mean lambda {case['mean_lam']:.2f} | "
          f"state: {meta.get('source')}")

    by_id = {p["id"]: p for p in xi.xi + xi.bench}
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
    print(f"projected {xi.score:.2f}/GW  vs your squad {found['my_score']:.2f}/GW"
          f"  ->  {gain:+.2f}/GW over {a.horizon} GWs = {gain * a.horizon:+.1f} pts")

    # --- what changes ---------------------------------------------------------
    out_ids, in_ids = found["out"], found["in"]
    if out_ids:
        print(f"\n{len(in_ids)} changes if you wildcard:")
        for i in out_ids:
            print(f"  OUT {el[i]['web_name']:<16}{short[el[i]['team']]:<5}"
                  f"{S.POS_NAME[el[i]['element_type']]:<5}"
                  f"£{sell[i] / 10:>5.1f}m  proj {proj.get(i, 0.0):>5.2f}")
        for i in in_ids:
            p = by_id[i]
            print(f"  IN  {el[i]['web_name']:<16}{short[p['club']]:<5}"
                  f"{S.POS_NAME[p['pos']]:<5}"
                  f"£{p['cost'] / 10:>5.1f}m  proj {p['proj']:>5.2f}")

    if a.free_hit:
        print(f"\nFree Hit is worth the same {gain:+.2f}/GW this week "
              f"({gain:.2f} pts on the single gameweek, before hits).")
        print("  a Wildcard keeps that edge; a Free Hit rents it for one GW.")

    print(f"\nVERDICT: {verdict(case['chip'], gain)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
