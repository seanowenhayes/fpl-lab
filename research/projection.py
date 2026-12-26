#!/usr/bin/env python3
"""The shipped player projection: team ratings, shrunk player rates, form.

Projection = shrunk pts/90 x expected minutes x fixture multiplier, blended
with recent form. The fixture multiplier comes from the Maher-style ratings in
research/odds_vs_fdr.py, fitted on team xG. Constants are evidence-based; see
research/FINDINGS.md and research/backtest_hist.py --sweep.

The 1- and 2-transfer search that used to live here (as fernandes_2for1.py)
is research/transfers.py.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import urllib.request
from dataclasses import astuple, dataclass, replace  # noqa: F401
from datetime import date, datetime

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

FORECAST_WEEKS = 8        # gameweeks of forecasts that fpl.db stores and pages show

USE_XG = True             # fit team ratings on expected goals when available
                          # (`team_xg_by_fixture`, below). Measured on 105
                          # gameweeks, 30,529 player-gameweeks: played-only MAE
                          # 1.927 -> 1.922, top-10 mean actual 4.41 -> 4.57
                          # (P=0.999), captain 6.07 -> 6.46. See FINDINGS.md.


@dataclass(frozen=True)
class Params:
    """Every setting that changes :func:`project_with`'s output.

    Pass one explicitly instead of rebinding the module constants: anything
    that caches projections can then key on ``astuple(params)`` and cannot go
    stale when a setting is added. ``current_params()`` reads the module
    constants above, which remain the documented defaults and the hook the
    CLIs override.
    """
    shrink_k: float
    min_shrink: float
    min_prior: float
    form_blend: float
    form_min_games: int
    cs_elasticity: float
    att_elasticity: float
    prev_prior: bool
    prev_prior_k: float


def current_params(**overrides):
    """A :class:`Params` from the module constants, with ``overrides`` applied."""
    p = Params(SHRINK_K, MIN_SHRINK, MIN_PRIOR, FORM_BLEND, FORM_MIN_GAMES,
               CS_ELASTICITY, ATT_ELASTICITY, PREV_PRIOR, PREV_PRIOR_K)
    return replace(p, **overrides) if overrides else p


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
        club = gw_club(con)
        xg = {(ev, team): total for ev, team, total in con.execute(
            f"SELECT p.gw, {club}, SUM(p.expected_goals) FROM player_gw p "
            "JOIN elements e ON e.id = p.element_id "
            f"WHERE p.expected_goals IS NOT NULL GROUP BY p.gw, {club}")}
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



def gw_club(con):
    """SQL for a player-gameweek's club: player_gw.team_id (the club that week,
    stored by build_db) where present, else elements.team_id (the club today).
    Older databases have no player_gw.team_id, hence the check. Expects the
    aliases p (player_gw) and e (elements)."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(player_gw)")}
    return "COALESCE(p.team_id, e.team_id)" if "team_id" in cols else "e.team_id"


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


def shrink_target(pm, prior, params=None):
    """The rate a player is shrunk toward: his own last season, itself shrunk to
    the positional mean ``pm``; or ``pm`` when there is no usable prior."""
    q = params or current_params()
    if not q.prev_prior or prior is None:
        return pm
    pts, mins = prior
    if not mins or mins <= 0:
        return pm
    return (pts + q.prev_prior_k * pm) / (mins / 90.0 + q.prev_prior_k)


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


def fixture_forecast(rat, short, fixtures, gw):
    """One (team, opponent, home, goals for, goals against, clean-sheet chance)
    per team-fixture, so a double gameweek contributes two rows for a team."""
    out = []
    for tid, games in gw_fixtures(fixtures, gw).items():
        for opp, home in games:
            if tid not in short or opp not in short:
                continue
            # predict() takes the home side first, whichever team this row is for
            if home:
                lam_for, lam_against = rat.predict(short[tid], short[opp])
            else:
                lam_against, lam_for = rat.predict(short[opp], short[tid])
            out.append((tid, opp, home, lam_for, lam_against, math.exp(-lam_against)))
    return out


def team_totals(forecast):
    """{team: (goals for, goals against, chance of a clean sheet)} for a gameweek.

    Goals add up over a double gameweek. The clean sheet is the chance of at
    least one: a double can bring two, but a single probability is what the
    team_fixture_proj column promises."""
    out = {}
    for tid, _opp, _home, lam_for, lam_against, p_cs in forecast:
        f, a, cs = out.get(tid, (0.0, 0.0, 0.0))
        out[tid] = (f + lam_for, a + lam_against, 1.0 - (1.0 - cs) * (1.0 - p_cs))
    return out


RETURN_DATE = re.compile(r"(?:Suspended until|Expected back) (\d{1,2} [A-Z][a-z]{2})\b")


def gameweek_clock(events, gw):
    """None for the next gameweek (or an unknown one), else that gameweek's
    deadline date. :func:`availability` reads news only past next week."""
    ev = next((x for x in events if x["id"] == gw), None)
    nxt = next((x for x in events if x.get("is_next")), None)
    if ev is None or nxt is None or gw <= nxt["id"]:
        return None
    return date.fromisoformat(ev["deadline_time"][:10])


