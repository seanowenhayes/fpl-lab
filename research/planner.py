#!/usr/bin/env python3
"""Multi-gameweek transfer planner: when to move, not only what to buy.

    python3 research/planner.py                  # next 5 gameweeks
    python3 research/planner.py --horizon 6 --decay 0.85
    python3 research/planner.py --max-hits 3     # allow -4s (they lose the replay)

`transfers.py` and the decision replay look one gameweek at a time, so they
cannot see that banking a free transfer this week buys two next week, or that a
player worth buying in three weeks is cheaper to buy now. This solves the whole
horizon at once as a mixed-integer program, using the shipped projection
(`projection.project`) for every gameweek separately:

    per gameweek t     squad x, starting XI y, captain c, buys b, sells s
    squad              15 = 2/5/5/3, at most 3 per club, legal XI shape, captain in XI
    money              bank + sales - purchases >= 0 at every t, sales at your
                       real selling price (players bought inside the horizon
                       sell at what they cost: price changes are not modelled)
    free transfers     ft[t+1] <= ft[t] - used[t] + 1, capped at 5, so banking
                       is a decision; transfers beyond the free ones cost 4 each
    objective          sum_t decay^t * (XI points + captain + bench_weight * bench)
                       - 4 * hits

This is the transfer verdict in `./weekly`. Re-solved every week and acting only
on the first week's moves, it scored more than the one-week rule in the replay:
+0.94 pts/GW, 95% CI [-0.45, +2.37], so not conclusive (`decision_replay.py --policy one-week
--policy planner`). `--decay` and `--bench-weight` are flat around their
defaults. Hits are off because allowing them lost about 0.8 pts/GW. Later rows
are a schedule to re-solve next week, not advice.
"""
from __future__ import annotations

import argparse
import os
import sys

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix, hstack, identity

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import journal as J  # noqa: E402
import projection as P  # noqa: E402
import squad as S  # noqa: E402

FT_CAP = 5
HIT = 4.0
# Selection bounds: these give exactly squad.SELECT_FORMATIONS (the legal
# eight minus 5-2-3, which lost the decision replay; MID 2 would allow it).
XI_BOUNDS = {S.GK: (1, 1), S.DEF: (3, 5), S.MID: (3, 5), S.FWD: (1, 3)}


