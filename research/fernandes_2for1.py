#!/usr/bin/env python3
"""Price the B.Fernandes sale: is the 11.8m better as one premium or two players?

Projects GW8 points for every squad variant reachable by
  (a) no transfer,
  (b) one transfer out,
  (c) two transfers out (the 2-for-1),
picks the best legal XI and captain for each, and ranks by projected points.

Projection = shrunk pts/90 x expected minutes x fixture multiplier.
Fixture multiplier comes from the Ratings model in research/odds_vs_fdr.py,
fitted on this season's finished matches (that model matched the betting
market to within 1.3% Brier in the backtest).

Usage:
    python3 research/fernandes_2for1.py [--entry 1454612] [--gw 8] [--top 12]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
sys.path.insert(0, HERE)

import squad as S  # noqa: E402
from odds_vs_fdr import Ratings  # noqa: E402

API = "https://fantasy.premierleague.com/api"
UA = "Mozilla/5.0 (compatible; fpl-research/1.0)"

GK, DEF, MID, FWD = S.GK, S.DEF, S.MID, S.FWD
POS_NAME = S.POS_NAME
SQUAD_SHAPE = S.SQUAD_SHAPE

SHRINK_K = 3.0            # pseudo-games pulling a player's rate to the positional mean
                          # Flat between 3 and 30 on five seasons of history
                          # (0.010 pooled MAE across the whole range), so this is
                          # left alone rather than tuned to a grid edge.
MIN_SHRINK = 6.0          # pseudo-games shrinking expected minutes
MIN_PRIOR = 24.0          # prior expected minutes per team match
                          # (11 starters x 90 / 25-man squad = 39.6, but a
                          #  player who is averaging under a start is far more
                          #  likely to stay a substitute than to start: the
                          #  backtest puts the MAE-optimal prior near 24)
                          # Confirmed on 174 gameweeks: played-only MAE is flat
                          # from 21 to 30 (1.935) and rises below 18. Pooled MAE
                          # keeps falling to the grid edge, but that is the
                          # point mass of players who never got on the pitch
                          # rewarding under-projection -- do not chase it.
FORM_BLEND = 0.3          # weight on FPL's own last-5-gameweek `form`
                          # Re-derived on five full seasons
                          # (research/backtest_hist.py --sweep, 174 gameweeks,
                          # 84,839 player-gameweeks): 0.3 is the pooled-MAE
                          # optimum (1.505) and beats 0.5 on played-only MAE by
                          # 0.031, 95% CI [0.028, 0.034], P(model better)=1.000.
                          # Blending at all is now evidence-based: rho 0.504 at
                          # 0 -> 0.547 at 0.3. Only rank correlation still
                          # argues for 0.5 (rho 0.553), which is why 0.3-0.4 is
                          # a plateau rather than a peak. The old 0.5 came from
                          # four gameweeks.
                          #
                          # `form` is blended in as points-per-expected-game, NOT
                          # rescaled by the minutes it was actually earned in.
                          # That rescaling is the tidier decomposition (rate
                          # blended into rate, minutes applied once) and it was
                          # implemented and measured: on 105 gameweeks
                          # played-only MAE is flat (1.912 vs 1.917) but rank
                          # correlation falls 0.546 -> 0.519 and top-10 mean
                          # actual 4.56 -> 4.44, and no blend weight recovers
                          # it. Recent points-per-90 runs 5.16 for players
                          # averaging under 45 min/GW against 3.55 for 75+, so
                          # rescaling inflates anyone whose role just changed.
                          # Keep the coupling; see FINDINGS.md.
FORM_MIN_GAMES = 3        # do not blend before a team has this many matches
CS_ELASTICITY = 0.55      # defender sensitivity to clean-sheet probability
ATT_ELASTICITY = 0.45     # attacker sensitivity to team goal expectation

PREV_PRIOR = False        # shrink each player toward his own previous-season
                          # pts/90 instead of the positional mean. Off until it
                          # wins the decision replay -- see FINDINGS.md.
PREV_PRIOR_K = 5.0        # pseudo-90s pulling last season's rate to the
                          # positional mean (a 3-appearance season is mostly prior)

USE_XG = True             # fit team ratings on expected goals when available
                          # (`team_xg_by_fixture`, below). Measured on 105
                          # gameweeks, 30,529 player-gameweeks: played-only MAE
                          # 1.927 -> 1.922, top-10 mean actual 4.41 -> 4.57
                          # (P=0.999), captain 6.07 -> 6.46. See FINDINGS.md.


# ------------------------------------------------------------------ team xg
def team_xg_by_fixture(con=None):
    """{fixture_id: (xg_home, xg_away)} for finished fixtures, or {}.

    A player's expected_goals is his own, so a team's is the sum over its
    players for that gameweek. That is exact only when the team plays once in
    the gameweek: ``/event/{gw}/live/`` aggregates a double gameweek into one
    row per player, so a team playing twice cannot be split per fixture and
    those fixtures are skipped rather than given the doubled total.

    Returns {} when fpl.db is absent or has no xG yet, which makes the caller
    fall back to actual goals -- the same thing the model did before.
    """
    own = con is None
    if own:
        if not os.path.exists(DB):
            return {}
        try:
            con = sqlite3.connect(DB)
        except sqlite3.Error:
            return {}
    try:
        fx = con.execute("SELECT id, event, team_h, team_a FROM fixtures "
                         "WHERE finished = 1").fetchall()
        if not fx:
            return {}
        per_event = {}
        for fid, ev, th, ta in fx:
            per_event.setdefault((ev, th), []).append(fid)
            per_event.setdefault((ev, ta), []).append(fid)
        xg = {(ev, team): total for ev, team, total in con.execute(
            "SELECT p.gw, e.team_id, SUM(p.expected_goals) FROM player_gw p "
            "JOIN elements e ON e.id = p.element_id "
            "WHERE p.expected_goals IS NOT NULL GROUP BY p.gw, e.team_id")}
        out = {}
        for fid, ev, th, ta in fx:
            if len(per_event[(ev, th)]) != 1 or len(per_event[(ev, ta)]) != 1:
                continue
            h, a = xg.get((ev, th)), xg.get((ev, ta))
            if h is None or a is None:
                continue
            out[fid] = (h, a)
        return out
    except sqlite3.Error:
        return {}
    finally:
        if own and con is not None:
            con.close()



def prev_season_totals(con=None):
    """{element_id: (total_points, minutes)} for the last completed season.

    Read from ``player_gw_hist`` by stable ``element_code`` and mapped to this
    season's ids through ``elements.code``, so a player who changed club is
    still matched. Returns {} when the history is absent.
    """
    own = con is None
    if own:
        if not os.path.exists(DB):
            return {}
        con = sqlite3.connect(DB)
    try:
        start = con.execute("SELECT MIN(deadline_time) FROM events").fetchone()[0]
        year = int(str(start)[:4])
        current = f"{year}-{(year + 1) % 100:02d}"
        row = con.execute("SELECT MAX(season) FROM player_gw_hist WHERE season < ?",
                          (current,)).fetchone()
        if not row or not row[0]:
            return {}
        return {eid: (pts, mins) for eid, pts, mins in con.execute(
            "SELECT e.id, SUM(h.total_points), SUM(h.minutes) "
            "FROM player_gw_hist h JOIN elements e ON e.code = h.element_code "
            "WHERE h.season = ? GROUP BY e.id", (row[0],))}
    except (sqlite3.Error, TypeError, ValueError):
        return {}
    finally:
        if own:
            con.close()


def shrink_target(pm, prior):
    """The rate a player is shrunk toward: his own last season, itself shrunk to
    the positional mean ``pm``; or ``pm`` when there is no usable prior."""
    if not PREV_PRIOR or prior is None:
        return pm
    pts, mins = prior
    if not mins or mins <= 0:
        return pm
    return (pts + PREV_PRIOR_K * pm) / (mins / 90.0 + PREV_PRIOR_K)


def get(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


# ------------------------------------------------------------------ projections
def build_ratings(boot, fixtures, xg=None):
    """Fit the ratings model on finished matches only, walk-forward.

    ``xg`` maps fixture id -> (xg_home, xg_away); pass it to fit the ratings on
    expected goals instead of actual ones. Fixtures without an entry fall back
    to goals, so a partially covered season still walks forward sensibly.
    """
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    if xg is None:
        xg = team_xg_by_fixture() if USE_XG else {}
    rat = Ratings()
    done = sorted([f for f in fixtures if f["finished"] and f["team_h_score"] is not None],
                  key=lambda f: (f["event"] or 0, f["kickoff_time"] or ""))
    prev = None
    for f in done:
        if prev is not None and f["event"] != prev:
            pass
        gh, ga = float(f["team_h_score"]), float(f["team_a_score"])
        pair = xg.get(f["id"]) if xg else None
        if pair is not None:
            gh, ga = pair
        rat.update(short[f["team_h"]], short[f["team_a"]], gh, ga)
        prev = f["event"]
    return rat, short


def gw_fixtures(fixtures, gw):
    """{team_id: [(opponent_id, was_home), ...]} -- a list, so double
    gameweeks are aggregated instead of silently overwritten."""
    out = {}
    for f in fixtures:
        if f["event"] != gw:
            continue
        out.setdefault(f["team_h"], []).append((f["team_a"], True))
        out.setdefault(f["team_a"], []).append((f["team_h"], False))
    return out


def availability(e):
    """Probability a player features, from FPL's own status fields.

    ``chance_of_playing_next_round`` is published as 0/25/50/75 for doubtful
    players, so use it directly instead of collapsing everyone who isn't
    "available" to a flat 35%.
    """
    chance = e.get("chance_of_playing_next_round")
    if chance is not None:
        return max(0.0, min(float(chance), 100.0) / 100.0)
    return 1.0 if e.get("status", "a") == "a" else 0.0


def project(boot, fixtures, gw):
    """Return {element_id: projected points for gw}."""
    rat, short = build_ratings(boot, fixtures)
    prior = prev_season_totals() if PREV_PRIOR else None
    return project_with(rat, short, boot["elements"], fixtures, gw,
                        prior_totals=prior)


def project_with(rat, short, elements, fixtures, gw, team_games=None,
                 prior_totals=None):
    """Project one gameweek given ratings, team names and a player snapshot.

    Split out from :func:`project` so the backtest can feed it a *leak-free*
    snapshot (season-to-date totals from earlier gameweeks only) without
    touching the live bootstrap payload. ``team_games`` defaults to counting
    finished fixtures in ``fixtures``; pass it explicitly when replaying.
    ``prior_totals`` ({id: (points, minutes)} last season) is used only when
    ``PREV_PRIOR`` is on.
    """
    by_team = gw_fixtures(fixtures, gw)

    # one row per team-fixture: a double gameweek contributes two.
    per_fixture = []
    for tid, games in by_team.items():
        for opp, home in games:
            if tid not in short or opp not in short:
                continue
            lh, la = rat.predict(short[tid], short[opp])
            lam_for, lam_against = (lh, la) if home else (la, lh)
            per_fixture.append((tid, lam_for, lam_against, math.exp(-lam_against)))
    if not per_fixture:
        return {}, by_team, short, 0.0, 0.0, {}, {}

    # league reference levels, per fixture, computed from this gw's fixture set
    mean_lam = sum(r[1] for r in per_fixture) / len(per_fixture)
    mean_cs = sum(r[3] for r in per_fixture) / len(per_fixture)

    lams, css = {}, {}
    # aggregates for the DB / display: total goal expectancy, and the chance of
    # at least one clean sheet (a double gameweek can clean-sheet twice, but a
    # single probability is what the team_fixture_proj column promises).
    for tid, lam_for, _lam_against, p_cs in per_fixture:
        lams[tid] = lams.get(tid, 0.0) + lam_for
        css[tid] = 1.0 - (1.0 - css.get(tid, 0.0)) * (1.0 - p_cs)

    # multiplier of every fixture relative to an average fixture, summed per
    # team so a double gameweek naturally doubles the base.
    mult = {}
    for tid, lam_for, _lam_against, p_cs in per_fixture:
        att = 1 + ATT_ELASTICITY * (lam_for - mean_lam) / max(mean_lam, 0.5)
        dfn = 1 + CS_ELASTICITY * (p_cs - mean_cs) / max(mean_cs, 0.05)
        att, dfn = max(0.70, min(1.40, att)), max(0.70, min(1.40, dfn))
        a, d = mult.get(tid, (0.0, 0.0))
        mult[tid] = (a + att, d + dfn)

    # positional mean pts/90 for shrinkage
    by_pos = {}
    for e in elements:
        if e["minutes"] >= 180:
            by_pos.setdefault(e["element_type"], []).append(e["total_points"] / e["minutes"] * 90)
    pos_mean = {p: (sum(v) / len(v)) for p, v in by_pos.items()}

    # observed minutes per team match (players with a fixture only)
    if team_games is None:
        team_games = {}
        for f in fixtures:
            if f["finished"]:
                for t in (f["team_h"], f["team_a"]):
                    team_games[t] = team_games.get(t, 0) + 1

    proj = {}
    for e in elements:
        tid = e["team"]
        if tid not in by_team or e["minutes"] <= 0:
            proj[e["id"]] = 0.0
            continue
        tg = max(team_games.get(tid, 1), 1)
        # expected minutes: observed mean, shrunk toward a squad-average prior
        exp_min = min((e["minutes"] + MIN_SHRINK * MIN_PRIOR) / (tg + MIN_SHRINK), 90.0)
        # shrunk rate; empirical-Bayes: k pseudo-games at the positional mean
        pm = pos_mean.get(e["element_type"], 5.0)
        target = shrink_target(pm, (prior_totals or {}).get(e["id"]))
        n90 = max(e["minutes"] / 90.0, 0.1)
        rate = (e["total_points"] + SHRINK_K * target) / (n90 + SHRINK_K)
        base = rate * exp_min / 90.0
        att_mult, def_mult = mult.get(tid, (1.0, 1.0))
        m = def_mult if e["element_type"] in (GK, DEF) else att_mult
        pts = base * m
        # Blend in the player's own recent form. The ratings/rate model is
        # smooth and slow; `form` is the last five gameweeks, so a player who
        # has just lost his place (or won one) is picked up immediately.
        # Deliberately *not* rescaled to a per-90 rate -- see FORM_BLEND.
        form = e.get("form")
        if form not in (None, "") and FORM_BLEND and tg >= FORM_MIN_GAMES:
            pts = (1.0 - FORM_BLEND) * pts + FORM_BLEND * float(form)
        proj[e["id"]] = max(0.0, pts * availability(e))
    return proj, by_team, short, mean_cs, mean_lam, css, lams


def project_horizon(boot, fixtures, gws):
    """Mean projected points per GW across a run of gameweeks (GW8-11 etc)."""
    acc, info = {}, None
    for gw in gws:
        p, fx, short, mcs, ml, css, lams = project(boot, fixtures, gw)
        for k, v in p.items():
            acc[k] = acc.get(k, 0.0) + v
        info = (mcs, ml)
    n = max(len(gws), 1)
    return ({k: v / n for k, v in acc.items()}, info[0], info[1])


# ----------------------------------------------------------------------- squad io
SNAPSHOT = os.path.join(HERE, "cache", "my-team.json")


def load_squad(entry, gw=None):
    """Return (element_ids, bank, {element: purchase_price}, meta).

    Prefers cache/my-team.json, which mirrors the authenticated /api/my-team/
    payload (real bank, real selling prices, real chip state). That endpoint is
    behind DataDome and 403s anything that isn't a real browser, so it cannot be
    fetched from here -- refresh the snapshot through the browser:
        navigate to https://fantasy.premierleague.com/robots.txt
        fetch('/api/my-team/<entry>/', {credentials:'include'})
    Falls back to the public picks endpoint, which is up to one gameweek stale
    and reports its own bank/price fields rather than yours.
    """
    if os.path.exists(SNAPSHOT):
        snap = json.load(open(SNAPSHOT))
        ids = [p["element"] for p in sorted(snap["picks"], key=lambda p: p["position"])]
        bank = snap["transfers"]["bank"]
        paid = {p["element"]: p["purchase_price"] for p in snap["picks"]}
        sells = {p["element"]: p["selling_price"] for p in snap["picks"]}
        t = snap["transfers"]
        ft_left = max(int(t.get("limit") or 0) - int(t.get("made") or 0), 0)
        return ids, bank, paid, {"source": "snapshot", "selling": sells,
                                 "ft": ft_left, "ft_raw": t.get("limit"),
                                 "made": t.get("made"), "cost_api": t.get("cost"),
                                 "hit": snap["transfers"]["cost"],
                                 "chips": snap.get("chips", {}),
                                 "updated": snap.get("picks_last_updated")}
    # no snapshot: fall back to the newest gameweek the public picks endpoint has
    boot = get("/bootstrap-static/")
    evs = [e for e in boot["events"] if e["finished"]]
    gw = evs[-1]["id"] if evs else 1
    picks = get(f"/entry/{entry}/event/{gw}/picks/")
    hist = picks["entry_history"]
    purchases = {}
    try:
        for t in get(f"/entry/{entry}/transfers/"):
            purchases[t["element_in"]] = t.get("element_in_cost") or 0
    except Exception:                                          # noqa: BLE001
        pass
    return ([p["element"] for p in picks["picks"]], hist["bank"], purchases,
            {"source": "public picks (STALE)", "selling": {},
             "ft": None, "hit": None, "chips": {}, "updated": None})


def sell_price(now_cost, paid):
    if not paid:
        return now_cost
    if now_cost <= paid:
        return now_cost
    return paid + (now_cost - paid) // 2


# --------------------------------------------------------------------- selection
_IDX = {}


def p_of(eid):
    return _IDX[eid]


def best_xi(ids, proj):
    """Score of the best legal XI (+ captain double) among ``ids``."""
    return S.score_ids(ids, proj, _IDX)


def score_ids(ids, proj):
    """XI + captain double, with the captain constrained to the XI."""
    return S.score_ids(ids, proj, _IDX)


def best_xi_detail(ids, proj):
    """Full XI detail: score, starting XI, captain, vice and bench."""
    squad = [{"id": i, "pos": _IDX[i], "proj": proj.get(i, 0.0)} for i in ids]
    return S.best_xi(squad)


# -------------------------------------------------------------------------- main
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
        global FORM_BLEND
        FORM_BLEND = max(0.0, min(1.0, a.form_blend))

    entry = a.entry
    if entry is None:
        fp = os.path.join(os.path.dirname(HERE), ".fpl.json")
        entry = json.load(open(fp))["entry_id"] if os.path.exists(fp) else 1454612

    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    gw = a.gw or next(e["id"] for e in boot["events"] if e["is_next"])

    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    global _IDX
    _IDX = {e["id"]: e["element_type"] for e in boot["elements"]}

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
              f"| FT {meta['ft']} | hit in the GW being scored ({meta['hit']} pts) "
              f"| chips left: {[k for k,v in meta['chips'].items() if 'available' in str(v)]}")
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
    keep = FORM_BLEND
    globals()["FORM_BLEND"] = 0.0
    try:
        proj0, _, _ = project_horizon(boot, fixtures, list(range(gw, gw + a.horizon)))
        gain0 = score_ids(ids, proj0) - score_ids(squad, proj0)
    finally:
        globals()["FORM_BLEND"] = keep

    if ntr and abs(gain) > 0.3:
        share = "most of it" if abs(gain0 / gain) < 0.5 else "only some of it"
        print(f"\nrobustness: with the form blend off this move is {gain0:+.2f}/GW "
              f"(vs {gain:+.2f}) -- {share} is last-5-gameweek form.")
        print("  form is the least reliable input here; --form-blend 0 shows the "
              "fixtures-only view.")

    if ntr == 0 or net_gain < 0.25:
        print(f"\nVERDICT: HOLD. best net gain is only {net_gain:+.2f}/GW -- not worth a transfer.")
    elif gain0 < 0.25 and gain >= 0.25:
        print(f"\nVERDICT: HOLD for now. The gain is {gain0:+.2f}/GW without the form term, "
              f"so the case rests on a hot streak rather than fixtures or role.")
    elif hits == 0:
        print(f"\nVERDICT: {ntr} transfer(s) on your {ft_available} free -> do it "
              f"({gain:+.2f}/GW over {a.horizon} GWs = {gain * a.horizon:+.1f} pts).")
    else:
        be = 4.0 * hits / net_gain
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
