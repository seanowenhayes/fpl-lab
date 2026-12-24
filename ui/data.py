"""Everything a page reads: the two databases, the snapshot and the FPL API.

Read-only by construction. Both databases open with ``mode=ro``, so a page
cannot write to `journal.db`, which cannot be regenerated. `journal.connect()`
and `journal.entry_picks()` can write, so pages must not call them.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import contextmanager

import pandas as pd
import streamlit as st

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESEARCH = os.path.join(ROOT, "research")
if RESEARCH not in sys.path:
    sys.path.insert(0, RESEARCH)

import backtest as BT  # noqa: E402
import barry_upgrade as B  # noqa: E402
import chip_calendar as CC  # noqa: E402
import chips as C  # noqa: E402
import decision_replay as D  # noqa: E402
import ds_model as DS  # noqa: E402
import hybrid as HY  # noqa: E402
import journal as J  # noqa: E402
import lineup as L  # noqa: E402
import planner as PL  # noqa: E402
import projection as P  # noqa: E402
import refresh_state as RS  # noqa: E402
import transfers as T  # noqa: E402
import week as W  # noqa: E402
import wildcard as WC  # noqa: E402
from ui import jobs  # noqa: E402

FPL_DB = os.path.join(ROOT, "fpl.db")
JOURNAL_DB = os.path.join(ROOT, "journal.db")
API_TTL = 300                   # seconds


class Unavailable(Exception):
    """Data a page needs is missing. The message says how to get it."""


@contextmanager
def connect(path=None):
    """A read-only connection. Missing or half-built tables raise `Unavailable`."""
    path = path or FPL_DB
    name = os.path.basename(path)
    if path == FPL_DB and jobs.rebuilding():
        raise Unavailable(f"{name} is being rebuilt. It will be back in a few seconds.")
    if not os.path.exists(path):
        raise Unavailable(f"{name} does not exist yet. Run ./weekly data to build it.")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        yield con
    except (pd.errors.DatabaseError, sqlite3.Error) as e:
        if any(s in str(e) for s in ("no such table", "no such column", "locked")):
            raise Unavailable(f"{name} is incomplete or being rebuilt ({e}). "
                              "Wait a few seconds, or run ./weekly data.") from e
        raise
    finally:
        con.close()


def query(sql, params=(), path=None):
    """Run a read-only query and return a DataFrame, or raise `Unavailable`."""
    with connect(path) as con:
        return pd.read_sql_query(sql, con, params=params)


@st.cache_data(ttl=API_TTL, show_spinner="Reading the FPL API…")
def api(path):
    """One FPL API payload, kept for five minutes."""
    try:
        return P.get(path)
    except (OSError, ValueError) as e:
        raise Unavailable(f"The FPL API did not answer ({e}). "
                          "Check your connection and reload.") from e


def bootstrap():
    return api("/bootstrap-static/")


def fixtures():
    return api("/fixtures/")


def refresh():
    """Forget cached reads. Call after a data job, or from a Reload button."""
    st.cache_data.clear()


_rebuild = None                 # the last rebuild whose results the cache may hold


def forget_old_reads():
    """Clear the cache once after each rebuild job, whichever page or tab ran it."""
    global _rebuild
    last = jobs.last_rebuild()
    if last != _rebuild:
        _rebuild = last
        refresh()


def half_built():
    """True when fpl.db exists but a rebuild stopped before filling it.

    The rebuild commits its rows together at the end, so one table is enough."""
    if not os.path.exists(FPL_DB):
        return False
    try:
        return query("SELECT COUNT(*) AS n FROM teams")["n"][0] == 0
    except Unavailable:
        return True


def snapshot():
    """`refresh_state.load_status()`, or raise `Unavailable`."""
    got = RS.load_status()
    if got is None:
        raise Unavailable("There is no snapshot of your team yet. Visit the FPL site with "
                          "the Chrome extension on, or run ./weekly refresh, then "
                          "./weekly install.")
    return got


def team_version():
    """When the snapshot was last checked, and the rebuilds since. It changes when
    a page should be drawn again."""
    try:
        checked = os.path.getmtime(RS.SNAPSHOT)
    except FileNotFoundError:
        checked = None
    now = jobs.rebuilding()
    return checked, now["id"] if now else None, jobs.last_rebuild()


def age(seconds):
    return "just now" if seconds < 60 else f"{W.fmt_delta(seconds)} ago"


def next_gameweek():
    """The next gameweek's bootstrap entry, or raise `Unavailable`."""
    nxt = next((e for e in bootstrap()["events"] if e["is_next"]), None)
    if nxt is None:
        raise Unavailable("The season is over, so there is no gameweek to plan for.")
    return nxt