def plan(players, proj, squad, bank, selling, ft0, horizon, decay=0.9,
         bench_weight=0.1, max_hits=None, allow_transfers=True, time_limit=60):
    """Solve the horizon.

    ``players``  {id: {"pos", "club", "price"}}   (price in 0.1m)
    ``proj``     {id: [points for t in 0..horizon-1]}
    ``squad``    current 15 ids; ``bank`` in 0.1m; ``selling`` {id: price}
    ``ft0``      free transfers available this week

    Returns {"weeks": [...], "objective": float} or None if infeasible.
    """
    ids = sorted(players)
    n, T = len(ids), horizon
    cur = np.array([1.0 if i in squad else 0.0 for i in ids])
    buy = np.array([float(players[i]["price"]) for i in ids])
    sell = np.array([float(selling.get(i, players[i]["price"])) if i in squad
                     else float(players[i]["price"]) for i in ids])
    pts = np.array([[proj.get(i, [0.0] * T)[t] for t in range(T)] for i in ids])

    # variable layout: five n-blocks per week, then three scalars per week
    X, Y, C, B, SL = range(5)

    def v(kind, t, i):
        return (t * 5 + kind) * n + i

    base = 5 * n * T
    U, H, F = (lambda t: base + 3 * t), (lambda t: base + 3 * t + 1), \
        (lambda t: base + 3 * t + 2)
    nv = base + 3 * T

    c = np.zeros(nv)
    for t in range(T):
        w = decay ** t
        for k in range(n):
            # y gets the XI points, x the bench share; y counts once net of bench
            c[v(Y, t, k)] -= w * pts[k, t] * (1.0 - bench_weight)
            c[v(X, t, k)] -= w * pts[k, t] * bench_weight
            c[v(C, t, k)] -= w * pts[k, t]
        c[H(t)] += HIT

    integrality = np.ones(nv)
    for t in range(T):
        integrality[F(t)] = 0
    lb, ub = np.zeros(nv), np.ones(nv)
    for t in range(T):
        ub[U(t)] = FT_CAP
        ub[H(t)] = 15 if max_hits is None else max_hits
        ub[F(t)] = FT_CAP
    lb[F(0)] = ub[F(0)] = min(ft0, FT_CAP)
    if not allow_transfers:
        for t in range(T):
            for k in range(n):
                ub[v(B, t, k)] = ub[v(SL, t, k)] = 0

    rows, cols, vals, lo, hi = [], [], [], [], []
    r = [0]

    def add(terms, low, high):
        for col, val in terms:
            rows.append(r[0])
            cols.append(col)
            vals.append(val)
        lo.append(low)
        hi.append(high)
        r[0] += 1

    pos = [players[i]["pos"] for i in ids]
    club = [players[i]["club"] for i in ids]
    clubs = sorted(set(club))
    for t in range(T):
        for k in range(n):
            # squad balance and you can only sell what you hold
            prev = [(v(X, t - 1, k), -1.0)] if t else []
            add([(v(X, t, k), 1.0), (v(B, t, k), -1.0), (v(SL, t, k), 1.0)] + prev,
                0.0 if t else cur[k], 0.0 if t else cur[k])
            add([(v(SL, t, k), 1.0)] + ([(v(X, t - 1, k), -1.0)] if t else []),
                -np.inf, 0.0 if t else cur[k])
            add([(v(Y, t, k), 1.0), (v(X, t, k), -1.0)], -np.inf, 0.0)
            add([(v(C, t, k), 1.0), (v(Y, t, k), -1.0)], -np.inf, 0.0)
            if pos[k] == S.GK and not S.CAPTAIN_GK:
                add([(v(C, t, k), 1.0)], 0.0, 0.0)
        add([(v(X, t, k), 1.0) for k in range(n)], 15, 15)
        add([(v(Y, t, k), 1.0) for k in range(n)], 11, 11)
        add([(v(C, t, k), 1.0) for k in range(n)], 1, 1)
        for p, need in S.SQUAD_SHAPE.items():
            add([(v(X, t, k), 1.0) for k in range(n) if pos[k] == p], need, need)
            low, high = XI_BOUNDS[p]
            add([(v(Y, t, k), 1.0) for k in range(n) if pos[k] == p], low, high)
        for cl in clubs:
            add([(v(X, t, k), 1.0) for k in range(n) if club[k] == cl], 0, 3)
        # money is cumulative: bank + every sale so far - every purchase so far
        add([(v(SL, tau, k), sell[k]) for tau in range(t + 1) for k in range(n)]
            + [(v(B, tau, k), -buy[k]) for tau in range(t + 1) for k in range(n)],
            -float(bank), np.inf)
        # transfers = free ones used + hits; free ones come from the bank
        add([(v(B, t, k), 1.0) for k in range(n)] + [(U(t), -1.0), (H(t), -1.0)], 0, 0)
        add([(U(t), 1.0), (F(t), -1.0)], -np.inf, 0)
        if t + 1 < T:
            add([(F(t + 1), 1.0), (F(t), -1.0), (U(t), 1.0)], -np.inf, 1.0)

    A = coo_matrix((vals, (rows, cols)), shape=(r[0], nv)).tocsr()
    res = milp(c=c, integrality=integrality, bounds=Bounds(lb, ub),
               constraints=LinearConstraint(A, np.array(lo), np.array(hi)),
               options={"time_limit": time_limit, "mip_rel_gap": 1e-4})
    if res.x is None:
        return None
    x = np.round(res.x).astype(float)
    weeks = []
    for t in range(T):
        squad_t = [ids[k] for k in range(n) if x[v(X, t, k)] > 0.5]
        xi = [ids[k] for k in range(n) if x[v(Y, t, k)] > 0.5]
        cap = next(ids[k] for k in range(n) if x[v(C, t, k)] > 0.5)
        weeks.append({
            "squad": squad_t, "xi": xi, "captain": cap,
            "in": [ids[k] for k in range(n) if x[v(B, t, k)] > 0.5],
            "out": [ids[k] for k in range(n) if x[v(SL, t, k)] > 0.5],
            "hits": int(x[H(t)]), "ft": float(res.x[F(t)]),
            "xi_pts": float(sum(pts[ids.index(i), t] for i in xi)
                            + pts[ids.index(cap), t]),
        })
    return {"weeks": weeks, "objective": -float(res.fun), "status": res.message}