def return_date(news, near):
    """The date in FPL's news line, in whichever year is closest to ``near``."""
    m = RETURN_DATE.search(news or "")
    if not m:
        return None
    options = []
    for year in (near.year - 1, near.year, near.year + 1):
        try:
            options.append(datetime.strptime(f"{m[1]} {year}", "%d %b %Y").date())
        except ValueError:                       # 29 Feb in a common year
            pass
    return min(options, key=lambda d: abs(d - near), default=None)


def availability(e, on=None):
    """Probability a player features, from FPL's own status fields.

    FPL's percentage is about the *next* gameweek. For later ones pass ``on``,
    the deadline date: a dated absence ends on its date, a doubt is assumed
    resolved, and an absence with no date (or a transfer away) stays out.

    ``chance_of_playing_next_round`` is published as 0/25/50/75 for doubtful
    players, so use it directly instead of collapsing everyone who isn't
    "available" to a flat 35%.
    """
    chance = e.get("chance_of_playing_next_round")
    if on is not None:
        if e.get("status") == "u":
            return 0.0
        back = return_date(e.get("news"), on)
        if back is not None:
            return 1.0 if on >= back else 0.0
        if chance is not None:
            return 1.0 if float(chance) > 0 else 0.0
    if chance is not None:
        return max(0.0, min(float(chance), 100.0) / 100.0)
    return 1.0 if e.get("status", "a") == "a" else 0.0


def project(boot, fixtures, gw, trace=None, xg=None, params=None):
    """Return {element_id: projected points for gw}. ``trace`` and ``params``: see
    :func:`project_with`. ``xg``: see :func:`build_ratings`."""
    rat, short = build_ratings(boot, fixtures, xg)
    prior = prev_season_totals() if PREV_PRIOR else None
    return project_with(rat, short, boot["elements"], fixtures, gw,
                        prior_totals=prior, params=params,
                        on=gameweek_clock(boot["events"], gw), trace=trace)


def project_with(rat, short, elements, fixtures, gw, team_games=None,
                 prior_totals=None, params=None, on=None, trace=None):
    """Project one gameweek given ratings, team names and a player snapshot.

    Split out from :func:`project` so the backtest can feed it a *leak-free*
    snapshot (season-to-date totals from earlier gameweeks only) without
    touching the live bootstrap payload. ``team_games`` defaults to counting
    finished fixtures in ``fixtures``; pass it explicitly when replaying.
    ``prior_totals`` ({id: (points, minutes)} last season) is used only when
    ``prev_prior`` is on. ``params`` defaults to :func:`current_params`.
    ``on`` is the deadline date when ``gw`` is beyond the next gameweek.

    Pass a dict as ``trace`` to have it filled with how each projection was
    reached: {element_id: {"why_zero", "steps", "final"}}. The steps' ``delta``
    values add up to ``final``. ``why_zero`` is "blank" or "no minutes" for a
    player who was never projected, and None otherwise.
    """
    q = params or current_params()
    by_team = gw_fixtures(fixtures, gw)

    # one row per team-fixture: a double gameweek contributes two.
    per_fixture = fixture_forecast(rat, short, fixtures, gw)
    if not per_fixture:
        if trace is not None:
            trace.update((e["id"], {"why_zero": "blank", "steps": [], "final": 0.0})
                         for e in elements)
        return {}, by_team, short, 0.0, 0.0, {}, {}

    # league reference levels, per fixture, computed from this gw's fixture set
    mean_lam = sum(r[3] for r in per_fixture) / len(per_fixture)
    mean_cs = sum(r[5] for r in per_fixture) / len(per_fixture)

    # aggregates for display
    totals = team_totals(per_fixture)
    lams = {tid: t[0] for tid, t in totals.items()}
    css = {tid: t[2] for tid, t in totals.items()}

    # multiplier of every fixture relative to an average fixture, summed per
    # team so a double gameweek naturally doubles the base.
    mult, each = {}, {}
    for tid, _opp, _home, lam_for, _lam_against, p_cs in per_fixture:
        att = 1 + q.att_elasticity * (lam_for - mean_lam) / max(mean_lam, 0.5)
        dfn = 1 + q.cs_elasticity * (p_cs - mean_cs) / max(mean_cs, 0.05)
        att, dfn = max(0.70, min(1.40, att)), max(0.70, min(1.40, dfn))
        a, d = mult.get(tid, (0.0, 0.0))
        mult[tid] = (a + att, d + dfn)
        each.setdefault(tid, []).append((att, dfn))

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
            if trace is not None:
                trace[e["id"]] = {"why_zero": "blank" if tid not in by_team
                                  else "no minutes", "steps": [], "final": 0.0}
            continue
        tg = max(team_games.get(tid, 1), 1)
        # expected minutes: observed mean, shrunk toward a squad-average prior
        exp_min = min((e["minutes"] + q.min_shrink * q.min_prior) / (tg + q.min_shrink), 90.0)
        # shrunk rate; empirical-Bayes: k pseudo-games at the positional mean
        pm = pos_mean.get(e["element_type"], 5.0)
        target = shrink_target(pm, (prior_totals or {}).get(e["id"]), q)
        n90 = max(e["minutes"] / 90.0, 0.1)
        rate = (e["total_points"] + q.shrink_k * target) / (n90 + q.shrink_k)
        base = rate * exp_min / 90.0
        att_mult, def_mult = mult.get(tid, (1.0, 1.0))
        m = def_mult if e["element_type"] in (GK, DEF) else att_mult
        pts = before_form = base * m
        # Blend in the player's own recent form. The ratings/rate model is
        # smooth and slow; `form` is the last five gameweeks, so a player who
        # has just lost his place (or won one) is picked up immediately.
        # Deliberately *not* rescaled to a per-90 rate -- see FORM_BLEND.
        form = e.get("form")
        blended = form not in (None, "") and q.form_blend and tg >= q.form_min_games
        if blended:
            pts = (1.0 - q.form_blend) * pts + q.form_blend * float(form)
        chance = availability(e, on)
        proj[e["id"]] = max(0.0, pts * chance)
        if trace is not None:
            games = [(opp, home) for opp, home in by_team[tid]
                     if tid in short and opp in short]
            trace[e["id"]] = _trace(
                e, target, rate, exp_min, base,
                [(opp, home, pair[0 if e["element_type"] not in (GK, DEF) else 1])
                 for (opp, home), pair in zip(games, each.get(tid, []))],
                before_form, float(form) if blended else None, q.form_blend, pts,
                chance, proj[e["id"]])
    return proj, by_team, short, mean_cs, mean_lam, css, lams


