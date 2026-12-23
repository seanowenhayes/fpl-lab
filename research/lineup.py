#!/usr/bin/env python3
"""Apply the model's XI, armband and bench order to *your* picks.

The transfer optimiser has always computed its own best XI internally, but
nothing ever told you to move the players. That gap is not theoretical. On
2026-11-17 the two players bought with a hit -- Konsa and N. Jackson -- were
both sitting on the bench, the armband was on a 3.68 projection instead of a
6.32 one, and the squad was started in a shape the model would not have chosen.
Applying the model's selection was worth about **+7.9 projected points** in one
gameweek, free, with no transfer.

This is the missing step: it re-scores your *current* picks against the model's
best legal selection from the same fifteen players, and prints the moves.

    python3 research/lineup.py
    python3 research/lineup.py --horizon 1
    python3 research/lineup.py --gw 15

Reads `research/cache/my-team.json`, so reflecting it in the app is a separate
step: change the picks, re-download, then `./weekly install`.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import journal as J  # noqa: E402
import squad as S  # noqa: E402
from projection import get, project_horizon  # noqa: E402

SNAPSHOT = os.path.join(HERE, "cache", "my-team.json")
POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}


def load_picks():
    """[(position, element, is_captain, is_vice)] from the snapshot, or None."""
    if not os.path.exists(SNAPSHOT):
        return None, None
    snap = json.load(open(SNAPSHOT))
    picks = sorted(snap["picks"], key=lambda p: p["position"])
    return picks, snap.get("picks_last_updated")


def picks_score(picks, proj, el):
    """Score your picks the way the model scores its own: XI plus the armband.

    The captain is only doubled if he is actually in the XI, which FPL enforces,
    so a snapshot caught mid-edit cannot inflate the score.
    """
    xi = [p["element"] for p in picks if p["position"] <= 11]
    cap = next((p["element"] for p in picks if p.get("is_captain")), None)
    total = sum(proj.get(i, 0.0) for i in xi)
    if cap in xi:
        total += proj.get(cap, 0.0)
    return total


def picks_shape(picks, el):
    shape = {}
    for p in picks:
        if p["position"] <= 11:
            shape[el[p["element"]]["element_type"]] = \
                shape.get(el[p["element"]]["element_type"], 0) + 1
    return (shape.get(S.DEF, 0), shape.get(S.MID, 0), shape.get(S.FWD, 0))


def flag_of(e, proj):
    """Why a selection might be wrong, independent of the numbers."""
    if proj <= 0:
        return "NO PROJECTION (injured/suspended?)"
    chance = e.get("chance_of_playing_next_round")
    if chance is not None and chance < 100:
        return f"{chance}% to play"
    return ""


def advise(picks, boot, fixtures, gw=None, horizon=1):
    """The model's selection from your fifteen, next to what you picked.

    Reads nothing and records nothing, so a page can call it freely. Returns
    None if the squad cannot field a legal XI. ``swaps_out`` and ``bench_now``
    are element ids, best projection first and in your order respectively;
    ``swaps_in`` is likewise best first.
    """
    gw = gw or next(e["id"] for e in boot["events"] if e["is_next"])
    el = {e["id"]: e for e in boot["elements"]}
    proj, _, _ = project_horizon(boot, fixtures, range(gw, gw + horizon))
    proj1, _, _ = project_horizon(boot, fixtures, [gw])
    best = S.best_xi([{"id": p["element"], "pos": el[p["element"]]["element_type"],
                       "proj": proj.get(p["element"], 0.0)} for p in picks])
    if best is None:
        return None

    xi_ids = [p["element"] for p in picks if p["position"] <= 11]
    model_ids = [p["id"] for p in best.xi]
    return {
        "gw": gw, "horizon": horizon, "best": best, "proj": proj, "proj_gw": proj1,
        # your picks, scored the same way the model scores its own
        "your_xi": xi_ids,
        "your_captain": next((p["element"] for p in picks if p.get("is_captain")), None),
        "your_vice": next((p["element"] for p in picks if p.get("is_vice_captain")), None),
        "your_score": picks_score(picks, proj, el),
        "your_score_gw": picks_score(picks, proj1, el),
        "model_score_gw": (sum(proj1.get(i, 0.0) for i in model_ids)
                           + proj1.get(best.captain["id"], 0.0)),
        "legal": picks_shape(picks, el) in S.FORMATIONS,
        "swaps_out": sorted((i for i in xi_ids if i not in model_ids),
                            key=lambda i: -proj.get(i, 0.0)),
        "swaps_in": sorted((i for i in model_ids if i not in xi_ids),
                           key=lambda i: -proj.get(i, 0.0)),
        "bench_now": [p["element"] for p in picks if p["position"] > 11],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=1,
                    help="gameweeks to average projections over (default 1: the XI "
                         "is free to change every week, and an average can start "
                         "someone who is suspended or blank this week)")
    ap.add_argument("--gw", type=int, default=None)
    a = ap.parse_args()

    picks, updated = load_picks()
    if not picks:
        print("no snapshot -- run ./weekly refresh, then ./weekly install",
              file=sys.stderr)
        return 1

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}

    advice = advise(picks, boot, fixtures, gw=a.gw, horizon=a.horizon)
    if advice is None:
        print("your squad cannot field a legal XI", file=sys.stderr)
        return 1
    gw, best, proj = advice["gw"], advice["best"], advice["proj"]
    cap, vice = advice["your_captain"], advice["your_vice"]
    cur_score = advice["your_score"]
    span = "GW%d" % gw if a.horizon == 1 else f"GW{gw}-{gw + a.horizon - 1}"

    J.record_advice("lineup", gw, {
        "xi": [p["id"] for p in best.xi], "bench": [p["id"] for p in best.bench],
        "captain": best.captain["id"], "vice": best.vice["id"] if best.vice else None})

    print(f"snapshot: picks updated {(updated or '?')[:16]} | scoring {span}")
    print(f"projected: model {best.score:.2f}  |  your picks {cur_score:.2f}  "
          f"|  gap {best.score - cur_score:+.2f}"
          + ("" if advice["legal"] else "   (your XI is not a legal formation)"))

    # ---- swapping into the XI
    outs, ins = advice["swaps_out"], advice["swaps_in"]

    def cell(ids, n):
        if n >= len(ids):
            return ""
        e = el[ids[n]]
        return (f"{e['web_name']:<14}{POS[e['element_type']]:<4}"
                f"{proj.get(ids[n], 0.0):>6.2f}")

    if outs or ins:
        print("\nswaps:")
        for n in range(max(len(outs), len(ins))):
            left, right = cell(outs, n), cell(ins, n)
            if left and right:
                print(f"  OUT {left}   ->   IN {right}")
            elif left:
                print(f"  OUT {left}   (XI shrinks -- nothing to bring on)")
            else:
                print(f"                                     IN {right}")
    else:
        print("\nXI: already the model's selection")

    # ---- armband
    if cap != best.captain["id"]:
        old = f"{el[cap]['web_name']} ({proj.get(cap, 0.0):.2f})" if cap else "none"
        print(f"\ncaptain: {old}  ->  {el[best.captain['id']]['web_name']} "
              f"({best.captain['proj']:.2f})")
        if best.vice and vice != best.vice["id"]:
            print(f"vice   : -> {el[best.vice['id']]['web_name']} "
                  f"({best.vice['proj']:.2f})")
    elif best.vice and vice != best.vice["id"]:
        print(f"\nvice   : -> {el[best.vice['id']]['web_name']} "
              f"({best.vice['proj']:.2f})")
    else:
        print(f"\ncaptain: {el[best.captain['id']]['web_name']} -- already correct")

    # ---- bench order
    cur_bench = advice["bench_now"]
    order = [p["id"] for p in best.bench]
    if cur_bench != order:
        print("\nbench order (autosub priority):")
        print("  now  : " + " > ".join(
            f"{el[i]['web_name']} {proj.get(i, 0.0):.2f}" for i in cur_bench))
        print("  after: " + " > ".join(
            f"{el[i]['web_name']} {proj.get(i, 0.0):.2f}" for i in order))

    # ---- the recommended selection, in full
    print(f"\nrecommended XI ({best.formation[0]}-{best.formation[1]}-"
          f"{best.formation[2]}):")
    for p in sorted(best.xi, key=lambda p: (p["pos"], -p["proj"])):
        e = el[p["id"]]
        tags = []
        if p["id"] == best.captain["id"]:
            tags.append("C")
        if best.vice and p["id"] == best.vice["id"]:
            tags.append("V")
        note = flag_of(e, proj.get(p["id"], 0.0))
        print(f"  {POS[p['pos']]:<4}{e['web_name']:<15}{short[e['team']]:<5}"
              f"{proj.get(p['id'], 0.0):>6.2f}  {' '.join(tags):<3} {note}".rstrip())
    print("  bench: " + ", ".join(
        f"{el[p['id']]['web_name']} {proj.get(p['id'], 0.0):.2f}" for p in best.bench))

    flappy = [p for p in best.xi
              if flag_of(el[p["id"]], proj.get(p["id"], 0.0))]
    for p in flappy:
        print(f"\n  note: {el[p['id']]['web_name']} -- "
              f"{flag_of(el[p['id']], proj.get(p['id'], 0.0))}. The projection is "
              f"already scaled by\n  FPL's chance_of_playing, so leave him in "
              f"unless you disagree with the news.")

    if a.horizon > 1 and abs(best.score - cur_score) > 0.05:
        print(f"\ngap over {span}: {best.score - cur_score:+.2f} total, "
              f"{(best.score - cur_score) / a.horizon:+.2f}/GW")
        print(f"gap in GW{gw} alone: "
              f"{advice['model_score_gw'] - advice['your_score_gw']:+.2f}")

    print("\nthis is free -- no transfer, no hit. Change the picks in the app, "
          "then\nre-download and run ./weekly install so the snapshot matches.")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
