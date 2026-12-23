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
from projection import get, project, load_squad


def best_free_squad(proj, el, budget, iterations=4000, seed=7):
    """Best legal 15 a Free Hit could own, then the best XI + captain from it.

    A Free Hit still has to name 15 players inside the budget, so the four bench
    slots cost money. Pricing an unconstrained XI overstates the chip.

    Returns (score, ids, bench share): the score includes the bench share, which
    is 15% of the bench's points.
    """
    players = [{"id": i, "pos": el[i]["element_type"], "club": el[i]["team"],
                "cost": el[i]["now_cost"], "proj": p}
               for i, p in proj.items() if p > 0]
    squad, _ = S.optimise_squad(players, budget=budget, max_per_team=3,
                                bench_weight=0.15, iterations=iterations, seed=seed)
    xi = S.best_xi(squad, bench_weight=0.15)
    return ((xi.score if xi else 0.0), [p["id"] for p in squad],
            0.15 * sum(p["proj"] for p in xi.bench) if xi else 0.0)


def prepare(boot, fixtures, state, start=None, end=None):
    """Everything :func:`calendar` needs. ``state`` is what `load_squad` returns.

    ``start`` defaults to the next gameweek, ``end`` to the last one of the
    chip set in play then.
    """
    if start is None:
        start = next(e["id"] for e in boot["events"] if e["is_next"])
    if end is None:
        end = C.window_end(boot["chips"], start)
    squad, bank, purchases, meta = state
    el = F.slim(boot)
    # what the squad sells for, not what it would cost to buy
    value = sum(F.selling_prices(squad, el, purchases, meta).values())
    chips = C.in_gameweek(meta.get("chips"), boot["chips"], start)
    timed = any(C.held(chips.get(k, "")) for k in ("3xc", "freehit"))
    return {"start": start, "end": end, "el": el, "squad": squad, "bank": bank,
            "value": value, "budget": value + bank, "chips": chips,
            "proj": {gw: project(boot, fixtures, gw)[0]
                     for gw in range(start, end + 1)} if timed else {}}


def calendar(case):
    """Score every gameweek for each chip still held. A Free Hit takes a while.

    ``rows`` has one entry per gameweek: ``tc`` is what a Triple Captain adds and
    ``fh`` what a Free Hit adds (None when that chip is gone). ``tc_rows`` and
    ``fh_rows`` are the weeks each can be played, and ``best_tc`` and ``best_fh``
    the best of them. ``fh`` counts a share of the Free Hit bench
    (``bench_share``, in points) and none of yours. When both are best in one week, ``split`` is the best pair
    of different weeks. ``tc_week`` is the week a Triple Captain should go.
    """
    el, squad, chips, start = case["el"], case["squad"], case["chips"], case["start"]
    tc_live, fh_live = (C.held(chips.get(k, "")) for k in ("3xc", "freehit"))
    pos = {i: e["element_type"] for i, e in el.items()}
    rows = []
    for gw, proj in case["proj"].items():
        xi = S.best_xi([{"id": i, "pos": pos[i], "proj": proj.get(i, 0.0)}
                        for i in squad])
        mine = xi.score if xi else 0.0
        cap = xi.captain["id"] if xi else max(squad, key=lambda i: proj.get(i, 0.0))
        free = bench = None
        if fh_live:
            free, _ids, bench = best_free_squad(proj, el, case["budget"], seed=1000 + gw)
        rows.append({"gw": gw, "captain": cap, "mine": mine, "free": free,
                     "cap_p": proj.get(cap, 0.0),
                     "tc": proj.get(cap, 0.0) if tc_live else None,
                     "fh": free - mine if fh_live else None, "bench_share": bench})

    # A "blocked" chip is held but another chip is active in the coming GW,
    # so it can only be played from the week after.
    def window(chip, live):
        if not live:
            return []
        if str(chips.get(chip)).startswith("blocked"):
            return [r for r in rows if r["gw"] != start]
        return rows

    tc_rows, fh_rows = window("3xc", tc_live), window("freehit", fh_live)
    best_tc = max(tc_rows, key=lambda r: r["tc"], default=None)
    best_fh = max(fh_rows, key=lambda r: r["fh"], default=None)
    split = None
    if best_tc and best_fh and best_tc["gw"] == best_fh["gw"]:
        # chips cannot share a gameweek, so pick the best non-colliding pair
        split = max(((t, f) for t in tc_rows for f in fh_rows if t["gw"] != f["gw"]),
                    key=lambda p: p[0]["tc"] + p[1]["fh"], default=None)
    tc_week = (split[0] if split else best_tc)["gw"] if best_tc else None
    return {"rows": rows, "tc_live": tc_live, "fh_live": fh_live,
            "tc_rows": tc_rows, "fh_rows": fh_rows, "best_tc": best_tc,
            "best_fh": best_fh, "split": split, "tc_week": tc_week}


