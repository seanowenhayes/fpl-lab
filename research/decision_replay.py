#!/usr/bin/env python3
"""Decision replay: score the *advice*, not the forecast.

Every other harness in this project grades predictions -- MAE, Brier, rank
correlation. That is the wrong instrument for the thing the tool is for. Twice
now a change has improved the prediction metric and failed the decision it
feeds: the per-90 form blend left error flat while dropping top-10 mean actual
4.57 -> 4.44, and rating decay improved played MAE by 0.006 (P=0.998) while
moving top-10 by nothing (P=0.560).

So this replays what the tool would actually have told you, and scores it:

    python3 research/decision_replay.py
    python3 research/decision_replay.py --from 5 --to 30 --min-gain 1.0
    python3 research/decision_replay.py --no-transfers
    python3 research/decision_replay.py --policy one-week --policy planner

Each gameweek, in order, with no lookahead beyond its own deadline:

    1. transfer step   up to 1 transfer funded by banked free transfers,
                       chosen by exhaustive search over (sell one, buy one),
                       taken only if it lifts the projected XI by --min-gain
    2. selection       best legal XI, captain, vice and bench from squad.best_xi
    3. scoring         realised points, with FPL's autosubs applied

Constraints are the real ones: 100.0m budget, 2/5/5/3, at most 3 per club,
prices from `player_gw_hist.value` so rises and falls are felt, selling price by
FPL's half-profit rule, free transfers banking to 5. No chips and no hits by
default -- a wildcard needs its own timing policy and would confound the
comparison, and taking a hit is a decision this replay should not make silently
on your behalf.

Benchmarks, so the number means something:

    model     the shipped projection (F.project_with, via backtest_hist.project)
    last-3    the same engine driven by each player's last-three-gameweek mean
    oracle    the best legal XI in hindsight from *all* players, ignoring budget:
              an upper bound. regret = oracle - model
    field     eleven average players: a zero-skill floor, not a real average
              manager, which this data cannot reconstruct

The `last-3` row is the one that matters. It runs identical machinery, so the
gap between the two rows is the projection model's contribution measured in
league points rather than in error units.

What this cannot reconstruct: injury and team news, so every replay assumes
everyone is available. Ratings are leak-free; *availability* is not knowable.
Absolute points are therefore an upper bound and autosub rates will look low.
Compare rows to each other, not to a real season total.
"""
from __future__ import annotations

import argparse
import os
import random
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
sys.path.insert(0, HERE)

import backtest_hist as BH  # noqa: E402
import policies as PO  # noqa: E402
import projection as F  # noqa: E402
import squad as S  # noqa: E402
from backtest import mean  # noqa: E402

BUDGET = 1000            # 0.1m units: a 100.0m starting budget
MAX_PER_TEAM = 3
FT_LIMIT = 5
DEFAULT_MIN_GAIN = 1.5   # projected XI points a transfer must add to be taken.
                         # Five staggered squads a season, pts/GW by threshold:
                         #   0.0 55.82 | 0.5 55.73 | 1.0 55.81 | 1.5 55.72
                         #   2.0 54.98 | 2.5 54.81 | 3.0 53.54
                         # Flat to 1.5. The live verdict is planner.py.
CANDIDATES_PER_POS = 40  # search width: top-N by projection at each position


# ------------------------------------------------------------------ data access
def load_prices(con, seasons):
    """{season: {element_code: {gw: price}}}, in 0.1m units.

    `player_gw_hist.value` is the player's price *at that gameweek*, so the
    replay feels price rises and falls the way a real manager does.
    """
    out = {}
    for season in seasons:
        per = {}
        for code, gw, value in con.execute(
                "SELECT element_code, gw, value FROM player_gw_hist "
                "WHERE season = ? AND value IS NOT NULL", (season,)):
            per.setdefault(code, {})[gw] = value
        out[season] = per
    return out


def price_at(price_hist, code, gw):
    """Price at or before ``gw``; prices are reported once per gameweek."""
    hist = price_hist.get(code)
    if not hist:
        return None
    if gw in hist:
        return hist[gw]
    earlier = [g for g in hist if g <= gw]
    return hist[max(earlier)] if earlier else hist[min(hist)]


