#!/usr/bin/env python3
"""Price every legal 1- and 2-transfer move over the next N gameweeks.

Projects every squad variant reachable by no transfer, one transfer, or two
(the 2-for-1), picks the best legal XI and captain for each, ranks by projected
points net of hits. This is a list of alternatives to look through; the verdict
is research/planner.py, which beat this rule in the decision replay.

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
import projection as P  # noqa: E402
import squad as S  # noqa: E402
from projection import (GK, DEF, MID, FWD, POS_NAME, SQUAD_SHAPE,  # noqa: E402
                        build_ratings, get, load_squad, project_horizon)


def break_even(hits, gain):
    """Gameweeks for a move gaining ``gain``/GW (before the hit) to repay it."""
    return 4.0 * hits / gain if gain > 0 else float("inf")


def prepare(boot, fixtures, state, gw=None, horizon=4):
    """Everything :func:`search` needs. Fast; searches nothing.

    ``state`` is what `projection.load_squad` returns. ``proj0`` is the
    projection without recent form, to show how much a move rests on it.
    """
    gw = gw or next(e["id"] for e in boot["events"] if e["is_next"])
    gws = list(range(gw, gw + horizon))
    proj, mean_cs, mean_lam = project_horizon(boot, fixtures, gws)
    # passed in, not set on the module: another page may be projecting right now
    proj0, _, _ = project_horizon(boot, fixtures, gws,
                                  P.current_params(form_blend=0.0))
    squad, bank, purchases, meta = state
    el = P.slim(boot)
    return {"gw": gw, "horizon": horizon, "el": el, "proj": proj, "proj0": proj0,
            "squad": squad, "bank": bank, "ft": meta.get("ft"),
            "sell": P.selling_prices(squad, el, purchases, meta),
            "mean_cs": mean_cs, "mean_lam": mean_lam}


def search(case, singles=3, doubles=12):
    """Price every move for a :func:`prepare` case, best first. Takes seconds.

    Returns the score of no transfer (``base``), the ``best`` option of all and
    the top ``singles`` and ``doubles``. An option has ``out`` and ``in`` (ids),
    ``points`` per gameweek before hits, ``gain`` per gameweek after them,
    ``hits`` and ``net`` (money spent, in 0.1m).
    """
    el, proj, squad, bank = case["el"], case["proj"], case["squad"], case["bank"]
    sell, span = case["sell"], max(case["horizon"], 1)
    pos = {i: e["element_type"] for i, e in el.items()}

    def score(ids, points=proj):
        return S.score_ids(ids, points, pos)

    # Any squad member can be the one sold. Rank by projection, take the
    # weakest few as the primary "out" so this still finds a 2-for-1 when the
    # obvious premium is already gone.
    targets = sorted(squad, key=lambda i: proj[i])[:4]
    base = score(squad)

    def legal(ids):
        c = {}
        for i in ids:
            c[el[i]["team"]] = c.get(el[i]["team"], 0) + 1
        if max(c.values()) > 3:
            return False
        pc = {}
        for i in ids:
            pc[pos[i]] = pc.get(pos[i], 0) + 1
        return all(pc.get(p, 0) == n for p, n in SQUAD_SHAPE.items())

    pool = {}
    for p in (GK, DEF, MID, FWD):
        cand = [i for i in el if pos[i] == p and i not in squad and proj[i] > 0]
        cand.sort(key=lambda i: -proj[i])
        pool[p] = cand[:60]

    options = []
    seen = set()

    def consider(outs, ins):
        net = sum(el[i]["now_cost"] for i in ins) - sum(sell[i] for i in outs)
        if net > bank:
            return
        ids = [x for x in squad if x not in outs] + list(ins)
        key = (frozenset(outs), frozenset(ins))
        if key in seen or not legal(ids):
            return
        seen.add(key)
        # A move that needs more transfers than you have free ones costs -4 each.
        # Rank on points net of hits, not raw points, or a -8 double move looks
        # as good as a free one.
        hits = 0 if case["ft"] is None else max(0, len(outs) - case["ft"])
        points = score(ids)
        options.append({"out": outs, "in": ins, "points": points, "net": net,
                        "hits": hits, "gain": points - 4.0 * hits / span - base})

    consider((), ())
    for target in targets:
        for i in pool[pos[target]]:
            consider((target,), (i,))
        for out2 in [x for x in squad if x != target]:
            for i in pool[pos[target]]:
                for j in pool[pos[out2]]:
                    if j != i:
                        consider((target, out2), (i, j))

    # prefer points, then prefer freeing money (a tie that costs less is better)
    options.sort(key=lambda o: (-(o["points"] - 4.0 * o["hits"] / span), o["net"]))
    best = options[0]
    ids = [x for x in squad if x not in best["out"]] + list(best["in"])
    return {"base": base, "targets": targets, "best": best, "squad": ids,
            "gross": best["points"] - base,
            "gross_without_form": score(ids, case["proj0"]) - score(squad, case["proj0"]),
            "singles": [o for o in options if len(o["out"]) == 1][:singles],
            "doubles": [o for o in options if len(o["out"]) == 2][:doubles]}


def form_share(found):
    """How much of the best move's gain is recent form, or None if it hardly gains."""
    if not found["best"]["out"] or abs(found["gross"]) <= 0.3:
        return None
    return ("most of it" if abs(found["gross_without_form"] / found["gross"]) < 0.5
            else "only some of it")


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

    state = load_squad(entry)
    squad, bank, _purchases, meta = state
    case = prepare(boot, fixtures, state, gw, a.horizon)
    proj = case["proj"]
    found = search(case, doubles=a.top)
    horizon = f"GW{gw}-{gw + a.horizon - 1}"

    src = meta["source"]
    if meta["updated"]:
        print(f"state: {src} @ {meta['updated'][:19]}  "
              f"| FT {meta['ft']} | chips left: "
              f"{[k for k, v in C.in_gameweek(meta['chips'], boot['chips'], gw).items() if C.held(v)]}")
    else:
        print(f"state: {src}  -- run a browser snapshot before trusting this")
    print(f"{horizon} avg pts/GW | squad {sum(el[i]['now_cost'] for i in squad)/10:.1f}m"
          f" | bank {bank/10:.1f}m | mean P(CS) {case['mean_cs']:.3f}"
          f" | mean lambda {case['mean_lam']:.2f}")
    print(f"weakest by projection: "
          + ", ".join(f"{el[t]['web_name']} {proj[t]:.2f}" for t in found["targets"]) + "\n")

    def label(o):
        if not o["out"]:
            return "no transfer"
        return "  ".join(f"{word} " + "+".join(el[i]["web_name"] for i in o[side])
                         for word, side in (("OUT", "out"), ("IN", "in")))

    def show(title, options):
        print(f"\n--- {title} ---")
        print(f"{'':<3}{'avg pts':>8}{'vs now':>8}{'hit':>5}{'net £':>8}  move")
        for n, o in enumerate(options, 1):
            print(f"{n:<3}{o['points']:>8.2f}{o['gain']:>+8.2f}{-4 * o['hits']:>5}"
                  f"{o['net']/10:>+8.1f}  {label(o)}")

    show("baseline (no transfer)", [{"out": (), "in": (), "points": found["base"],
                                     "gain": 0.0, "hits": 0, "net": 0}])
    show("best single transfer", found["singles"])
    show(f"best 2-for-1 ({horizon})", found["doubles"])

    # ---- detail on the winner (already ranked net of any hit)
    best, hits = found["best"], found["best"]["hits"]
    print(f"\n=== Best move: {label(best)} (net {best['net']/10:+.1f}m, {hits} hits) ===")
    for word, side in (("IN ", "in"), ("OUT", "out")):
        for x in best[side]:
            e = el[x]
            print(f"  {word} {e['web_name']:<14} {short[e['team']]:<4} "
                  f"{POS_NAME[e['element_type']]:<4} £{e['now_cost']/10:>4.1f}m  "
                  f"proj {proj[x]:>4.2f}/GW  own {float(e['selected_by_percent']):>4.1f}%")
    ranked = sorted(found["squad"], key=lambda x: -proj[x])
    print(f"  captain: {el[ranked[0]]['web_name']} (proj {proj[ranked[0]]:.2f})")
    print(f"  XI: " + ", ".join(el[x]["web_name"] for x in ranked[:11] if proj[x] > 0))

    # ---- how much of the recommendation rests on recent form? ---------------
    share = form_share(found)
    if share:
        print(f"\nrobustness: with the form blend off this move is "
              f"{found['gross_without_form']:+.2f}/GW "
              f"(vs {found['gross']:+.2f}) -- {share} is last-5-gameweek form.")
        print("  form is the least reliable input here; --form-blend 0 shows the "
              "fixtures-only view.")

    if hits:
        print(f"\ncosts -{4 * hits}: repaid after {break_even(hits, found['gross']):.1f} GWs, "
              f"net {best['gain'] * a.horizon:+.1f} pts over {a.horizon} GWs.")
    print("\nThese are alternatives, not the verdict: ./weekly transfers gives that.")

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
