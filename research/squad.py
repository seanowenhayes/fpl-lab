#!/usr/bin/env python3
"""Squad mechanics: legal XIs, honest scoring, and a squad optimiser.

Shared by the transfer, chip and wildcard tools so they all agree on three
things the old code got wrong:

  * the armband belongs to a player in the starting XI, not the bench
    (``score_ids`` used to pick the maximum over all 15 -- a benched forward
    could be "captained", inflating every option that had a good bench)
  * only the seven legal FPL formations are allowed
  * vice-captain and bench order are computed, not guessed

A player is a plain dict with the keys

    id     element id (int)
    pos    1=GK 2=DEF 3=MID 4=FWD
    proj   projected points used for ranking
    cost   price in 0.1m units (only needed by the optimiser)
    club   team id (only needed by the optimiser)

Everything here is stdlib-only and deliberate about being O(15 log 15) per
score, so the optimiser can afford tens of thousands of candidate squads.
"""
from __future__ import annotations

import math
import random

GK, DEF, MID, FWD = 1, 2, 3, 4
POS_NAME = {GK: "GKP", DEF: "DEF", MID: "MID", FWD: "FWD"}
SQUAD_SHAPE = {GK: 2, DEF: 5, MID: 5, FWD: 3}

# Every formation FPL permits, as (DEF, MID, FWD): 1 GK, at least 3 DEF,
# 2 MID and 1 FWD (premierleague.com "FPL basics: managing your team"), which
# within a 5/5/3 squad gives these eight. 5-2-3 was missing until 2026-12.
FORMATIONS = (
    (3, 5, 2),
    (3, 4, 3),
    (4, 3, 3),
    (4, 4, 2),
    (4, 5, 1),
    (5, 3, 2),
    (5, 4, 1),
    (5, 2, 3),
)
# What best_xi may pick from. Autosubs and legality checks always use
# FORMATIONS, which is the rule; selection is narrower. Letting the model pick
# 5-2-3 cost 0.6 pts/GW in the decision replay (+3.01 vs +3.64, lower in both
# seasons where it changed anything): a mean-only third forward beat a third
# midfielder on paper and lost on the pitch. See FINDINGS "5-2-3".
SELECT_FORMATIONS = tuple(f for f in FORMATIONS if f != (5, 2, 3))

# Whether the armband may go to a goalkeeper. The mean-only captain can land on
# a high-floor keeper whose ceiling is far below an attacker's; see FINDINGS
# "Goalkeeper captains": history cannot test it (the replay's armband never
# went to a keeper in five seasons), so this is a judgement: when a keeper does
# top the XI it is by 0.21 projected points on average, less than the ceiling
# an attacker gives up.
CAPTAIN_GK = False


def captain_of(xi):
    """Highest projection in the XI, outfield only unless CAPTAIN_GK."""
    pool = xi if CAPTAIN_GK else [p for p in xi if p["pos"] != GK] or xi
    return max(pool, key=lambda p: p["proj"])


class Xi:
    """A chosen starting XI plus the armband decisions."""

    __slots__ = ("score", "xi", "captain", "vice", "bench", "formation")

    def __init__(self, score, xi, captain, vice, bench, formation):
        self.score = score
        self.xi = xi
        self.captain = captain
        self.vice = vice
        self.bench = bench
        self.formation = formation

    def __repr__(self):  # pragma: no cover - debugging aid
        return (f"Xi(score={self.score:.2f}, formation={self.formation}, "
                f"captain={self.captain}, bench={len(self.bench)})")


