"""Everything a page reads: the two databases, the snapshot and the FPL API.

Read-only by construction. Both databases open with ``mode=ro``, so a page
cannot write to `journal.db`, which cannot be regenerated. `journal.connect()`
and `journal.entry_picks()` can write, so pages must not call them.
"""
from __future__ import annotations

import os
import sqlite3
import sys

import pandas as pd
import streamlit as st

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESEARCH = os.path.join(ROOT, "research")
if RESEARCH not in sys.path:
    sys.path.insert(0, RESEARCH)

import lineup as L  # noqa: E402
import planner as PL  # noqa: E402
import projection as P  # noqa: E402
import refresh_state as RS  # noqa: E402
import week as W  # noqa: E402
from ui import jobs  # noqa: E402

FPL_DB = os.path.join(ROOT, "fpl.db")
JOURNAL_DB = os.path.join(ROOT, "journal.db")
API_TTL = 300                   # seconds


class Unavailable(Exception):
    """Data a page needs is missing. The message says how to get it."""


def query(sql, params=(), path=None):
    """Run a read-only query and return a DataFrame, or raise `Unavailable`."""
    path = path or FPL_DB
    name = os.path.basename(path)
    if path == FPL_DB and jobs.rebuilding():
        raise Unavailable(f"{name} is being rebuilt. It will be back in a few seconds.")
    if not os.path.exists(path):
        raise Unavailable(f"{name} does not exist yet. Run ./weekly data to build it.")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        return pd.read_sql_query(sql, con, params=params)
    except (pd.errors.DatabaseError, sqlite3.Error) as e:
        if any(s in str(e) for s in ("no such table", "no such column", "locked")):
            raise Unavailable(f"{name} is incomplete or being rebuilt ({e}). "
                              "Wait a few seconds, or run ./weekly data.") from e
        raise
    finally:
        con.close()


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


def lineup():
    """`lineup.advise()` for your snapshot, as `./weekly lineup` runs it."""
    picks = sorted(snapshot()["snapshot"]["picks"], key=lambda p: p["position"])
    got = L.advise(picks, bootstrap(), fixtures(), gw=next_gameweek()["id"])
    if got is None:
        raise Unavailable("Your squad cannot field a legal XI, so there is no advice.")
    return got


def plan_case():
    """What the planner solves, with each player's projection by gameweek. Fast."""
    snapshot()                  # without one, the planner reads the public picks
    return PL.prepare(bootstrap(), fixtures(), gw=next_gameweek()["id"])


@st.cache_data(show_spinner=False, max_entries=8)
def _solve(case):
    return PL.solve(case)


def plan(case):
    """`planner.solve()`, as `./weekly plan` runs it. Slow the first time.

    Cached on everything the solver is given, so a new snapshot, price or
    projection is solved again and anything else is not."""
    got = _solve(case)
    if got is None:
        raise Unavailable("The planner found no feasible plan for your squad.")
    return got


def coverage(path=None):
    """Rows per table, for one database."""
    names = query("SELECT name FROM sqlite_master WHERE type = 'table' "
                  "AND name NOT LIKE 'sqlite_%' ORDER BY name", path=path)["name"]
    return pd.DataFrame([{"table": n, "rows": int(query(
        f'SELECT COUNT(*) AS n FROM "{n}"', path=path)["n"][0])} for n in names],
        columns=["table", "rows"])