def _trace(e, target, rate, exp_min, base, games, before_form, form, form_blend,
           pts, chance, final):
    """One player's steps for :func:`project_with`, from the numbers it used.

    The first game adjusts the average-fixture projection; each further game
    adds a whole one. ``form`` is None when it was not blended in.
    """
    steps = [{"step": "rate", "delta": rate, "points": e["total_points"],
              "minutes": e["minutes"], "target": target},
             {"step": "minutes", "delta": base - rate, "expected": exp_min}]
    for n, (opp, home, m) in enumerate(games):
        steps.append({"step": "fixture", "delta": base * (m if n else m - 1.0),
                      "opponent": opp, "home": home, "multiplier": m, "extra": n > 0})
    steps += [{"step": "form", "delta": pts - before_form, "form": form,
               "weight": form_blend if form is not None else 0.0},
              {"step": "availability", "delta": pts * chance - pts, "chance": chance}]
    if final != pts * chance:                    # a negative total is raised to zero
        steps.append({"step": "floor", "delta": final - pts * chance})
    return {"why_zero": None, "steps": steps, "final": final}


def project_horizon(boot, fixtures, gws, params=None):
    """Mean projected points per GW across a run of gameweeks (GW8-11 etc)."""
    acc, info = {}, None
    for gw in gws:
        p, fx, short, mcs, ml, css, lams = project(boot, fixtures, gw, params=params)
        for k, v in p.items():
            acc[k] = acc.get(k, 0.0) + v
        info = (mcs, ml)
    n = max(len(gws), 1)
    return ({k: v / n for k, v in acc.items()}, info[0], info[1])


# ----------------------------------------------------------------------- squad io
SNAPSHOT = os.path.join(HERE, "cache", "my-team.json")
ENTRY_FILE = os.path.join(os.path.dirname(HERE), ".fpl.json")


def load_squad(entry, gw=None):
    """Return (element_ids, bank, {element: purchase_price}, meta).

    Prefers cache/my-team.json, which mirrors the authenticated /api/my-team/
    payload (real bank, real selling prices, real chip state). That endpoint is
    behind DataDome and 403s anything that isn't a real browser, so it cannot be
    fetched from here -- refresh the snapshot through the browser:
        navigate to https://fantasy.premierleague.com/robots.txt
        fetch('/api/my-team/<entry>/', {credentials:'include'})
    Falls back to the public picks endpoint, which is up to one gameweek stale
    and reports its own bank/price fields rather than yours. ``entry`` is only
    used there; None means the one in .fpl.json.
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
                                 "made": t.get("made"),
                                 "chips": snap.get("chips", {}),
                                 "updated": snap.get("picks_last_updated")}
    # no snapshot: fall back to the newest gameweek the public picks endpoint has
    if entry is None:
        with open(ENTRY_FILE) as fh:
            entry = json.load(fh)["entry_id"]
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
             "ft": None, "chips": {}, "updated": None})


def slim(boot):
    """{id: the few bootstrap fields the squad searches read}.

    Small enough for a page to cache a search on everything it was given."""
    return {e["id"]: {k: e[k] for k in ("id", "web_name", "team", "element_type",
                                        "now_cost")} for e in boot["elements"]}


def selling_prices(squad, el, purchases, meta):
    """{id: what FPL pays you}: the snapshot's own price, or the rule without one."""
    known = meta.get("selling") or {}
    return {i: known.get(i) or sell_price(el[i]["now_cost"], purchases.get(i))
            for i in squad}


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