def best_xi(squad, captain_multiplier=2, bench_boost=False, bench_weight=0.0):
    """Best legal XI + captain from a squad of dicts.

    ``score`` is the sum of the XI's projections plus the captain's extra
    (``captain_multiplier - 1`` times their projection).  ``bench_boost`` adds
    the bench.  ``bench_weight`` adds a fraction of the bench instead: bench
    cover has real option value for autosubs, so a wildcard squad should not
    fill it with players who never play.

    Returns ``None`` when the squad cannot field a legal XI (for example during
    enumeration of partial squads).
    """
    gk = [p for p in squad if p["pos"] == GK]
    defs = sorted((p for p in squad if p["pos"] == DEF), key=lambda p: -p["proj"])
    mids = sorted((p for p in squad if p["pos"] == MID), key=lambda p: -p["proj"])
    fwds = sorted((p for p in squad if p["pos"] == FWD), key=lambda p: -p["proj"])
    if not gk:
        return None
    keeper = max(gk, key=lambda p: p["proj"])

    best = None
    for nd, nm, nf in SELECT_FORMATIONS:
        if nd > len(defs) or nm > len(mids) or nf > len(fwds):
            continue
        xi = [keeper] + defs[:nd] + mids[:nm] + fwds[:nf]
        captain = captain_of(xi)
        score = (sum(p["proj"] for p in xi)
                 + (captain_multiplier - 1) * captain["proj"])
        xi_ids = {p["id"] for p in xi}
        bench = [p for p in squad if p["id"] not in xi_ids]
        if bench_boost:
            score += sum(p["proj"] for p in bench)
        elif bench_weight:
            score += bench_weight * sum(p["proj"] for p in bench)
        if best is None or score > best[0]:
            best = (score, xi, captain, (nd, nm, nf))

    if best is None:
        return None

    score, xi, captain, formation = best
    xi_ids = {p["id"] for p in xi}
    bench = sorted((p for p in squad if p["id"] not in xi_ids),
                   key=lambda p: (p["pos"] != GK, -p["proj"]))
    others = [p for p in xi if p["id"] != captain["id"]]
    vice = max(others, key=lambda p: p["proj"]) if others else None
    return Xi(score, xi, captain, vice, bench, formation)


def xi_score(squad, **kwargs):
    """Score of the best XI (0 when the squad cannot field one)."""
    out = best_xi(squad, **kwargs)
    return out.score if out is not None else 0.0


def score_ids(ids, proj, pos_of, **kwargs):
    """Backwards-compatible helper: score a list of element ids.

    ``proj`` maps element id -> projected points, ``pos_of`` maps id -> position.
    """
    squad = [{"id": i, "pos": pos_of[i], "proj": proj.get(i, 0.0)} for i in ids]
    return xi_score(squad, **kwargs)


def is_valid_squad(squad, budget=None, max_per_team=3):
    """Exactly 2/5/5/3, optional budget, at most ``max_per_team`` per club."""
    counts = {}
    clubs = {}
    cost = 0
    for p in squad:
        counts[p["pos"]] = counts.get(p["pos"], 0) + 1
        clubs[p.get("club")] = clubs.get(p.get("club"), 0) + 1
        cost += p.get("cost") or 0
    if counts != SQUAD_SHAPE:
        return False
    if any(v > max_per_team for v in clubs.values()):
        return False
    return budget is None or cost <= budget


# ------------------------------------------------------------------ optimiser
def _cheapest_by_pos(players):
    out = {}
    for p in players:
        out[p["pos"]] = min(out.get(p["pos"], 10**9), p.get("cost") or 0)
    return out


def _min_completion_cost(need, cheap):
    """Cheapest legal way to fill the remaining per-position slots.

    Using the cheapest player in *any* position under-estimates the cost of the
    slots still open (a 4.0m goalkeeper cannot fill a defender slot), which let
    the greedy pass over-spend and then fail to complete the squad.
    """
    return sum(cheap.get(pos, 0) * n for pos, n in need.items() if n > 0)


def _greedy_init(players, budget, max_per_team, require, cheap):
    """Build a legal 15 by projected points, keeping the budget feasible.

    Scans the whole pool in projection order and takes each player whose slot is
    still open, whose club has room, and whose purchase still leaves enough
    money for the cheapest possible enablers in the remaining slots.
    """
    need = dict(SQUAD_SHAPE)
    squad = []
    clubs = {}
    spent = 0
    for p in require:
        if need.get(p["pos"], 0) <= 0 or clubs.get(p["club"], 0) >= max_per_team:
            continue
        squad.append(p)
        need[p["pos"]] -= 1
        clubs[p["club"]] = clubs.get(p["club"], 0) + 1
        spent += p["cost"]

    for p in sorted(players, key=lambda q: -q["proj"]):
        if not any(need.values()):
            break
        if need.get(p["pos"], 0) <= 0:
            continue
        if clubs.get(p["club"], 0) >= max_per_team:
            continue
        if any(q["id"] == p["id"] for q in squad):
            continue
        after = dict(need)
        after[p["pos"]] -= 1
        if spent + p["cost"] + _min_completion_cost(after, cheap) > budget:
            continue
        squad.append(p)
        need[p["pos"]] -= 1
        clubs[p["club"]] = clubs.get(p["club"], 0) + 1
        spent += p["cost"]

    # If a tight budget blocked the greedy pass, top up with the cheapest
    # legal players available.
    if any(need.values()):
        for p in sorted(players, key=lambda q: (q["cost"], -q["proj"])):
            if not any(need.values()):
                break
            if need.get(p["pos"], 0) <= 0:
                continue
            if clubs.get(p["club"], 0) >= max_per_team:
                continue
            if any(q["id"] == p["id"] for q in squad):
                continue
            after = dict(need)
            after[p["pos"]] -= 1
            if spent + p["cost"] + _min_completion_cost(after, cheap) > budget:
                continue
            squad.append(p)
            need[p["pos"]] -= 1
            clubs[p["club"]] = clubs.get(p["club"], 0) + 1
            spent += p["cost"]

    return squad if is_valid_squad(squad, budget, max_per_team) else None


