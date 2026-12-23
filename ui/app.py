"""The dashboard's entry point: navigation only. Start it with `./weekly ui`.

Add a page by writing `ui/views/<name>.py` and listing it here.
The folder must not be called `pages`: Streamlit would then open those files
directly, without this one, when one is the first address visited after a start.
"""
from __future__ import annotations

import os
import sys
import time

import streamlit as st

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [p for p in (os.path.dirname(HERE),) if p not in sys.path]

from ui import data, jobs  # noqa: E402

st.set_page_config(page_title="FPL workspace", page_icon="⚽", layout="wide")

TASKS = st.Page(os.path.join(HERE, "views", "tasks.py"), title="Tasks",
                icon=":material/play_circle:")
page = st.navigation([
    st.Page(os.path.join(HERE, "views", "overview.py"), title="Overview",
            icon=":material/dashboard:", default=True),
    st.Page(os.path.join(HERE, "views", "team.py"), title="My team",
            icon=":material/groups:"),
    st.Page(os.path.join(HERE, "views", "players.py"), title="Players",
            icon=":material/person_search:"),
    st.Page(os.path.join(HERE, "views", "fixtures.py"), title="Fixtures",
            icon=":material/calendar_month:"),
    st.Page(os.path.join(HERE, "views", "transfers.py"), title="Transfers and chips",
            icon=":material/swap_horiz:"),
    st.Page(os.path.join(HERE, "views", "lab.py"), title="Model lab",
            icon=":material/science:"),
    st.Page(os.path.join(HERE, "views", "review.py"), title="Review",
            icon=":material/fact_check:"),
    TASKS,
    st.Page(os.path.join(HERE, "views", "status.py"), title="Status",
            icon=":material/monitor_heart:"),
])


@st.fragment(run_every=2)
def wait_for_rebuild():
    """Stands in for a page while its tables are dropped, then brings it back.

    A page read now would not only fail: with no xG in fpl.db, projections
    quietly fall back to goals and show different numbers."""
    job = jobs.rebuilding()
    if job is None:
        st.rerun()
    st.info(f"Rebuilding: {job['label']} is replacing the tables in fpl.db. "
            "This page returns when it finishes.", icon=":material/database:")
    st.page_link(TASKS, label="Watch it on the Tasks page")


@st.fragment(run_every=5)
def watch_team(seen):
    """Redraw the page when the Chrome extension, or a job, changes the team."""
    if data.team_version() != seen:
        st.rerun()
    if seen[0]:
        st.caption(f"Team last checked {data.age(time.time() - seen[0])}")


data.forget_old_reads()

with st.sidebar:
    watch_team(data.team_version())
    if st.button("Reload data", icon=":material/refresh:", width="stretch",
                 help="Read the databases and the FPL API again. This does not "
                      "rebuild anything."):
        data.refresh()

if page is not TASKS and jobs.rebuilding():
    wait_for_rebuild()
else:
    if page is not TASKS and not os.path.exists(data.FPL_DB):
        st.warning("fpl.db does not exist yet, so projections here use goals instead of "
                   "xG. Run Rebuild data on the Tasks page, or ./weekly data.",
                   icon=":material/database_off:")
    elif page is not TASKS and data.half_built():
        st.warning("fpl.db is empty, so its last rebuild did not finish and projections "
                   "here may be wrong. Run Rebuild data on the Tasks page, or "
                   "./weekly data.", icon=":material/database_off:")
    try:
        page.run()
    except data.Unavailable as e:
        st.warning(str(e), icon=":material/database_off:")