# -------------------------------------------------------------------- plumbing
def squad_players(ids, proj, pos_of, club_of, price_of):
    """The dict shape squad.best_xi / optimise_squad expect."""
    return [{"id": i, "pos": pos_of[i], "proj": proj.get(i, 0.0),
             "club": club_of.get(i), "cost": price_of.get(i) or 0} for i in ids]


def xi_score(ids, proj, pos_of):
    return S.score_ids(ids, proj, pos_of)


# --------------------------------------------------------------------- scoring
def apply_autosubs(xi, bench, actual):
    """Replace non-playing starters in bench order, respecting formation rules.

    A substitute only comes on if the resulting shape is one FPL permits: with
    five defenders already in the XI, a forward cannot cover a missing
    midfielder, because 5-2-3 is not a legal formation.
    """
    scoring = list(xi)
    unused = list(bench)
    for i, p in enumerate(xi):
        if actual.get(p["id"], (0, 0))[1] > 0:
            continue
        is_gk = p["pos"] == S.GK
        for j, sub in enumerate(unused):
            if (sub["pos"] == S.GK) != is_gk:
                continue
            if actual.get(sub["id"], (0, 0))[1] <= 0:
                continue
            if not is_gk:
                counts = {}
                for q in scoring:
                    counts[q["pos"]] = counts.get(q["pos"], 0) + 1
                counts[p["pos"]] -= 1
                counts[sub["pos"]] = counts.get(sub["pos"], 0) + 1
                if (counts.get(S.DEF, 0), counts.get(S.MID, 0),
                        counts.get(S.FWD, 0)) not in S.FORMATIONS:
                    continue
            scoring[i] = sub
            unused.pop(j)
            break
    return scoring


def score_xi(xi, bench, captain_id, vice_id, actual):
    """Realised points: the XI, armband doubled, autosubs applied.

    If the captain does not feature the armband passes to the vice-captain, so
    the doubled player is whichever of the two actually took the field.
    """
    scoring = apply_autosubs(xi, bench, actual)
    mult = captain_id if actual.get(captain_id, (0, 0))[1] > 0 else vice_id
    total = 0
    for p in scoring:
        pts, _mins = actual.get(p["id"], (0, 0))
        total += pts
        if p["id"] == mult:
            total += pts
    subs = sum(1 for a, b in zip(xi, scoring) if a["id"] != b["id"])
    return total, subs


def best_legal_xi_by(pool, key, max_per_team=MAX_PER_TEAM):
    """Hindsight best legal XI + captain, ignoring budget but not club limits.

    Greedy within each formation rather than exactly optimal: the point is a
    realistic ceiling, and a budget-free, club-free one would flatter the regret
    figure. Greedy can only understate the ceiling, so regret stays
    conservative.
    """
    def greedy(pos, n, clubs):
        out = []
        for p in sorted((p for p in pool if p["pos"] == pos), key=lambda p: -key(p)):
            if len(out) == n:
                break
            club = p.get("club")
            if clubs.get(club, 0) >= max_per_team:
                continue
            clubs[club] = clubs.get(club, 0) + 1
            out.append(p)
        return out

    best = None
    for nd, nm, nf in S.FORMATIONS:
        clubs = {}
        xi = greedy(S.GK, 1, clubs) + greedy(S.DEF, nd, clubs) \
            + greedy(S.MID, nm, clubs) + greedy(S.FWD, nf, clubs)
        if len(xi) != 1 + nd + nm + nf:
            continue
        total = sum(key(p) for p in xi) + max(key(p) for p in xi)
        if best is None or total > best[0]:
            best = (total, xi)
    return best