def lineup(gw=None):
    """`lineup.advise()` for your snapshot, as `./weekly lineup` runs it. ``gw``
    defaults to the next gameweek; a later one assumes you make no transfers."""
    picks = sorted(snapshot()["snapshot"]["picks"], key=lambda p: p["position"])
    got = L.advise(picks, bootstrap(), fixtures(), gw=gw or next_gameweek()["id"])
    if got is None:
        raise Unavailable("Your squad cannot field a legal XI, so there is no advice.")
    return got


def explain(gw):
    """(projections, traces) for one gameweek: `projection.project` with its steps."""
    trace = {}
    return P.project(bootstrap(), fixtures(), gw, trace=trace)[0], trace


def forecast(gws):
    """{gameweek: {team id: its forecast}} from the model's team ratings.

    A forecast has the ``goals``, ``against`` and ``cs`` (clean-sheet chance)
    that `team_fixture_proj` stores, and ``games``, one entry per match. A team
    with no game that week is not in it."""
    rat, short = P.build_ratings(bootstrap(), fixtures())
    out = {}
    for gw in gws:
        rows = P.fixture_forecast(rat, short, fixtures(), gw)
        out[gw] = {t: {"goals": f, "against": a, "cs": cs, "games": []}
                   for t, (f, a, cs) in P.team_totals(rows).items()}
        fdr = {}
        for f in fixtures():
            if f["event"] == gw:
                fdr.setdefault((f["team_h"], f["team_a"], True), []).append(
                    f["team_h_difficulty"])
                fdr.setdefault((f["team_a"], f["team_h"], False), []).append(
                    f["team_a_difficulty"])
        for team, opp, home, goals, against, cs in rows:
            out[gw][team]["games"].append({
                "opponent": opp, "home": home, "goals": goals, "against": against,
                "cs": cs, "fdr": fdr[team, opp, home].pop(0)})
    return out


def stored_forecast(gw):
    """`team_fixture_proj` for one gameweek, from the last rebuild."""
    return query("SELECT team_id, lambda_for, lambda_against, p_clean_sheet "
                 "FROM team_fixture_proj WHERE event = ?", (gw,))


def team_strengths():
    """{team id: (attack, defence)}, where 1 is the league average."""
    rat, short = P.build_ratings(bootstrap(), fixtures())
    return {t: rat.strengths(name) for t, name in short.items()}


def results(team):
    """A team's finished matches in order, with the xG its ratings are fitted on.

    FPL adds a double gameweek's two matches together, so those have no xG."""
    query("SELECT 1 FROM player_gw LIMIT 1")      # says so if there is no xG to read
    with connect() as con:
        xg = P.team_xg_by_fixture(con)
    out = []
    for f in sorted(fixtures(), key=lambda f: f["kickoff_time"] or ""):
        if not f["finished"] or team not in (f["team_h"], f["team_a"]):
            continue
        home = f["team_h"] == team
        turn = 1 if home else -1                  # home side first, or this team first
        scored, conceded = (f["team_h_score"], f["team_a_score"])[::turn]
        xg_for, xg_against = xg.get(f["id"], (None, None))[::turn]
        out.append({"gw": f["event"], "opponent": f["team_a"] if home else f["team_h"],
                    "home": home, "scored": scored, "conceded": conceded,
                    "xg": xg_for, "xg_against": xg_against})
    return out


def my_ids():
    """Your fifteen, or an empty set when there is no snapshot."""
    try:
        return {p["element"] for p in snapshot()["snapshot"]["picks"]}
    except Unavailable:
        return set()


def played(element):
    """One row per gameweek so far this season. FPL adds a double gameweek's
    two games into one row."""
    return query("SELECT gw, team_id, minutes, total_points, goals_scored, assists, "
                 "expected_goals, expected_assists, bonus, clean_sheets "
                 "FROM player_gw WHERE element_id = ? ORDER BY gw", (element,))