def optimise_squad(players, budget, max_per_team=3, fixed=(), max_changes=None,
                   captain_multiplier=2, bench_boost=False, bench_weight=0.0,
                   iterations=15000, seed=7):
    """Find a legal 15 maximising the starting-XI-plus-captain score.

    ``fixed`` ids must stay unless ``max_changes`` allows some to leave, so a
    transfer planner can reuse this. Simulated annealing escapes the local
    optima a strictly improving hill climb gets stuck in; the result is
    deterministic for a given seed.
    """
    players = [dict(p) for p in players if (p.get("proj") or 0) > 0]
    if not players:
        return [], 0.0
    by_id = {p["id"]: p for p in players}
    pools = {pos: [p for p in players if p["pos"] == pos] for pos in SQUAD_SHAPE}
    if any(not pools[pos] for pos in SQUAD_SHAPE):
        raise ValueError("player pool must contain every position")

    fixed_set = {i for i in fixed if i in by_id}
    fixed_players = [by_id[i] for i in fixed_set]
    cheap = _cheapest_by_pos(players)
    rng = random.Random(seed)

    def allowed(squad_ids):
        out = fixed_set - squad_ids
        return max_changes is None or len(out) <= max_changes

    squad = None
    if fixed_players:
        squad = _greedy_init(players, budget, max_per_team, fixed_players, cheap)
        # drop the least valuable fixed players until a legal squad exists
        dropped = 0
        while squad is None and fixed_players and (max_changes is None or dropped < max_changes):
            weakest = min(fixed_players, key=lambda p: p["proj"])
            fixed_players = [p for p in fixed_players if p["id"] != weakest["id"]]
            dropped += 1
            squad = _greedy_init(players, budget, max_per_team, fixed_players, cheap)
    if squad is None:
        squad = _greedy_init(players, budget, max_per_team, [], cheap)
    if squad is None and not fixed_set:
        # Stars-first can spend into a corner: the completion cost it reserves
        # ignores the club limit. Start from the cheapest legal squad instead
        # and let the annealing upgrade it.
        by_cost = [dict(p, proj=-p["cost"]) for p in players]
        start = _greedy_init(by_cost, budget, max_per_team, [], cheap)
        squad = [by_id[p["id"]] for p in start] if start else None
    if squad is None or not allowed({p["id"] for p in squad}):
        # no legal squad can honour the budget/limit constraints
        return [], 0.0

    current = list(squad)
    current_ids = {p["id"] for p in current}
    current_score = xi_score(current, captain_multiplier=captain_multiplier,
                             bench_boost=bench_boost, bench_weight=bench_weight)
    best, best_score = list(current), current_score

    idxs = list(range(len(current)))
    for it in range(iterations):
        temperature = max(0.02, 2.0 * (0.005 / 2.0) ** (it / max(iterations, 1)))
        i = rng.choice(idxs)
        pos = current[i]["pos"]
        cand = rng.choice(pools[pos])
        if cand["id"] in current_ids:
            continue

        new = list(current)
        new[i] = cand
        new_ids = current_ids - {current[i]["id"]} | {cand["id"]}
        if not allowed(new_ids):
            continue
        if not is_valid_squad(new, budget, max_per_team):
            continue

        score = xi_score(new, captain_multiplier=captain_multiplier,
                         bench_boost=bench_boost, bench_weight=bench_weight)
        delta = score - current_score
        if delta > 0 or rng.random() < math.exp(delta / temperature):
            current, current_ids, current_score = new, new_ids, score
            if score > best_score:
                best, best_score = new, score

    return best, best_score
