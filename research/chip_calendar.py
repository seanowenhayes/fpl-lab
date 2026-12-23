#!/usr/bin/env python3
"""Chip calendar: which gameweek to play Triple Captain and Free Hit.

Reads the live squad from cache/my-team.json, projects every gameweek in the
chip window with the ratings model, and scores each week for:

  Triple Captain  extra points = the captain's projected score (3x instead of 2x)
  Free Hit        gain = best XI money can buy - best XI you already own

Two structural facts this dataset forces on us:
  * no blank and no double gameweeks anywhere (all 38 GWs have 10 fixtures),
    so Free Hit has no ceiling to exploit -- it is a fixture upgrade only.
  * chips come in two sets, GW1-19 and GW20-38 (read from bootstrap `chips`).
    They do NOT roll over: an unplayed TC/FH is lost when its set ends.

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

import chips as C
import projection as F
import squad as S
from projection import (GK, DEF, MID, FWD, get, project, load_squad,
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
                    help="last gameweek (default: when the current chip set expires)")
    a = ap.parse_args()

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    F._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}

    if a.start is None:
        a.start = next(e["id"] for e in boot["events"] if e["is_next"])
    if a.end is None:
        a.end = C.window_end(boot["chips"], a.start)

    entry = json.load(open(os.path.join(os.path.dirname(HERE), ".fpl.json")))["entry_id"]
    squad, bank, purchases, meta = load_squad(entry)
    # what the squad sells for, not what it would cost to buy
    selling = meta.get("selling") or {}
    value = sum(selling.get(i) or F.sell_price(el[i]["now_cost"], purchases.get(i))
                for i in squad)
    budget = value + bank

    chips = C.in_gameweek(meta.get("chips"), boot["chips"], a.start)
    live = {k: v for k, v in chips.items() if C.held(v)}
    tc_live, fh_live = "3xc" in live, "freehit" in live
    print(f"chip window GW{a.start}-{a.end} | chips available: {sorted(live)}")
    if not (tc_live or fh_live):
        print("  Triple Captain and Free Hit are both used -- nothing to time.")
        return
    print(f"squad £{value / 10:.1f}m (selling) + bank "
          f"£{bank/10:.1f}m = £{budget/10:.1f}m FH budget\n")

    rows = []
    for gw in range(a.start, a.end + 1):
        proj, fx, _, mcs, ml, css, lams = project(boot, fixtures, gw)
        xi = best_xi_detail(squad, proj)
        mine = xi.score if xi else 0.0
        cap_i = xi.captain["id"] if xi else max(squad, key=lambda i: proj[i])
        if fh_live:
            free_score, _free_squad = best_free_squad(proj, el, budget, seed=1000 + gw)
        else:
            free_score = mine
        rows.append({
            "gw": gw,
            "cap": el[cap_i]["web_name"], "cap_p": proj[cap_i],
            "mine": mine, "free": free_score, "fh": free_score - mine,
            "mean_cs": mcs, "mean_lam": ml,
        })

    hdr = f"{'GW':>3} {'captain':<14}{'cap proj':>9}"
    if tc_live:
        hdr += f"{'TC extra':>9}"
    hdr += f"{'your XI':>9}"
    if fh_live:
        hdr += f"{'FH XI':>8}{'FH gain':>9}"
    print(hdr)
    for r in rows:
        line = f"{r['gw']:>3} {r['cap']:<14}{r['cap_p']:>9.2f}"
        if tc_live:
            line += f"{r['cap_p']:>9.2f}"
        line += f"{r['mine']:>9.2f}"
        if fh_live:
            line += f"{r['free']:>8.2f}{r['fh']:>9.2f}"
        print(line)

    # A "blocked" chip is held but another chip is active in the coming GW,
    # so it can only be played from the week after.
    def window(chip):
        if str(chips.get(chip)).startswith("blocked"):
            return [r for r in rows if r["gw"] != a.start]
        return rows

    tc_rows, fh_rows = window("3xc"), window("freehit")
    if (tc_live and not tc_rows) or (fh_live and not fh_rows):
        print("  no gameweek left in the window for the remaining chip(s)")
        return
    best_tc = max(tc_rows, key=lambda r: r["cap_p"]) if tc_live else None
    best_fh = max(fh_rows, key=lambda r: r["fh"]) if fh_live else None

    if best_tc:
        print(f"TRIPLE CAPTAIN -> GW{best_tc['gw']} on {best_tc['cap']} "
              f"(+{best_tc['cap_p']:.2f} pts)")
    else:
        print(f"TRIPLE CAPTAIN -> used ({chips.get('3xc')})")
    if best_fh:
        print(f"FREE HIT -> GW{best_fh['gw']} (+{best_fh['fh']:.2f} pts over your own XI)")
        if str(chips.get("freehit")).startswith("blocked"):
            print(f"  (blocked in GW{a.start}: another chip is active that week)")
    else:
        print(f"FREE HIT -> used ({chips.get('freehit')})")

    tc_gw = best_tc["gw"] if best_tc else None
    if best_tc and best_fh and best_tc["gw"] == best_fh["gw"]:
        # chips cannot share a gameweek, so pick the best non-colliding pair
        t, f = max(((t, f) for t in tc_rows for f in fh_rows if t["gw"] != f["gw"]),
                   key=lambda p: p[0]["cap_p"] + p[1]["fh"])
        naive = best_tc["cap_p"] + best_fh["fh"]
        tc_gw = t["gw"]
        print(f"\n  both peak in GW{best_tc['gw']} -- one chip per gameweek, so the best"
              f" non-colliding split is:")
        print(f"    FREE HIT  GW{f['gw']}  (+{f['fh']:.2f})")
        print(f"    TRIPLE C GW{t['gw']}  on {t['cap']} (+{t['cap_p']:.2f})")
        print(f"    total {t['cap_p'] + f['fh']:.2f} vs {naive:.2f} if they could stack "
              f"(gain {t['cap_p'] + f['fh'] - naive:+.2f})")

    if tc_live:
        print(f"\n  TC spread across the window: {min(r['cap_p'] for r in tc_rows):.2f} - "
              f"{max(r['cap_p'] for r in tc_rows):.2f} (mean "
              f"{sum(r['cap_p'] for r in tc_rows)/len(tc_rows):.2f})")
    if fh_live:
        print(f"  FH spread: {min(r['fh'] for r in fh_rows):+.2f} to "
              f"{max(r['fh'] for r in fh_rows):+.2f}")
    if tc_live and fh_live:
        print("  -> FH is far more week-sensitive than TC here; time the Free Hit,")
        print("     and take the best captain fixture available for the TC.")

    if tc_live:
        # who you would actually want wearing the armband in the TC week
        proj, *_ = project(boot, fixtures, tc_gw)
        top = sorted((i for i in proj if proj[i] > 0), key=lambda i: -proj[i])[:6]
        print(f"\n  best TC targets in GW{tc_gw} (you have {meta.get('ft')} FT):")
        for i in top:
            e = el[i]
            owned = " *owned" if i in squad else ""
            print(f"    {e['web_name']:<16}{short[e['team']]:<4}£{e['now_cost']/10:>5.1f}m "
                  f"{proj[i]:>5.2f}{owned}")

if __name__ == "__main__":
    main()