# --------------------------------------------------------------------- transfer
def transfer_step(squad, bank, paid, proj, pos_of, club_of, price_of, min_gain):
    """Best single transfer by exhaustive search, or None if not worth taking.

    ``price_of`` is what a buyer pays; the seller receives FPL's half-profit
    price. Enumerating (sell one, buy one) exactly is cheap at this size and
    avoids the annealing optimiser's sampling error, which matters when the
    threshold is a fraction of a point.
    """
    if len(squad) != 15:
        return None
    base = xi_score(squad, proj, pos_of)
    cands = {}
    for pos in S.SQUAD_SHAPE:
        pool = [i for i, p in pos_of.items() if p == pos and proj.get(i, 0) > 0]
        pool.sort(key=lambda i: -proj.get(i, 0.0))
        cands[pos] = pool[:CANDIDATES_PER_POS]

    clubs = {}
    for i in squad:
        clubs[club_of.get(i)] = clubs.get(club_of.get(i), 0) + 1

    best = None
    for out in squad:
        sell = F.sell_price(price_of.get(out) or 0, paid.get(out))
        available = bank + sell
        clubs[club_of.get(out)] -= 1
        for new in cands[pos_of[out]]:          # like for like: 2/5/5/3 is fixed
            if new in squad:
                continue
            cost = price_of.get(new)
            if cost is None or cost > available:
                continue
            if clubs.get(club_of.get(new), 0) >= MAX_PER_TEAM:
                continue
            sc = xi_score([i for i in squad if i != out] + [new], proj, pos_of)
            if best is None or sc > best[0]:
                best = (sc, out, new, available - cost)
        clubs[club_of.get(out)] += 1

    if best is None or best[0] - base < min_gain:
        return None
    sc, out, new, bank_after = best
    return {"out": out, "in": new, "gain": sc - base, "bank": bank_after}


# ----------------------------------------------------------------------- replay
def check_squad(squad, bank, pos_of, club_of, bought):
    """Fail loudly on an illegal policy. A club may exceed three only because a
    player already owned moved there, which FPL allows."""
    shape = {}
    for i in squad:
        shape[pos_of[i]] = shape.get(pos_of[i], 0) + 1
    clubs = [club_of[i] for i in squad]
    if shape != S.SQUAD_SHAPE or bank < -1e-6 or any(
            clubs.count(club_of[i]) > MAX_PER_TEAM for i in bought):
        raise RuntimeError(f"illegal squad: {shape}, bank {bank}")


def follow_roster(pos_of, club_of, roster):
    """Bring the maps up to one deadline: the club moves with the player, the
    position is fixed for the season, as FPL fixes it."""
    for i, (club, pos) in roster.items():
        club_of[i] = club
        pos_of.setdefault(i, pos)


def last3_projection(case):
    """The naive rival: last-three mean, 0 for a team without a fixture."""
    teams = BH.playing(case)
    club = {e["id"]: e["team"] for e in case["elements"]}
    return {i: v if club.get(i) in teams else 0.0 for i, v in case["last3"].items()}