def past_seasons(element):
    """Totals per finished season, matched on `elements.code`: FPL gives players
    new ids every year. xG and starts are null for seasons that lack them."""
    year = int(min(e["deadline_time"] for e in bootstrap()["events"])[:4])
    return query(
        "SELECT h.season, GROUP_CONCAT(DISTINCT h.team) AS clubs, "
        "SUM(h.minutes > 0) AS games, SUM(h.starts) AS starts, "
        "SUM(h.minutes) AS minutes, SUM(h.total_points) AS points, "
        "SUM(h.total_points) * 90.0 / NULLIF(SUM(h.minutes), 0) AS per_90, "
        "SUM(h.goals_scored) AS goals, SUM(h.expected_goals) AS xg, "
        "SUM(h.assists) AS assists, SUM(h.expected_assists) AS xa "
        "FROM player_gw_hist h JOIN elements e ON e.code = h.element_code "
        "WHERE e.id = ? AND h.season < ? GROUP BY h.season ORDER BY h.season",
        (element, f"{year}-{(year + 1) % 100:02d}"))


def stored_projection(element, gw):
    """The projection in fpl.db from its last rebuild, or None if it has none."""
    got = query("SELECT p.proj FROM (SELECT DISTINCT event FROM player_proj) g "
                "LEFT JOIN player_proj p ON p.event = g.event AND p.element_id = ? "
                "WHERE g.event = ?", (element, gw))["proj"]
    # the table leaves out projections of zero
    return None if got.empty else float(got.fillna(0.0)[0])


def recorded(element, gw):
    """Price, and the projection for ``gw``, each time `journal.db` recorded them.

    The journal leaves out projections of zero, so a gap in a record that did
    cover ``gw`` is a zero. ``proj`` is null where a record did not cover it."""
    got = query(
        "SELECT p.ts, p.price / 10.0 AS price, "
        "CASE WHEN g.ts IS NULL THEN NULL ELSE COALESCE(j.proj, 0.0) END AS proj "
        "FROM players p "
        "LEFT JOIN (SELECT DISTINCT ts FROM projections WHERE event = ?) g ON g.ts = p.ts "
        "LEFT JOIN projections j ON j.ts = p.ts AND j.element = p.element AND j.event = ? "
        "WHERE p.element = ? ORDER BY p.ts", (gw, gw, element), path=JOURNAL_DB)
    got["ts"] = pd.to_datetime(got["ts"], utc=True)
    return got


def squad_state():
    """`projection.load_squad()` for your snapshot, or raise `Unavailable`."""
    snapshot()                  # without one, load_squad reads the public picks
    return P.load_squad(None)


def plan_case(horizon=5):
    """What the planner solves, with each player's projection by gameweek. Fast."""
    snapshot()                  # without one, the planner reads the public picks
    return PL.prepare(bootstrap(), fixtures(), gw=next_gameweek()["id"], horizon=horizon)


@st.cache_data(show_spinner=False, max_entries=8)
def _solve(case, max_hits):
    return PL.solve(case, max_hits=max_hits)


def plan(case, max_hits=0):
    """`planner.solve()`, as `./weekly plan` runs it. Slow the first time.

    Cached on everything the solver is given, so a new snapshot, price or
    projection is solved again and anything else is not."""
    got = _solve(case, max_hits)
    if got is None:
        raise Unavailable("The planner found no feasible plan for your squad.")
    return got


# Each search below works like the plan: a fast function gathers a case, and the
# slow one is cached on everything in it.
def move_case(horizon=4):
    return T.prepare(bootstrap(), fixtures(), squad_state(), next_gameweek()["id"], horizon)


@st.cache_data(show_spinner=False, max_entries=8)
def moves(case):
    """`transfers.search()`, as `./weekly moves` runs it."""
    return T.search(case)


def chip_sets():
    """[(first, last)]: the gameweeks left in each chip set, the current one first."""
    boot, gw = bootstrap(), next_gameweek()["id"]
    last, out = max(e["id"] for e in boot["events"]), []
    while gw <= last:
        end = min(C.window_end(boot["chips"], gw), last)
        out.append((gw, end))
        gw = end + 1
    return out


def chip_case(start, end):
    return CC.prepare(bootstrap(), fixtures(), squad_state(), start, end)


@st.cache_data(show_spinner=False, max_entries=8)
def chip_calendar(case):
    """`chip_calendar.calendar()`, as `./weekly chips` runs it."""
    return CC.calendar(case)


def wildcard_case(horizon=4):
    return WC.prepare(bootstrap(), fixtures(), squad_state(), next_gameweek()["id"],
                      horizon)


@st.cache_data(show_spinner=False, max_entries=8)
def _wildcard(case):
    return WC.search(case)


