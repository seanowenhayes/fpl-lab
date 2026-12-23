"""Looking back: what the advice scored, against what you did."""
from __future__ import annotations

import streamlit as st

import journal as J
from ui import charts, data, jobs, parts

NAMES = {"xi": "Starting XI", "captain": "Captain", "moves": "Transfers"}
UNITS = {"xi": "Points without the armband", "captain": "Extra points from the armband",
         "moves": "Points in, minus out, minus hits"}
SLOTS = (2, 3, 6)               # blue and orange mean advice and you on this page
ENOUGH = 10                     # gameweeks before the total says much


def gameweeks(gws):
    return ", ".join(f"GW{g}" for g in gws)


def begin():
    """Button callback, so the page below already sees the new job."""
    try:
        st.session_state["review-job"] = jobs.start("review", {"all": True})["id"]
    except (jobs.Busy, ValueError, OSError) as e:
        st.session_state["review-refused"] = str(e)


def fetch(unsaved):
    if unsaved:
        st.warning(f"The results of {gameweeks(unsaved)} have not been fetched yet, so they "
                   "are not in the figures here.", icon=":material/download:")
    st.button("Fetch results", icon=":material/download:", key="fetch", on_click=begin,
              type="primary" if unsaved else "secondary",
              disabled=not unsaved or jobs.current() is not None,
              help="Runs ./weekly review --all, which saves your public picks to journal.db."
              if unsaved else "Every finished gameweek with advice is already here.")
    refused = st.session_state.pop("review-refused", None)
    if refused:
        st.error(f"Not started. {refused}", icon=":material/block:")
    job = jobs.get(st.session_state.get("review-job") or "")
    if job and job["state"] not in ("running", "done"):
        st.error(f"The last fetch did not finish ({job['state']}). Its output is on the "
                 "Tasks page.", icon=":material/error:")
        st.page_link("views/tasks.py", label="See the error")


def waiting(weeks, names):
    """Advice for gameweeks that fpl.db does not count as finished."""
    if not weeks:
        return
    st.subheader("Waiting for results")
    called = lambda ids: ", ".join(names.get(i, str(i)) for i in ids)        # noqa: E731
    for w in weeks:
        said = []
        if w["lineup"]:
            said.append(f"captain {called([w['lineup']['captain']])}")
        if w["moves"]:
            m = w["moves"]
            said.append(f"sell {called(m['out'])} and buy {called(m['in'])}" if m["in"]
                        else "make no transfer")
        st.markdown(f"**GW{w['gw']}:** " + (", ".join(said) or
                                           "nothing recorded before the deadline"))
    st.caption("The last advice recorded before each deadline is the one reviewed.")
    try:
        over = {e["id"] for e in data.bootstrap()["events"] if e["finished"]}
    except data.Unavailable:
        return
    late = [w["gw"] for w in weeks if w["gw"] in over]
    if late:
        st.info(f"{gameweeks(late)} has ended, but fpl.db was built before that. Run "
                "Rebuild data on the Tasks page first.", icon=":material/database:")
        st.page_link("views/tasks.py", label="Go to Tasks")


def tiles(rows):
    total, row = J.totals(rows), st.container(horizontal=True)
    for k, label in NAMES.items():
        with row.container(border=True, width=260):
            if k not in total:
                st.metric(label, "None")
                st.caption("No gameweek has both sides to compare")
                continue
            a, b, n = total[k]
            st.metric(label, f"{a - b:+d}", help="Advice minus you, in points scored. "
                                                 "Above zero, the advice did better.")
            st.caption(f"Advice {a}, you {b}, over {n} gameweek{'s' if n != 1 else ''}")


def running(rows):
    st.subheader("Running total")
    so_far = [J.totals(rows[:n + 1]) for n in range(len(rows))]
    charts.show(charts.lines(
        [f"GW{r['gw']}" for r in rows],
        {label: [t[k][0] - t[k][1] if k in t else None for t in so_far]
         for k, label in NAMES.items()},
        "Gameweek", "Advice minus you (points)", slots=SLOTS, form="+d"), key="running")
    st.caption("Above zero, following the advice would have scored more. The three are not "
               "added up, because a transfer you made also changes your XI."
               + ("" if len(rows) >= ENOUGH else
                  f" With fewer than {ENOUGH} gameweeks, this is mostly luck."))


def by_decision(rows):
    st.subheader("Points scored each gameweek")
    for col, (k, label) in zip(st.columns(3, gap="large"), NAMES.items()):
        with col:
            st.markdown(f"**{label}**")
            charts.show(charts.paired(
                [str(r["gw"]) for r in rows],          # short, so labels stay level
                {"Advice": [r.get(k) for r in rows],
                 "You": [r.get(f"your_{k}") for r in rows]},
                "Gameweek", UNITS[k]), key=f"by-{k}")
    st.caption("Lineup advice is for the squad you held when it was given, before any "
               "transfer. Your side includes the chips you played. A Wildcard or Free Hit "
               "is not graded as transfers.")


def table(rows, names):
    st.dataframe([{
        "GW": r["gw"],
        **{f"{label}, {who}": r.get(pre + k) for k, label in NAMES.items()
           for who, pre in (("advice", ""), ("you", "your_"))},
        "Advised captain": names.get(r["captain_id"], str(r["captain_id"]))
        if "captain_id" in r else "None recorded",
        "Chip": parts.CHIPS.get(r["chip"], r["chip"]) or ""} for r in rows], hide_index=True)


def body():
    got, names = data.review(), data.player_names()
    rows = got["rows"]
    fetch(got["unsaved"])
    if rows:
        tiles(rows)
        running(rows)
        by_decision(rows)
        table(rows, names)
    elif not got["unsaved"]:
        st.info("No finished gameweek has recorded advice yet. " + (
            f"{gameweeks(w['gw'] for w in got['waiting'])} will appear here once played."
            if got["waiting"] else
            "Run Full analysis on the Tasks page before a deadline to record some."),
            icon=":material/hourglass_empty:")
    waiting(got["waiting"], names)


st.title("Review")
st.caption("The advice recorded before each deadline against what you did, both scored in "
           "the points the players really got.")
parts.watch_job("review", "Fetching results", "A fetch")
parts.section(body)