def replay(cases, prices, seasons, proj_fn, min_gain, policy=None, select_fn=None):
    """One season-by-season replay; returns per-gameweek records.

    ``min_gain`` is the one-week rule's threshold (None: never transfer).
    ``policy`` (see policies.py) replaces that rule. ``select_fn`` picks the XI
    from another projection than the one transfers use.
    """
    if policy is None and min_gain is not None:
        policy = PO.one_week(min_gain)
    records = []
    for season in seasons:
        season_cases = [c for c in cases if c["season"] == season]
        if not season_cases:
            continue
        pos_of, club_of = {}, {}      # per season: both change between seasons
        price_hist = prices.get(season, {})
        squad, bank, paid, ft = [], BUDGET, {}, 1
        hits = 0
        for case in season_cases:
            gw = case["gw"]
            proj = proj_fn(case)
            follow_roster(pos_of, club_of, case["roster"])
            price_of = {i: price_at(price_hist, i, gw) for i in pos_of}

            if not squad:
                # Every priced player is a legal enabler even with no projection
                # yet (a 4.0m bench filler, or anyone before his first match), so
                # floor at epsilon rather than filtering them out -- otherwise no
                # legal opening squad exists early in a season and the whole
                # gameweek silently disappears from one run and not the other.
                pool = squad_players([i for i in pos_of if price_of.get(i)],
                                     proj, pos_of, club_of, price_of)
                for p in pool:
                    p["proj"] = max(p["proj"], 1e-6)
                picked, _score = S.optimise_squad(pool, BUDGET,
                                                  max_per_team=MAX_PER_TEAM)
                if not picked:
                    raise RuntimeError(f"no legal opening squad at {season} GW{gw}")
                squad = sorted(p["id"] for p in picked)
                paid = {p["id"]: price_of[p["id"]] for p in picked}
                bank = BUDGET - sum(paid.values())
                moves = 0
            else:
                swaps, hits = [], 0
                if policy is not None:
                    swaps, hits = policy(PO.State(squad, bank, paid, ft, pos_of,
                                                  club_of, price_of, proj), case)
                for out, new in swaps:
                    bank += F.sell_price(price_of.get(out) or 0, paid.pop(out, None))
                    bank -= price_of[new]
                    paid[new] = price_of[new]
                gone = {out for out, _ in swaps}
                squad = sorted([i for i in squad if i not in gone]
                               + [new for _, new in swaps])
                check_squad(squad, bank, pos_of, club_of, {new for _, new in swaps})
                moves = len(swaps)
                ft = min(ft - (moves - hits) + 1, FT_LIMIT)

            chosen = select_fn(case) if select_fn else proj
            xi = S.best_xi(squad_players(squad, chosen, pos_of, club_of, price_of))
            if xi is None:
                continue
            actual = case["actual"]
            pts, subs = score_xi(xi.xi, xi.bench, xi.captain["id"],
                                 xi.vice["id"] if xi.vice else None, actual)
            records.append({"season": season, "gw": gw, "pts": pts - 4 * hits,
                            "subs": subs, "moves": moves, "hits": hits,
                            "cap_pts": actual.get(xi.captain["id"], (0, 0))[0],
                            "cap_id": xi.captain["id"],
                            "xi": [p["id"] for p in xi.xi]})
    return records


def oracle_and_field(cases):
    """Per gameweek: hindsight-best legal XI, and an eleven-average floor."""
    out = []
    for case in cases:
        actual = case["actual"]
        pool = [{"id": e["id"], "pos": e["element_type"], "club": e["team"]}
                for e in case["elements"]]
        oc = best_legal_xi_by(pool, lambda p: actual.get(p["id"], (0, 0))[0])
        played = [actual.get(p["id"], (0, 0))[0] for p in pool
                  if actual.get(p["id"], (0, 0))[1] > 0]
        out.append({"season": case["season"], "gw": case["gw"],
                    "oracle": oc[0] if oc else 0.0,
                    "field": mean(played) * 12 if played else 0.0})
    return out


# ------------------------------------------------------------------- policies
STARTS = (4, 8, 12, 16, 20)      # opening gameweeks, one squad chain each
_WORK = {}


def _policy_chain(job):
    """One (policy, season, start) chain, in a worker process."""
    name, season, start, xi_weeks = job
    if season not in _WORK:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        _WORK[season] = (BH.build_cases(con, [season], verbose=False, xg_weight=1.0),
                         load_prices(con, [season]))
        con.close()
    cases, prices = _WORK[season]

    def model(c):
        return BH.project(c, form_blend=F.FORM_BLEND)

    def xi_mean(c):
        weekly = PO.ahead(c, xi_weeks)
        return {i: sum(w[i] for w in weekly) / len(weekly) for i in weekly[0]}
    rule = name.removeprefix("last3/")
    recs = replay([c for c in cases if c["gw"] >= start], prices, [season],
                  last3_projection if rule != name else model, None,
                  policy=PO.parse(rule), select_fn=xi_mean if xi_weeks > 1 else None)
    return name, [(season, start, r["gw"], r["pts"], r["moves"], r["hits"]) for r in recs]