def best_squad(players, budget, max_per_team=3, bench_weight=0.0):
    """The best legal 15 money can buy, solved exactly: a Wildcard or Free Hit.

    ``players`` are the dicts `squad` describes; ``budget`` is in 0.1m. Maximises
    the XI plus captain, plus ``bench_weight`` times the bench. Unlike
    `squad.optimise_squad` there is no random search, so no better squad exists.

    Returns the fifteen dicts, or [] if none is affordable.
    """
    players = [p for p in players if p["proj"] > 0]
    n = len(players)
    if not n:
        return []
    pts = np.array([p["proj"] for p in players], dtype=float)
    pos = np.array([p["pos"] for p in players])
    club = np.array([p["club"] for p in players])
    can_captain = (pos != S.GK) | S.CAPTAIN_GK
    none, one, eye = np.zeros(n), np.ones(n), identity(n)
    # three blocks of n: in the squad, in the XI, captain
    rows, low, high = [], [], []

    def add(x, y, c, lo, hi):
        rows.append(np.concatenate([x, y, c]))
        low.append(lo)
        high.append(hi)

    add([p["cost"] for p in players], none, none, 0, budget)
    add(none, one, none, 11, 11)
    add(none, none, one, 1, 1)
    for p, need in S.SQUAD_SHAPE.items():
        add(pos == p, none, none, need, need)
        add(none, pos == p, none, *XI_BOUNDS[p])
    for cl in np.unique(club):
        add(club == cl, none, none, 0, max_per_team)
    res = milp(
        c=-np.concatenate([bench_weight * pts, (1 - bench_weight) * pts, pts]),
        integrality=np.ones(3 * n),
        bounds=Bounds(0, np.concatenate([one, one, can_captain])),
        constraints=[
            LinearConstraint(np.array(rows, dtype=float), low, high),
            # the XI comes from the squad, and the captain from the XI
            LinearConstraint(hstack([-eye, eye, 0 * eye]), -np.inf, 0),
            LinearConstraint(hstack([0 * eye, -eye, eye]), -np.inf, 0)],
        options={"mip_rel_gap": 0})
    if res.status == 2:                 # infeasible: no legal squad in budget
        return []
    if not res.success:
        raise RuntimeError(f"squad solver stopped early: {res.message}")
    return [p for p, x in zip(players, res.x[:n]) if x > 0.5]


def candidate_pool(elements, proj_mean, squad, per_pos=40):
    """Current squad plus the best ``per_pos`` per position by horizon mean."""
    keep = set(squad)
    for p in S.SQUAD_SHAPE:
        cand = sorted((e for e in elements if e["element_type"] == p
                       and e["status"] != "u"),
                      key=lambda e: -proj_mean.get(e["id"], 0.0))
        keep.update(e["id"] for e in cand[:per_pos])
    return keep


def namer(boot):
    """A function from element id to "Player (CLUB)"."""
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    return lambda i: f"{el[i]['web_name']} ({short[el[i]['team']]})"


def verdict(week, ft, max_hits, name, el):
    """This week's instruction in one line."""
    if week["in"]:
        def by_pos(ids):
            return sorted(ids, key=lambda i: el[i]["element_type"])
        moves = ", ".join(f"{name(o)} -> {name(i)}"
                          for o, i in zip(by_pos(week["out"]), by_pos(week["in"])))
        cost = f" for -{4 * week['hits']}" if week["hits"] else " (free)"
        return moves + cost
    if ft <= 0:
        return "no transfer. None free, and hits are " + (
            "off." if max_hits == 0 else "not worth it.")
    return f"no transfer. Bank it ({min(ft + 1, FT_CAP)} free next week)."