def wildcard(case):
    """`wildcard.search()`, as `./weekly wildcard` runs it."""
    got = _wildcard(case)
    if got is None:
        raise Unavailable("No legal squad fits your budget.")
    return got


def upgrades(target=None, horizon=8):
    """`barry_upgrade.scan()`, as `./weekly bench` runs it. Fast."""
    next_gameweek()
    return B.scan(bootstrap(), fixtures(), squad_state(), target, horizon)


def _built():
    """Changes whenever fpl.db is rewritten, by a job or from the terminal."""
    try:
        return os.stat(FPL_DB).st_mtime_ns
    except FileNotFoundError:
        return None


def _finished(got):
    if not got["rows"]:
        raise Unavailable("There are not enough finished gameweeks to test a model on yet. "
                          "It needs three before the first one it predicts.")
    return got["rows"]


@st.cache_data(show_spinner=False, max_entries=2)
def _backtest(built):
    with connect() as con:
        return BT.metrics(_finished(BT.walk_forward(con)))


def backtest():
    """`backtest.metrics()` for this season, as `./weekly backtest` runs it."""
    return _backtest(_built())


@st.cache_data(show_spinner=False, max_entries=2)
def _second_model(built):
    with connect() as con:
        shipped = _finished(BT.walk_forward(con))
        try:
            other = _finished(DS.walk_forward(con))
        except RuntimeError as e:
            raise Unavailable(f"The second model could not be tested: {e}") from e
    return BT.metrics(other), BT.compare(other, shipped)


def second_model():
    """The `ds` model's metrics, as `./weekly ds --backtest` prints them, and its
    paired error against the shipped model. Slow the first time."""
    return _second_model(_built())


@st.cache_data(show_spinner=False, max_entries=2)
def _hybrid(built):
    with connect() as con:
        shipped = _finished(BT.walk_forward(con))
        other = _finished(HY.walk_forward(con))
    return BT.metrics(other), BT.compare(other, shipped)


def hybrid():
    """The hybrid's metrics this season, as `research/hybrid.py --backtest` prints
    them, and its paired error against the shipped model. Slow the first time."""
    return _hybrid(_built())


def trial_record(model):
    """`journal.trial_scores()`: a model on trial and the shipped one, on what both
    forecast before each deadline."""
    if not os.path.exists(JOURNAL_DB):
        return []
    with connect() as db, connect(JOURNAL_DB) as con:
        return J.trial_scores(con, db, model)


def player_names():
    return dict(query("SELECT id, web_name FROM elements").itertuples(index=False))


def replays():
    """{file name: saved result} of `./weekly replay --json`, newest first."""
    out = {}
    try:
        names = sorted((n for n in os.listdir(D.SAVED) if n.endswith(".json")),
                       reverse=True)
    except FileNotFoundError:
        return out
    for name in names:
        try:
            with open(os.path.join(D.SAVED, name)) as fh:
                got = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(got, dict) and got.get("kind") in ("model", "policies"):
            out[name] = got
    return out


def review():
    """The advice against you, as `./weekly review --all` works it out, but from
    the picks that command has already saved: this fetches and writes none.

    ``rows`` are the reviewed gameweeks and ``unsaved`` the finished ones whose
    picks are not saved yet. ``waiting`` lists the others: {gw, lineup, moves}."""
    with connect() as db, connect(JOURNAL_DB) as con:
        finished, every = J.deadlines(db), J.deadlines(db, finished=False)
        gws = J.advised(con)
        saved = {g: json.loads(b) for g, b in con.execute("SELECT gw, body FROM entry_picks")}
        ready = [g for g in gws if g in finished and g in saved]
        moves = api(f"/entry/{RS.ENTRY}/transfers/") if ready else []
        return {
            "rows": J.reviews(con, db, ready, saved.get, moves),
            "unsaved": [g for g in gws if g in finished and g not in saved],
            "waiting": [{"gw": g, "lineup": J.advice_before(con, "lineup", g, every[g]),
                         "moves": J.advice_before(con, "transfers", g, every[g])}
                        for g in gws if g in every and g not in finished]}


def coverage(path=None):
    """Rows per table, for one database."""
    names = query("SELECT name FROM sqlite_master WHERE type = 'table' "
                  "AND name NOT LIKE 'sqlite_%' ORDER BY name", path=path)["name"]
    return pd.DataFrame([{"table": n, "rows": int(query(
        f'SELECT COUNT(*) AS n FROM "{n}"', path=path)["n"][0])} for n in names],
        columns=["table", "rows"])
