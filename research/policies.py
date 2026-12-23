"""Transfer policies for the decision replay: when to move, and for whom.

A policy is ``f(state, case) -> (moves, hits)`` with ``moves`` a list of
(out, in) pairs and ``hits`` the number of -4s. It sees only what was knowable
at the case's deadline. `decision_replay.py --policy` compares them.

    one_week     best single move by next gameweek's projected XI
    horizon      best move(s) by the mean of the next H gameweeks: the rule
                 transfers.py applied until 2026-12-23
    planner      the first week of planner.plan over H gameweeks, re-solved
                 every week
"""
from __future__ import annotations

from dataclasses import dataclass, field

import backtest_hist as BH
import planner as PL
import projection as F
import squad as S


@dataclass
class State:
    squad: list
    bank: float
    paid: dict
    ft: int
    pos_of: dict
    club_of: dict
    price_of: dict
    proj: dict = field(default_factory=dict)     # this gameweek


def ahead(case, horizon):
    """[{id: points}] for the next ``horizon`` gameweeks, stopping at GW38.

    A case can carry another model's ``forecast``: {gameweek: {id: points}}."""
    if "forecast" in case:
        return [case["forecast"][g]
                for g in range(case["gw"], min(case["gw"] + horizon, 39))]
    return [BH.project(case, form_blend=F.FORM_BLEND, gw=g)
            for g in range(case["gw"], min(case["gw"] + horizon, 39))]


def best_moves(st, proj, accept, limit):
    """Up to ``limit`` single moves, each the best remaining one, while
    ``accept(gain, is_free)`` says yes. A player bought and sold again on the way
    is left out: only the net moves count, as in FPL."""
    from decision_replay import transfer_step
    squad, bank, paid = list(st.squad), st.bank, dict(st.paid)
    for k in range(limit):
        mv = transfer_step(squad, bank, paid, proj, st.pos_of, st.club_of,
                           st.price_of, 0.0)
        if mv is None or not accept(mv["gain"], k < st.ft):
            break
        squad = [i for i in squad if i != mv["out"]] + [mv["in"]]
        paid.pop(mv["out"], None)
        paid[mv["in"]] = st.price_of[mv["in"]]
        bank = mv["bank"]
    def by_pos(ids):
        return sorted(ids, key=lambda i: st.pos_of[i])
    moves = list(zip(by_pos(set(st.squad) - set(squad)), by_pos(set(squad) - set(st.squad))))
    return moves, max(0, len(moves) - st.ft)


def one_week(min_gain=1.5, limit=1):
    def policy(st, case):
        return best_moves(st, st.proj, lambda gain, free: free and gain >= min_gain,
                          limit)
    return policy


def horizon(weeks=4, min_gain=0.25, hits=True, limit=2):
    """transfers.py's rule. It searched pairs jointly among the four weakest
    players; this takes them one after the other over the whole squad."""
    def accept(gain, free):
        if free:
            return gain >= min_gain
        return hits and gain - 4.0 / weeks >= min_gain and 4.0 / gain < weeks / 2

    def policy(st, case):
        weekly = ahead(case, weeks)
        mean = {i: sum(w.get(i, 0.0) for w in weekly) / len(weekly) for i in st.proj}
        return best_moves(st, mean, accept, limit)
    return policy


def planner(weeks=5, decay=0.9, bench_weight=0.1, max_hits=0, pool=20):
    def policy(st, case):
        weekly = ahead(case, weeks)
        ids = [i for i in st.pos_of if st.price_of.get(i)]
        value = {i: sum(w.get(i, 0.0) for w in weekly) for i in ids}
        keep = set(st.squad)
        for p in S.SQUAD_SHAPE:
            mine = sorted((i for i in ids if st.pos_of[i] == p), key=lambda i: -value[i])
            keep.update(mine[:pool])
            # cheap enablers fund the rest of the plan
            keep.update(sorted(mine, key=lambda i: (st.price_of[i], -value[i]))[:3])
        players = {i: {"pos": st.pos_of[i], "club": st.club_of[i],
                       "price": st.price_of.get(i) or st.paid.get(i) or 40} for i in keep}
        selling = {i: F.sell_price(players[i]["price"], st.paid.get(i)) for i in st.squad}
        res = PL.plan(players, {i: [w.get(i, 0.0) for w in weekly] for i in keep},
                      st.squad, st.bank, selling, st.ft, len(weekly), decay=decay,
                      bench_weight=bench_weight, max_hits=max_hits, time_limit=20)
        if res is None:
            return [], 0
        wk = res["weeks"][0]
        outs = sorted(wk["out"], key=lambda i: st.pos_of[i])
        ins = sorted(wk["in"], key=lambda i: st.pos_of[i])
        return list(zip(outs, ins)), wk["hits"]
    return policy


NAMED = {
    "one-week": lambda: one_week(1.5),
    "one-week-2.0": lambda: one_week(2.0),
    "one-week-multi": lambda: one_week(1.5, limit=5),
    "four-week": lambda: horizon(4, 0.25),
    "four-week-no-hits": lambda: horizon(4, 0.25, hits=False),
    "planner": lambda: planner(max_hits=0),
    "planner-hits": lambda: planner(max_hits=None),
}


def parse(name):
    """A policy by name; planner settings can follow as in
    ``planner:decay=0.8,bench_weight=0.05,max_hits=1``."""
    base, _, opts = name.partition(":")
    if not opts:
        return NAMED[base]()
    kw = {}
    for part in opts.split(","):
        k, v = part.split("=")
        kw[k] = None if v == "none" else (float(v) if "." in v else int(v))
    return {"planner": planner, "horizon": horizon, "one_week": one_week}[base](**kw)
