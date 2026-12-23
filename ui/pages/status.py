"""Is everything here, and how fresh is it?"""
from __future__ import annotations

import streamlit as st

import week as W
from ui import charts, data

CHIPS = {"wildcard": "Wildcard", "freehit": "Free Hit",
         "bboost": "Bench Boost", "3xc": "Triple Captain"}


def section(render):
    """Draw one part of the page. Missing data stops that part, not the page."""
    try:
        render()
    except data.Unavailable as e:
        st.warning(str(e), icon=":material/database_off:")


def season():
    gws = W.gameweek_status(data.bootstrap())
    cur, nxt = gws["current"], gws["next"]
    a, b, c = st.columns(3)
    a.metric("Current gameweek", f"GW{cur['id']}" if cur else "None",
             help="From the FPL API")
    if cur:
        a.caption("Final" if cur["finished"] else "In progress")
    if nxt:
        b.metric("Next deadline", f"GW{nxt['id']}")
        b.caption(f"{gws['deadline']:%a %d %b, %H:%M} UTC")
        c.metric("Time left", W.fmt_delta(gws["seconds_left"]))
    else:
        b.metric("Next deadline", "Season over")


def account():
    s = data.snapshot()
    st.subheader("Your team")
    a, b, c, d = st.columns(4)
    a.metric("Bank", f"£{s['bank'] / 10:.1f}m")
    b.metric("Squad value", f"£{s['value'] / 10:.1f}m")
    c.metric("Free transfers", s["free_transfers"])
    d.metric("Snapshot age", W.fmt_delta(s["age"]))
    if s["stale"]:
        st.warning("This snapshot is over a day old. Run ./weekly refresh, then "
                   "./weekly install, before acting on it.", icon=":material/schedule:")

    boot = data.bootstrap()
    nxt = W.gameweek_status(boot)["next"]
    held = W.held_chips(s["snapshot"], boot, nxt["id"] if nxt else 38)
    st.markdown("**Chips left:** " + (", ".join(
        CHIPS.get(k, k) + ("" if v == "available" else " (blocked this gameweek)")
        for k, v in held.items()) or "none"))
    if nxt:
        squad(s["snapshot"], boot, nxt["id"])


def squad(snap, boot, gw):
    rows = W.squad_rows(snap, boot, data.fixtures())
    st.markdown(f"**Projected points per gameweek, GW{gw} to GW{gw + 3}**")
    chart, table = st.tabs(["Chart", "Table"])
    with chart:
        charts.show(charts.ranked_bars(
            [f"{r['player']} ({r['team']})" for r in rows], [r["proj"] for r in rows],
            "projected points per gameweek",
            hover=[f"<br>{r['pos']}, £{r['price']:.1f}m, {r['points']} points so far"
                   for r in rows]))
    with table:
        st.dataframe(rows, hide_index=True, column_order=(
            "position", "player", "team", "pos", "price", "points", "proj"),
            column_config={
                "position": "Slot", "player": "Player", "team": "Team", "pos": "Position",
                "price": st.column_config.NumberColumn("Price", format="£%.1fm"),
                "points": "Points so far",
                "proj": st.column_config.NumberColumn("Projected", format="%.2f")})


def databases():
    st.subheader("Databases")
    left, right = st.columns(2)
    for col, name, path, note in (
            (left, "fpl.db", data.FPL_DB, "Rebuilt by ./weekly data"),
            (right, "journal.db", data.JOURNAL_DB, "The permanent record. Never rebuilt")):
        with col:
            st.markdown(f"**{name}**")
            st.caption(note)
            section(lambda path=path: st.dataframe(
                data.coverage(path), hide_index=True, column_config={
                    "table": "Table",
                    "rows": st.column_config.NumberColumn("Rows", format="localized")}))


st.title("Status")
section(season)
section(account)
section(databases)
