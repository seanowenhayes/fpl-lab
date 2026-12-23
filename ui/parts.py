"""Pieces that more than one page draws. No model logic: that stays in research/."""
from __future__ import annotations

import streamlit as st

import lineup as L
import projection as P
import week as W
from ui import data

CHIPS = {"wildcard": "Wildcard", "freehit": "Free Hit",
         "bboost": "Bench Boost", "3xc": "Triple Captain"}


def section(render):
    """Draw one part of the page. Missing data stops that part, not the page."""
    try:
        render()
    except data.Unavailable as e:
        st.warning(str(e), icon=":material/database_off:")


def stale_warning(status):
    if status["stale"]:
        st.warning("This snapshot is over a day old. Before acting on it, visit the FPL "
                   "site with the Chrome extension on, or run ./weekly refresh, then "
                   "./weekly install.", icon=":material/schedule:")


def chips_left(snap, boot, gw):
    """Names of the unplayed chips, saying which are blocked this gameweek."""
    return [CHIPS.get(k, k) + ("" if v == "available" else " (blocked this gameweek)")
            for k, v in W.held_chips(snap, boot, gw).items()]


def opponents(boot, fixtures, gw):
    """{team id: "NEW (H), ARS (A)"}. A team with no game is not in it."""
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    return {team: ", ".join(f"{short[o]} ({'H' if home else 'A'})" for o, home in games)
            for team, games in P.gw_fixtures(fixtures, gw).items()}


def pitch_players(ids, advice, boot, fixtures, captain, vice, changed):
    """The dicts `charts.pitch` draws, for these players in this order."""
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    games = opponents(boot, fixtures, advice["gw"])
    out = []
    for i in ids:
        e, value = el[i], advice["proj"].get(i, 0.0)
        badge, role = {captain: (" (C)", ", captain"),
                       vice: (" (V)", ", vice-captain")}.get(i, ("", ""))
        game, flag = games.get(e["team"], "no game"), L.flag_of(e, value)
        out.append({
            "id": i, "pos": e["element_type"], "label": e["web_name"] + badge,
            "under": game, "value": value, "changed": i in changed,
            "hover": f"<b>{e['web_name']}</b> ({short[e['team']]}){role}<br>"
                     f"{value:.2f} projected points<br>GW{advice['gw']}: {game}"
                     + (f"<br>{flag}" if flag else "")})
    return out