def compare_policies(names, seasons, starts=STARTS, jobs=None, xi_weeks=1):
    """{policy: {(season, gw): [mean points, moves, hits]}} averaged over
    ``starts``. One chain per season is dominated by its opening squad; several
    staggered chains are what make a 1-point difference readable."""
    work = [(n, s, st, xi_weeks) for s in seasons for st in starts for n in names]
    got = {n: {} for n in names}
    with ProcessPoolExecutor(jobs or max(1, (os.cpu_count() or 2) - 2)) as pool:
        for name, recs in pool.map(_policy_chain, work):
            for season, _start, gw, *vals in recs:
                got[name].setdefault((season, gw), []).append(vals)
    return {n: {k: [mean(col) for col in zip(*v)] for k, v in weeks.items()}
            for n, weeks in got.items()}


def report_policies(got, base, holdout):
    print(f"{'policy':<44}{'all':>7}{'tune':>7}{'hold':>7}{'moves':>7}{'hits':>6}"
          f"   vs {base} (95% CI)")
    for name, weeks in got.items():
        def avg(keep, col=0):
            v = [r[col] for k, r in weeks.items() if keep(k[0])]
            return mean(v) if v else float("nan")
        line = (f"{name:<44}{avg(lambda s: True):>7.2f}"
                f"{avg(lambda s: s != holdout):>7.2f}{avg(lambda s: s == holdout):>7.2f}"
                f"{avg(lambda s: True, 1):>7.2f}{avg(lambda s: True, 2):>6.2f}")
        if name != base:
            for label, keep in (("all", lambda s: True),
                                ("tune", lambda s: s != holdout),
                                ("hold", lambda s: s == holdout)):
                d = [weeks[k][0] - got[base][k][0] for k in weeks if keep(k[0])]
                if d:
                    m, lo, hi, p = paired_ci(d)
                    line += f"   {label} {m:+.2f} [{lo:+.2f},{hi:+.2f}] P={p:.3f}"
        print(line)


# -------------------------------------------------------------------- reporting
def paired_ci(diffs, draws=4000, seed=7):
    """(mean, lo, hi, P(mean > 0)) by bootstrap over gameweeks.

    Gameweeks are resampled as if independent. They are not quite: each season
    is one chain of squads, so read a borderline interval as wider than printed.
    """
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(sum(rng.choices(diffs, k=n)) / n for _ in range(draws))
    return (sum(diffs) / n, means[int(0.025 * draws)],
            means[int(0.975 * draws) - 1], sum(m > 0 for m in means) / draws)


