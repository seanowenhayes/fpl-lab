"""The week at a glance: what to do before the deadline."""
from __future__ import annotations

import streamlit as st

import planner as PL
import week as W
from ui import charts, data, parts

TEAM, TASKS, STATUS = "views/team.py", "views/tasks.py", "views/status.py"
TRANSFERS = "views/transfers.py"


def link(page, label):
    st.page_link(page, label=label, icon=":material/arrow_forward:")


@st.fragment(run_every=30)
def countdown():
    """Redraws itself, so the time left stays right on an open page."""
    def draw():
        nxt = data.next_gameweek()
        gws = W.gameweek_status(data.bootstrap())
        st.metric(f"GW{nxt['id']} deadline", W.fmt_delta(gws["seconds_left"]))
        st.caption(f"{gws['deadline']:%a %d %b, %H:%M} UTC")
    parts.section(draw)


def account(tiles):
    s = data.snapshot()
    with tiles[1]:
        st.metric("Free transfers", s["free_transfers"])
        st.caption("Another costs 4 points" if not s["free_transfers"] else "Ready to use")
        link(TRANSFERS, "Transfers")
    with tiles[2]:
        st.metric("Bank", f"£{s['bank'] / 10:.1f}m")
        st.caption(f"Squad value £{s['value'] / 10:.1f}m")
        link(STATUS, "Account")
    with tiles[4]:
        st.metric("Snapshot age", W.fmt_delta(s["age"]))
        st.caption("Over a day old" if s["stale"] else "Fresh enough to act on")
        link(TASKS, "Refresh")
    with tiles[3]:
        gw = W.gameweek_status(data.bootstrap())["next"]
        left = parts.chips_left(s["snapshot"], data.bootstrap(), gw["id"] if gw else 38)
        st.metric("Chips left", len(left))
        st.caption(", ".join(left) or "None in this half of the season")
        link(TRANSFERS, "Chips")


def captain(advice, el):
    best, yours = advice["best"], advice["your_captain"]
    with st.container(border=True):
        st.metric("Captain", el[best.captain["id"]]["web_name"])
        vice = f" Vice: {el[best.vice['id']]['web_name']}." if best.vice else ""
        st.caption(f"{best.captain['proj']:.2f} projected points.{vice}")
        if yours == best.captain["id"]:
            st.markdown(":material/check_circle: You already have this captain.")
        else:
            now = el[yours]["web_name"] if yours else "no captain"
            st.markdown(f":material/swap_horiz: You have {now}. Change it in the FPL app.")
        link(TEAM, "Compare with your picks")


def lineup(advice, boot, fixtures):
    best = advice["best"]
    st.subheader(f"Best XI for GW{advice['gw']}")
    gap, n = best.score - advice["your_score"], len(advice["swaps_in"])
    st.caption("Picked by the model from your fifteen. The numbers are projected "
               f"points. It scores {best.score:.2f}, {gap:+.2f} against your picks"
               + (f", with {n} swap{'s' if n != 1 else ''}." if n else "."))
    draw = lambda ps: parts.pitch_players(                        # noqa: E731
        [p["id"] for p in ps], advice, boot, fixtures, best.captain["id"],
        best.vice["id"] if best.vice else None,
        advice["swaps_in"] + advice["swaps_out"])
    charts.show(charts.pitch(draw(best.xi), draw(best.bench), "Swap with your bench"),
                key="best-xi")
    link(TEAM, "See the swaps and bench order")


@st.fragment(parallel=True)
def transfers():
    """The solve takes seconds, so it runs beside the page and fills in when done."""
    def draw():
        st.markdown("**Transfer verdict**")
        case, boot = data.plan_case(), data.bootstrap()
        with st.spinner("Solving the transfer plan…"):
            plan = data.plan(case)
        el = {e["id"]: e for e in boot["elements"]}
        text = PL.verdict(plan["weeks"][0], case["ft"], 0, PL.namer(boot), el)
        st.markdown(f"#### {text[0].upper()}{text[1:]}")
        gain = plan["points"] - plan["hold_points"]
        st.caption(f"The plan for GW{case['gws'][0]} to GW{case['gws'][-1]} projects "
                   f"{plan['points']:.1f} points, {gain:+.1f} against making no transfers. "
                   "Only this week's move is advice. The rest is planned again next week.")
        link(TRANSFERS, "See the plan and alternatives")
    with st.container(border=True):
        parts.section(draw)


def advice_row():
    advice, boot, fixtures = data.lineup(), data.bootstrap(), data.fixtures()
    with left:
        lineup(advice, boot, fixtures)
    with right:
        captain(advice, {e["id"]: e for e in boot["elements"]})


st.title("Overview")
row = st.container(horizontal=True)          # wraps when the window is narrow
tiles = [row.container(border=True, width=180, height="stretch") for _ in range(5)]
with tiles[0]:
    countdown()
    link(STATUS, "Season")
parts.section(lambda: account(tiles))
left, right = st.columns([3, 2], gap="large")
with right:
    transfers()
parts.section(advice_row)