def captain_targets(case, gw, limit=6):
    """The players with the highest projections in one gameweek of the case."""
    proj = case["proj"][gw]
    return sorted((i for i in proj if proj[i] > 0), key=lambda i: -proj[i])[:limit]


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

    entry = json.load(open(os.path.join(os.path.dirname(HERE), ".fpl.json")))["entry_id"]
    state = load_squad(entry)
    squad, meta = state[0], state[3]
    case = prepare(boot, fixtures, state, a.start, a.end)
    chips, start = case["chips"], case["start"]
    live = {k: v for k, v in chips.items() if C.held(v)}
    print(f"chip window GW{start}-{case['end']} | chips available: {sorted(live)}")
    if not ("3xc" in live or "freehit" in live):
        print("  Triple Captain and Free Hit are both used -- nothing to time.")
        return
    print(f"squad £{case['value'] / 10:.1f}m (selling) + bank "
          f"£{case['bank']/10:.1f}m = £{case['budget']/10:.1f}m FH budget\n")

    got = calendar(case)
    rows, tc_live, fh_live = got["rows"], got["tc_live"], got["fh_live"]

    hdr = f"{'GW':>3} {'captain':<14}{'cap proj':>9}"
    if tc_live:
        hdr += f"{'TC extra':>9}"
    hdr += f"{'your XI':>9}"
    if fh_live:
        hdr += f"{'FH XI':>8}{'FH gain':>9}"
    print(hdr)
    for r in rows:
        line = f"{r['gw']:>3} {el[r['captain']]['web_name']:<14}{r['cap_p']:>9.2f}"
        if tc_live:
            line += f"{r['cap_p']:>9.2f}"
        line += f"{r['mine']:>9.2f}"
        if fh_live:
            line += f"{r['free']:>8.2f}{r['fh']:>9.2f}"
        print(line)

    tc_rows, fh_rows = got["tc_rows"], got["fh_rows"]
    if (tc_live and not tc_rows) or (fh_live and not fh_rows):
        print("  no gameweek left in the window for the remaining chip(s)")
        return
    best_tc, best_fh = got["best_tc"], got["best_fh"]

    if best_tc:
        print(f"TRIPLE CAPTAIN -> GW{best_tc['gw']} on {el[best_tc['captain']]['web_name']} "
              f"(+{best_tc['cap_p']:.2f} pts)")
    else:
        print(f"TRIPLE CAPTAIN -> used ({chips.get('3xc')})")
    if best_fh:
        print(f"FREE HIT -> GW{best_fh['gw']} (+{best_fh['fh']:.2f} pts over your own XI)")
        if str(chips.get("freehit")).startswith("blocked"):
            print(f"  (blocked in GW{start}: another chip is active that week)")
    else:
        print(f"FREE HIT -> used ({chips.get('freehit')})")

    if got["split"]:
        t, f = got["split"]
        naive = best_tc["cap_p"] + best_fh["fh"]
        print(f"\n  both peak in GW{best_tc['gw']} -- one chip per gameweek, so the best"
              f" non-colliding split is:")
        print(f"    FREE HIT  GW{f['gw']}  (+{f['fh']:.2f})")
        print(f"    TRIPLE C GW{t['gw']}  on {el[t['captain']]['web_name']} (+{t['cap_p']:.2f})")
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
        tc_gw = got["tc_week"]
        proj, top = case["proj"][tc_gw], captain_targets(case, tc_gw)
        print(f"\n  best TC targets in GW{tc_gw} (you have {meta.get('ft')} FT):")
        for i in top:
            e = el[i]
            owned = " *owned" if i in squad else ""
            print(f"    {e['web_name']:<16}{short[e['team']]:<4}£{e['now_cost']/10:>5.1f}m "
                  f"{proj[i]:>5.2f}{owned}")

if __name__ == "__main__":
    main()
