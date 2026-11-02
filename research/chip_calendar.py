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
from fernandes_2for1 import (GK, DEF, MID, FWD, get, project, load_squad,
                             best_xi_detail)


def best_free_xi(proj, cost, club, budget, cap=3):
    """Best legal XI from the whole player pool under budget and a per-club cap.

    Greedy by projected points, then single-swap improvement. Not guaranteed
    optimal, but stable week-to-week, which is all a calendar needs.
    """
    cand = {}
    for p in (GK, DEF, MID, FWD):
        ids = [i for i in proj if proj[i] > 0]
        ids.sort(key=lambda i: -proj[i])
        cand[p] = [i for i in ids if F._IDX[i] == p][:45]

    best = None
    for dcount in range(3, 6):
        for mcount in range(2, 6):
            fcount = 10 - dcount - mcount
            if not (1 <= fcount <= 3):
                continue
            need = {GK: 1, DEF: dcount, MID: mcount, FWD: fcount}
            picks, spent, clubs = [], 0, {}

            # fill greedily by projected points, respecting every constraint
            for p, n in need.items():
                taken = 0
                for i in cand[p]:
                    if taken >= n:
                        break
                    if i in picks:
                        continue
                    if clubs.get(club[i], 0) >= cap:
                        continue
                    if spent + cost[i] > budget:
                        continue
                    picks.append(i)
                    spent += cost[i]
                    clubs[club[i]] = clubs.get(club[i], 0) + 1
                    taken += 1
            if len(picks) != 11:
                continue
            # single-swap improvement
            improved = True
            while improved:
                improved = False
                for out in list(picks):
                    for p in need:
                        if F._IDX[out] != p:
                            continue
                        for i in cand[p]:
                            if i in picks:
                                continue
                            if clubs.get(club[i], 0) + (1 if club[i] != club[out] else 0) > cap:
                                continue
                            if spent - cost[out] + cost[i] > budget:
                                continue
                            if proj[i] <= proj[out]:
                                continue
                            picks[picks.index(out)] = i
                            spent += cost[i] - cost[out]
                            clubs[club[out]] -= 1
                            clubs[club[i]] = clubs.get(club[i], 0) + 1
                            improved = True
                            break
                        if improved:
                            break
                    if improved:
                        break
            score = sum(proj[i] for i in picks)
            if best is None or score > best[0]:
                best = (score, list(picks))
    return best if best else (0.0, [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", type=int, default=8)
    ap.add_argument("--to", dest="end", type=int, default=19)
    a = ap.parse_args()

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    F._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}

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
        free_score, free_xi = best_free_xi(proj, {i: el[i]["now_cost"] for i in el},
                                           {i: el[i]["team"] for i in el}, budget)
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
    print(f"\n  best TC targets in GW{pair[0]['gw']} (buyable with your 3 FTs):")
    for i in top:
        e = el[i]
        owned = " *owned" if i in squad else ""
        print(f"    {e['web_name']:<16}{short[e['team']]:<4}£{e['now_cost']/10:>5.1f}m "
              f"{proj[i]:>5.2f}{owned}")


if __name__ == "__main__":
    main()