def prepare(boot, fixtures, gw=None, horizon=5, pool=40):
    """Everything the solver needs for your squad. Fast; solves nothing."""
    gw = gw or next(e["id"] for e in boot["events"] if e["is_next"])
    gws = [g for g in range(gw, gw + horizon) if g <= 38]
    el = {e["id"]: e for e in boot["elements"]}

    per_gw = [P.project(boot, fixtures, g)[0] for g in gws]
    proj = {i: [w.get(i, 0.0) for w in per_gw] for i in el}
    mean = {i: sum(v) / len(v) for i, v in proj.items()}

    squad, bank, _paid, meta = P.load_squad(None)
    ft = meta.get("ft")
    players = {i: {"pos": el[i]["element_type"], "club": el[i]["team"],
                   "price": el[i]["now_cost"]}
               for i in candidate_pool(boot["elements"], mean, squad, pool)}
    return {"gw": gw, "gws": gws, "players": players, "proj": proj, "squad": squad,
            "bank": bank, "selling": meta.get("selling") or {},
            "ft": 1 if ft is None else ft, "ft_known": ft is not None,
            "source": meta["source"]}


def solve(case, decay=0.9, bench_weight=0.1, max_hits=0):
    """The plan and the do-nothing line for a :func:`prepare` case, or None.

    ``points`` and ``hold_points`` are projected points over the horizon, net of
    hits. Records nothing: only `main` writes advice to the journal.
    """
    args = (case["players"], case["proj"], case["squad"], case["bank"],
            case["selling"], case["ft"], len(case["gws"]))
    kw = dict(decay=decay, bench_weight=bench_weight, max_hits=max_hits)
    best = plan(*args, **kw)
    hold = plan(*args, allow_transfers=False, **kw)
    if best is None or hold is None:
        return None
    return {"weeks": best["weeks"], "hold_weeks": hold["weeks"],
            "points": (sum(w["xi_pts"] for w in best["weeks"])
                       - 4 * sum(w["hits"] for w in best["weeks"])),
            "hold_points": sum(w["xi_pts"] for w in hold["weeks"])}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--decay", type=float, default=0.9)
    ap.add_argument("--bench-weight", type=float, default=0.1)
    ap.add_argument("--max-hits", type=int, default=0,
                    help="-4s allowed per gameweek (default 0: taking them lost "
                         "the decision replay)")
    ap.add_argument("--pool", type=int, default=40,
                    help="candidates per position besides your own players")
    ap.add_argument("--gw", type=int, default=None)
    a = ap.parse_args()

    boot = P.get("/bootstrap-static/")
    fixtures = P.get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    name = namer(boot)

    case = prepare(boot, fixtures, a.gw, a.horizon, a.pool)
    gw, gws, ft0 = case["gw"], case["gws"], case["ft"]
    if not case["ft_known"]:
        print("free transfers unknown (no snapshot): assuming 1")

    print(f"planning GW{gws[0]}-{gws[-1]} | {len(case['players'])} candidates | bank "
          f"{case['bank'] / 10:.1f}m | {ft0} FT | decay {a.decay} | state: {case['source']}",
          flush=True)
    best = solve(case, a.decay, a.bench_weight, a.max_hits)
    if best is None:
        print("no feasible plan", file=sys.stderr)
        return 1

    print(f"\n{'GW':<5}{'FT':>4}{'hits':>6}{'XI pts':>8}{'hold':>7}  moves / captain")
    for t, (wk, hw) in enumerate(zip(best["weeks"], best["hold_weeks"])):
        moves = ", ".join(f"{name(o)} -> {name(i)}"
                          for o, i in zip(sorted(wk["out"], key=lambda x: el[x]["element_type"]),
                                          sorted(wk["in"], key=lambda x: el[x]["element_type"])))
        print(f"{gws[t]:<5}{wk['ft']:>4.0f}{-4 * wk['hits']:>6}{wk['xi_pts']:>8.2f}"
              f"{hw['xi_pts']:>7.2f}  {moves or 'bank'} | C {el[wk['captain']]['web_name']}")
    gain, base = best["points"], best["hold_points"]
    print(f"\nplan {gain:.1f} vs hold {base:.1f} projected points over "
          f"{len(gws)} GWs, net of hits ({gain - base:+.1f})")
    first = best["weeks"][0]
    J.record_advice("transfers", gw, {"in": first["in"], "out": first["out"],
                                      "hits": first["hits"]})
    print(f"\nVERDICT: {verdict(first, ft0, a.max_hits, name, el)}")
    print("Only this week's row is advice; the rest is re-planned next week.")
    print("Captains are picked on mean projection, outfield only "
          "(squad.CAPTAIN_GK).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
