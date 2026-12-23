#!/usr/bin/env python3
"""Price every legal 1- and 2-transfer move over the next N gameweeks.

Projects every squad variant reachable by no transfer, one transfer, or two
(the 2-for-1), picks the best legal XI and captain for each, ranks by projected
points net of hits, and prints a HOLD / do-it verdict. Formerly
fernandes_2for1.py; the projection model itself is research/projection.py.

Usage:
    python3 research/transfers.py [--entry 1454612] [--gw 8] [--top 12]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import chips as C  # noqa: E402
import journal as J  # noqa: E402
import projection as P  # noqa: E402
from projection import (GK, DEF, MID, FWD, POS_NAME, SQUAD_SHAPE,  # noqa: E402
                        build_ratings, get, load_squad, project_horizon,
                        score_ids, sell_price)


def break_even(hits, gain):
    """Gameweeks for a move gaining ``gain``/GW (before the hit) to repay it."""
    return 4.0 * hits / gain if gain > 0 else float("inf")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--entry", type=int, default=None)
    ap.add_argument("--gw", type=int, default=None)
    ap.add_argument("--horizon", type=int, default=4,
                    help="number of gameweeks to average projections over (default 4)")
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--form-blend", type=float, default=None,
                    help="weight on last-5-GW form, 0-1 (default from backtest)")
    a = ap.parse_args()
    if a.form_blend is not None:
        P.FORM_BLEND = max(0.0, min(1.0, a.form_blend))

    entry = a.entry
    if entry is None:
        fp = os.path.join(os.path.dirname(HERE), ".fpl.json")
        entry = json.load(open(fp))["entry_id"] if os.path.exists(fp) else 1454612

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    gw = a.gw or next(e["id"] for e in boot["events"] if e["is_next"])

    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    P._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}
    _IDX = P._IDX

    proj, mean_cs, mean_lam = project_horizon(boot, fixtures, list(range(gw, gw + a.horizon)))
    squad, bank, purchases, meta = load_squad(entry)
    selling = meta["selling"]

    def sell_of(i):
        return selling.get(i) or sell_price(el[i]["now_cost"], purchases.get(i))
    horizon = f"GW{gw}-{gw + a.horizon - 1}"

    # Any squad member can be the one sold. Rank by projection, take the
    # weakest few as the primary "out" so this still finds a 2-for-1 when the
    # obvious premium is already gone.
    targets = sorted(squad, key=lambda i: proj[i])[:4]

    src = meta["source"]
    if meta["updated"]:
        print(f"state: {src} @ {meta['updated'][:19]}  "
              f"| FT {meta['ft']} | chips left: "
              f"{[k for k, v in C.in_gameweek(meta['chips'], boot['chips'], gw).items() if C.held(v)]}")
    else:
        print(f"state: {src}  -- run a browser snapshot before trusting this")
    print(f"{horizon} avg pts/GW | squad {sum(el[i]['now_cost'] for i in squad)/10:.1f}m"
          f" | bank {bank/10:.1f}m | mean P(CS) {mean_cs:.3f} | mean lambda {mean_lam:.2f}")
    print(f"weakest by projection: "
          + ", ".join(f"{el[t]['web_name']} {proj[t]:.2f}" for t in targets) + "\n")

    club = lambda i: el[i]["team"]
    base_score = score_ids(squad, proj)

    def legal(ids):
        c = {}
        for i in ids:
            c[club(i)] = c.get(club(i), 0) + 1
        if max(c.values()) > 3:
            return False
        pc = {}
        for i in ids:
            pc[_IDX[i]] = pc.get(_IDX[i], 0) + 1
        return all(pc.get(p, 0) == n for p, n in SQUAD_SHAPE.items())

    pool = {}
    for p in (GK, DEF, MID, FWD):
        cand = [e["id"] for e in boot["elements"]
                if e["element_type"] == p and e["id"] not in squad and proj[e["id"]] > 0]
        cand.sort(key=lambda i: -proj[i])
        pool[p] = cand[:60]

    options = [("no transfer", None, None, base_score, 0, (0, (), ()))]
    seen = set()

    for target in targets:
        target_p = sell_of(target)

        # ---- one transfer out
        for i in pool[_IDX[target]]:
            if el[i]["now_cost"] > target_p + bank:
                continue
            ids = [x for x in squad if x != target] + [i]
            if not legal(ids):
                continue
            key = (frozenset([target]), frozenset([i]))
            if key in seen:
                continue
            seen.add(key)
            options.append((f"OUT {el[target]['web_name']}  IN {el[i]['web_name']}",
                            i, None, score_ids(ids, proj), el[i]["now_cost"] - target_p,
                            (1, (target,), (i,))))

        # ---- two transfers out
        for out2 in [x for x in squad if x != target]:
            p2 = _IDX[out2]
            avail2 = target_p + bank + sell_of(out2)
            for i in pool[_IDX[target]]:
                for j in pool[p2]:
                    if j == i or j in squad:
                        continue
                    if el[i]["now_cost"] + el[j]["now_cost"] > avail2:
                        continue
                    ids = [x for x in squad if x not in (target, out2)] + [i, j]
                    if not legal(ids):
                        continue
                    key = (frozenset([target, out2]), frozenset([i, j]))
                    if key in seen:
                        continue
                    seen.add(key)
                    net = (el[i]["now_cost"] + el[j]["now_cost"]
                           - target_p - sell_of(out2))
                    options.append(
                        (f"OUT {el[target]['web_name']}+{el[out2]['web_name']}  "
                         f"IN {el[i]['web_name']}+{el[j]['web_name']}",
                         i, j, score_ids(ids, proj), net, (2, (target, out2), (i, j))))

    # prefer points, then prefer freeing money (a tie that costs less is better)
    # A move that needs more transfers than you have free ones costs -4 each.
    # Rank on points net of hits, not raw points, or a -8 double move looks
    # as good as a free one.
    ft_available = meta.get("ft")

    def hits_for(n_transfers):
        return 0 if ft_available is None else max(0, n_transfers - ft_available)

    def net_score(option):
        return option[3] - 4.0 * hits_for(option[5][0]) / max(a.horizon, 1)

    options.sort(key=lambda o: (-net_score(o), o[4]))

    def show(title, kinds, limit):
        print(f"\n--- {title} ---")
        print(f"{'':<3}{'avg pts':>8}{'vs now':>8}{'hit':>5}{'net £':>8}  move")
        n = 0
        for name, i, j, sc, net, sig in options:
            ntr = sig[0]
            if ntr != kinds:
                continue
            h = hits_for(ntr)
            gain_n = sc - 4.0 * h / max(a.horizon, 1) - base_score
            print(f"{n+1:<3}{sc:>8.2f}{gain_n:>+8.2f}{-4 * h:>5}{net/10:>+8.1f}  {name}")
            n += 1
            if n >= limit:
                break

    show("baseline (no transfer)", 0, 1)
    show("best single transfer", 1, 3)
    show(f"best 2-for-1 ({horizon})", 2, a.top)

    # ---- detail on the winner (already ranked net of any hit)
    best = options[0]
    name, i, j, sc, net, sig = best
    ntr, hits = sig[0], hits_for(sig[0])
    outs, ins = sig[1], sig[2]
    ids = [x for x in squad if x not in outs] + list(ins)
    print(f"\n=== Best move: {name} (net {net/10:+.1f}m, {hits} hits) ===")
    for x in ins:
        e = el[x]
        print(f"  IN  {e['web_name']:<14} {short[e['team']]:<4} {POS_NAME[e['element_type']]:<4} "
              f"£{e['now_cost']/10:>4.1f}m  proj {proj[x]:>4.2f}/GW  own {float(e['selected_by_percent']):>4.1f}%")
    for x in outs:
        e = el[x]
        print(f"  OUT {e['web_name']:<14} {short[e['team']]:<4} {POS_NAME[e['element_type']]:<4} "
              f"£{e['now_cost']/10:>4.1f}m  proj {proj[x]:>4.2f}/GW  own {float(e['selected_by_percent']):>4.1f}%")
    ranked = sorted(ids, key=lambda x: -proj[x])
    print(f"  captain: {el[ranked[0]]['web_name']} (proj {proj[ranked[0]]:.2f})")
    print(f"  XI: " + ", ".join(el[x]["web_name"] for x in ranked[:11] if proj[x] > 0))

    gain = sc - base_score          # gross, before hits
    net_gain = net_score(best) - base_score

    # ---- how much of the recommendation rests on recent form? ---------------
    keep = P.FORM_BLEND
    P.FORM_BLEND = 0.0
    try:
        proj0, _, _ = project_horizon(boot, fixtures, list(range(gw, gw + a.horizon)))
        gain0 = score_ids(ids, proj0) - score_ids(squad, proj0)
    finally:
        P.FORM_BLEND = keep

    if ntr and abs(gain) > 0.3:
        share = "most of it" if abs(gain0 / gain) < 0.5 else "only some of it"
        print(f"\nrobustness: with the form blend off this move is {gain0:+.2f}/GW "
              f"(vs {gain:+.2f}) -- {share} is last-5-gameweek form.")
        print("  form is the least reliable input here; --form-blend 0 shows the "
              "fixtures-only view.")

    take = bool(ntr) and net_gain >= 0.25 and not (gain0 < 0.25 <= gain) \
        and (hits == 0 or break_even(hits, gain) < a.horizon / 2)
    J.record_advice("transfers", gw, {
        "in": list(ins) if take else [], "out": list(outs) if take else [],
        "hits": hits if take else 0})

    if ntr == 0 or net_gain < 0.25:
        print(f"\nVERDICT: HOLD. best net gain is only {net_gain:+.2f}/GW -- not worth a transfer.")
    elif gain0 < 0.25 and gain >= 0.25:
        print(f"\nVERDICT: HOLD for now. The gain is {gain0:+.2f}/GW without the form term, "
              f"so the case rests on a hot streak rather than fixtures or role.")
    elif hits == 0:
        print(f"\nVERDICT: {ntr} transfer(s) on your {ft_available} free -> do it "
              f"({gain:+.2f}/GW over {a.horizon} GWs = {gain * a.horizon:+.1f} pts).")
    else:
        be = break_even(hits, gain)
        verdict = "do it" if be < a.horizon / 2 else "not worth the hit -- wait for free transfers"
        print(f"\nVERDICT: {ntr} transfers but only {ft_available} free -> -{4 * hits}. "
              f"Net {net_gain:+.2f}/GW after the hit = {net_gain * a.horizon:+.1f} pts over "
              f"{a.horizon} GWs; the hit repays in {be:.1f} GWs -> {verdict}.")

    # ---- diagnostics: does the fixture multiplier carry signal this season?
    print("\nDiagnostic: defenders' actual points vs their team's P(CS), GW1-6")
    rat, sh = build_ratings(boot, fixtures)
    xs, ys = [], []
    done = [f for f in fixtures if f["finished"]]
    dpts = {}
    for f in done:
        for side in ("h", "a"):
            dpts[(f["event"], f["team_" + side])] = 0
    # crude: team clean sheets vs projected CS
    cs_by_gw = []
    for f in done:
        lh, la = rat.predict(sh[f["team_h"]], sh[f["team_a"]])
        cs_by_gw.append((f["event"], f["team_h"], f["team_a"],
                         1 if f["team_a_score"] == 0 else 0,
                         1 if f["team_h_score"] == 0 else 0,
                         math.exp(-la), math.exp(-lh)))
    if cs_by_gw:
        px = [r[5] for r in cs_by_gw] + [r[6] for r in cs_by_gw]
        py = [r[3] for r in cs_by_gw] + [r[4] for r in cs_by_gw]
        mx, my = sum(px) / len(px), sum(py) / len(py)
        cov = sum((a - mx) * (b - my) for a, b in zip(px, py))
        sx = math.sqrt(sum((a - mx) ** 2 for a in px))
        sy = math.sqrt(sum((b - my) ** 2 for b in py))
        print(f"  corr(P(CS), clean sheet) = {cov/(sx*sy):+.3f}  on {len(px)} team-fixtures")
    print("  NOTE: forward-looking model; 6 GWs of data. Trust the ranking, not the absolute points.")


if __name__ == "__main__":
    main()