def report(seasons, model, last3, oracle, verbose=True, holdout=None):
    """Compare replays keyed by (season, gameweek), never by list position.

    The two runs can skip different weeks (a season with no legal opening squad,
    say), and zipping the two lists then compares unrelated gameweeks. That
    happened, silently, and moved the headline delta by 0.2 pts/GW.
    """
    km = {(r["season"], r["gw"]): r for r in model}
    kb = {(r["season"], r["gw"]): r for r in last3}
    shared = [k for k in km if k in kb]
    if len(shared) != len(km) or len(shared) != len(kb):
        only_m = sorted(set(km) - set(kb))
        only_b = sorted(set(kb) - set(km))
        print(f"warning: replays cover different gameweeks; comparing {len(shared)}\n"
              f"  model only: {only_m}\n  last-3 only: {only_b}", file=sys.stderr)
    o = {(r["season"], r["gw"]): r for r in oracle}
    gm = [km[k] for k in shared]
    gb = [kb[k] for k in shared]

    def by_season(rows):
        out = {}
        for r in rows:
            out.setdefault(r["season"], []).append(r)
        return out

    m, b = by_season(gm), by_season(gb)

    header = (f"{'season':<10}{'GWs':>5}{'model/GW':>10}{'last-3/GW':>11}"
              f"{'delta':>8}{'oracle/GW':>11}{'regret':>8}{'field/GW':>10}"
              f"{'subs':>6}{'cap':>7}")
    if verbose:
        print(header)
        print("-" * len(header))

    tot = {"m": 0.0, "b": 0.0, "o": 0.0, "f": 0.0, "n": 0, "s": 0, "c": 0.0,
           "x": 0}
    for season in seasons:
        mr = m.get(season, [])
        if not mr:
            continue
        br = b.get(season, [])
        n = len(mr)
        mp = mean([r["pts"] for r in mr])
        bp = mean([r["pts"] for r in br]) if br else float("nan")
        orc = mean([o[(season, r["gw"])]["oracle"] for r in mr
                    if (season, r["gw"]) in o])
        fld = mean([o[(season, r["gw"])]["field"] for r in mr
                    if (season, r["gw"]) in o])
        if verbose:
            tag = f"{season}*" if season == holdout else season
            print(f"{tag:<10}{n:>5}{mp:>10.2f}{bp:>11.2f}{mp - bp:>+8.2f}"
                  f"{orc:>11.2f}{orc - mp:>8.2f}{fld:>10.2f}"
                  f"{sum(r['subs'] for r in mr) / n:>6.2f}"
                  f"{mean([r['cap_pts'] for r in mr]):>7.2f}")
        tot["m"] += mp * n
        tot["b"] += bp * n
        tot["o"] += orc * n
        tot["f"] += fld * n
        tot["s"] += sum(r["subs"] for r in mr)
        tot["x"] += sum(r.get("moves", 0) for r in mr)
        tot["c"] += mean([r["cap_pts"] for r in mr]) * n
        tot["n"] += n

    if not tot["n"]:
        print("nothing replayed", file=sys.stderr)
        return 1
    n = tot["n"]
    mp, bp = tot["m"] / n, tot["b"] / n
    orc, fld = tot["o"] / n, tot["f"] / n
    if verbose:
        print("-" * len(header))
        print(f"{'ALL':<10}{n:>5}{mp:>10.2f}{bp:>11.2f}{mp - bp:>+8.2f}"
              f"{orc:>11.2f}{orc - mp:>8.2f}{fld:>10.2f}"
              f"{tot['s'] / n:>6.2f}{tot['c'] / n:>7.2f}")
        print(f"\nmodel vs last-3 : {mp - bp:+.2f} pts/GW "
              f"({(mp - bp) * 38:+.1f} over a 38-gameweek season)")
        _d, lo, hi, pw = paired_ci([km[k]["pts"] - kb[k]["pts"] for k in shared])
        print(f"                  95% CI [{lo:+.2f}, {hi:+.2f}], "
              f"P(model better)={pw:.3f}")
        print(f"regret vs oracle: {orc - mp:.2f} pts/GW "
              f"({(orc - mp) / orc * 100:.0f}% of the ceiling left on the table)")
        print(f"autosubs        : {tot['s'] / n:.2f} per gameweek")
        print(f"transfers       : {tot['x'] / n:.2f} per gameweek")
        print(f"captain         : {tot['c'] / n:.2f} pts/GW "
              f"(an average player scores {fld / 12:.2f})")
        if holdout and holdout in m:
            def delta(keep):
                rows = [(r, kb[(r["season"], r["gw"])]) for r in gm if keep(r["season"])]
                if not rows:
                    return float("nan"), 0
                return (mean([a["pts"] - c["pts"] for a, c in rows]), len(rows))
            di, ni = delta(lambda x: x != holdout)
            dh, nh = delta(lambda x: x == holdout)
            print(f"\n* holdout {holdout}: excluded from every sweep from now on. The "
                  f"current constants\n  and threshold were chosen before it was held "
                  f"out, so it is only fully\n  clean for changes made after that.")
            print(f"  in-sample delta : {di:+.2f} pts/GW over {ni} GWs")
            print(f"  holdout delta   : {dh:+.2f} pts/GW over {nh} GWs")
        print("\nCaveat: injury and team news are not reconstructable, so every "
              "player is\nassumed available. Absolute points are an upper bound; "
              "compare the rows.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="start", type=int, default=None,
                    help="first gameweek to replay")
    ap.add_argument("--to", dest="end", type=int, default=None,
                    help="last gameweek to replay")
    ap.add_argument("--min-gain", type=float, default=DEFAULT_MIN_GAIN,
                    help="projected XI points a transfer must add to be taken "
                         f"(default {DEFAULT_MIN_GAIN})")
    ap.add_argument("--no-transfers", action="store_true",
                    help="hold the opening squad all season")
    ap.add_argument("--xg-weight", type=float, default=1.0,
                    help="1.0 = the shipped xG ratings (default), 0.0 = goals")
    ap.add_argument("--min-history", type=int, default=3)
    ap.add_argument("--shrink-k", type=float, default=None,
                    help="override SHRINK_K for the model run")
    ap.add_argument("--prev-prior", action="store_true",
                    help="shrink toward each player's previous-season pts/90")
    ap.add_argument("--holdout", default="auto",
                    help="season reported separately as untuned: a season name, "
                         "'auto' (latest complete season) or 'none'")
    ap.add_argument("--gk-captain", choices=("yes", "no"), default=None,
                    help="allow the armband on a goalkeeper (default: "
                         "squad.CAPTAIN_GK)")
    ap.add_argument("--policy", action="append", default=None, metavar="NAME",
                    help="compare transfer policies (repeatable), or 'all': "
                         + ", ".join(PO.NAMED) + ". The first is the baseline; "
                         "a last3/ prefix drives it with last-three averages")
    ap.add_argument("--season", action="append", default=None,
                    help="with --policy: restrict to a season (repeatable)")
    ap.add_argument("--xi-weeks", type=int, default=1,
                    help="with --policy: pick the XI on the mean of this many weeks")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args()
    if a.prev_prior:
        F.PREV_PRIOR = True
    if a.gk_captain is not None:
        S.CAPTAIN_GK = a.gk_captain == "yes"

    if not os.path.exists(DB):
        print(f"no {DB} -- run ./weekly data", file=sys.stderr)
        return 1
    con = sqlite3.connect(DB)
    counts = dict(con.execute(
        "SELECT season, COUNT(DISTINCT gw) FROM player_gw_hist GROUP BY season"))
    seasons = sorted(s for s, n in counts.items() if n >= 30)
    if a.xg_weight > 0:
        seasons = [s for s in seasons if s in BH.XG_SEASONS]
    if not seasons:
        print("no seasons to replay", file=sys.stderr)
        return 1

    if a.policy:
        con.close()
        holdout = BH.resolve_holdout(a.holdout, seasons)
        names = list(PO.NAMED) if "all" in a.policy else a.policy
        got = compare_policies(names, a.season or seasons, xi_weeks=a.xi_weeks)
        print(f"points per gameweek net of hits, mean of {len(STARTS)} staggered "
              f"squads per season; holdout {holdout}\n")
        report_policies(got, names[0], holdout)
        return 0

    if not a.quiet:
        print(f"building leak-free cases: {', '.join(seasons)}", flush=True)
    cases = BH.build_cases(con, seasons, min_history=a.min_history,
                           verbose=False, xg_weight=max(0.0, a.xg_weight))
    prices = load_prices(con, seasons)
    con.close()
    if a.start is not None:
        cases = [c for c in cases if c["gw"] >= a.start]
    if a.end is not None:
        cases = [c for c in cases if c["gw"] <= a.end]
    if not cases:
        print("nothing to replay", file=sys.stderr)
        return 1

    min_gain = None if a.no_transfers else a.min_gain
    if not a.quiet:
        print(f"{len(cases)} gameweeks | budget {BUDGET / 10:.1f}m | "
              f"1 FT/GW (bank to {FT_LIMIT}) | threshold "
              f"{'off' if min_gain is None else f'+{min_gain:.1f} XI pts'}\n",
              flush=True)

    model = replay(cases, prices, seasons,
                   lambda c: BH.project(c, shrink_k=a.shrink_k,
                                        form_blend=F.FORM_BLEND), min_gain)
    last3 = replay(cases, prices, seasons, last3_projection, min_gain)
    oracle = oracle_and_field(cases)
    order = [s for s in seasons if any(r["season"] == s for r in model)]
    return report(order, model, last3, oracle, verbose=not a.quiet,
                  holdout=BH.resolve_holdout(a.holdout, order))


if __name__ == "__main__":
    sys.exit(main())
