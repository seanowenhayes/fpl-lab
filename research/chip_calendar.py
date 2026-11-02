#!/usr/bin/env python3
"""Chip calendar: which gameweek to play Triple Captain and Free Hit.

Reads the live squad from cache/my-team.json, projects every gameweek in the
chip window with the ratings model, and scores each week for:

  Triple Captain  extra points = the captain's projected score (3x instead of 2x)
  Free Hit        gain = best XI money can buy - best XI you already own

Two structural facts this dataset forces on us:
  * no blank and no double gameweeks anywhere (all 38 GWs have 10 fixtures),
    so Free Hit has no ceiling to exploit -- it is a fixture upgrade only.
  * chips come in two sets. The current ones stop at GW19 and do NOT roll over,
    so an unplayed TC/FH is lost at GW19 rather than saved.

Usage:
    python3 research/chip_calendar.py [--from 8] [--to 19]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fernandes_2for1 as F
import squad as S
from fernandes_2for1 import (GK, DEF, MID, FWD, get, project, load_squad,
                             best_xi_detail)


def best_free_squad(proj, el, budget, iterations=4000, seed=7):
    """Best legal 15 a Free Hit could own, then the best XI + captain from it.

    A Free Hit still has to name 15 players inside the budget, so the four bench
    slots cost money. Pricing an unconstrained XI overstates the chip.
    """
    players = [{"id": i, "pos": el[i]["element_type"], "club": el[i]["team"],
                "cost": el[i]["now_cost"], "proj": p}
               for i, p in proj.items() if p > 0]
    squad, _ = S.optimise_squad(players, budget=budget, max_per_team=3,
                                bench_weight=0.15, iterations=iterations, seed=seed)
    xi = S.best_xi(squad, bench_weight=0.15)
    return (xi.score if xi else 0.0), [p["id"] for p in squad]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", type=int, default=None,
                    help="first gameweek (default: the next one)")
    ap.add_argument("--to", dest="end", type=int, default=None,
                    help="last gameweek (default: 19, when the first chip set expires)")
    a = ap.parse_args()

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    F._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}

    if a.start is None:
        a.start = next(e["id"] for e in boot["events"] if e["is_next"])
    if a.end is None:
        a.end = max(a.start, 19)

    entry = json.load(open(os.path.join(os.path.dirname(HERE), ".fpl.json")))["entry_id"]
    squad, bank, purchases, meta = load_squad(entry)
    budget = sum(el[i]["now_cost"] for i in squad) + bank

    chips = meta.get("chips") or {}
    live = {k: v for k, v in chips.items() if "available" in str(v)}
    print(f"chip window GW{a.start}-{a.end} | chips available: {sorted(live)}")
    print(f"squad £{sum(el[i]['now_cost'] for i in squad)/10:.1f}m + bank "
          f"£{bank/10:.1f}m = £{budget/10:.1f}m FH budget\n")

    rows = []
    for gw in range(a.start, a.end + 1):
        proj, fx, _, mcs, ml, css, lams = project(boot, fixtures, gw)
        xi = best_xi_detail(squad, proj)
        mine = xi.score if xi else 0.0
        cap_i = xi.captain["id"] if xi else max(squad, key=lambda i: proj[i])
        free_score, _free_squad = best_free_squad(proj, el, budget, seed=1000 + gw)
        rows.append({
            "gw": gw,
            "cap": el[cap_i]["web_name"], "cap_p": proj[cap_i],
            "mine": mine, "free": free_score, "fh": free_score - mine,
            "mean_cs": mcs, "mean_lam": ml,
        })

    rows_tc = sorted(rows, key=lambda r: -r["cap_p"])
    rows_fh = sorted(rows, key=lambda r: -r["fh"])

    print(f"{'GW':>3} {'captain':<14}{'cap proj':>9}{'TC extra':>9}"
          f"{'your XI':>9}{'FH XI':>8}{'FH gain':>9}")
    for r in rows:
        print(f"{r['gw']:>3} {r['cap']:<14}{r['cap_p']:>9.2f}{r['cap_p']:>9.2f}"
              f"{r['mine']:>9.2f}{r['free']:>8.2f}{r['fh']:>9.2f}")

    best_tc = rows_tc[0]
    best_fh = rows_fh[0]

    # chips cannot share a gameweek, so pick the best non-colliding pair
    pair = max(((t, f) for t in rows for f in rows if t["gw"] != f["gw"]),
               key=lambda p: p[0]["cap_p"] + p[1]["fh"])
    naive = best_tc["cap_p"] + best_fh["fh"]
    print(f"TRIPLE CAPTAIN -> GW{best_tc['gw']} on {best_tc['cap']} "
          f"(+{best_tc['cap_p']:.2f} pts)")
    print(f"FREE HIT -> GW{best_fh['gw']} (+{best_fh['fh']:.2f} pts over your own XI)")
    if best_tc["gw"] == best_fh["gw"]:
        t, f = pair
        print(f"\n  both peak in GW{best_tc['gw']} -- one chip per gameweek, so the best"
              f" non-colliding split is:")
        print(f"    FREE HIT  GW{f['gw']}  (+{f['fh']:.2f})")
        print(f"    TRIPLE C GW{t['gw']}  on {t['cap']} (+{t['cap_p']:.2f})")
        print(f"    total {t['cap_p'] + f['fh']:.2f} vs {naive:.2f} if they could stack "
              f"(gain {t['cap_p'] + f['fh'] - naive:+.2f})")

    print(f"\n  TC spread across the window: {min(r['cap_p'] for r in rows):.2f} - "
          f"{max(r['cap_p'] for r in rows):.2f} (mean "
          f"{sum(r['cap_p'] for r in rows)/len(rows):.2f})")
    print(f"  FH spread: {min(r['fh'] for r in rows):+.2f} to "
          f"{max(r['fh'] for r in rows):+.2f}")
    print("  -> FH is far more week-sensitive than TC here; time the Free Hit,")
    print("     and take the best captain fixture available for the TC.")

    # who you would actually want wearing the armband in the TC week
    proj, *_ = project(boot, fixtures, pair[0]["gw"])
    top = sorted((i for i in proj if proj[i] > 0), key=lambda i: -proj[i])[:6]
    print(f"\n  best TC targets in GW{pair[0]['gw']} (you have {meta.get('ft')} FT):")
    for i in top:
        e = el[i]
        owned = " *owned" if i in squad else ""
        print(f"    {e['web_name']:<16}{short[e['team']]:<4}£{e['now_cost']/10:>5.1f}m "
              f"{proj[i]:>5.2f}{owned}")


if __name__ == "__main__":
    main()
