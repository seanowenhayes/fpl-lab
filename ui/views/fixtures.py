"""Who plays whom, how the model rates each club, and one club in detail."""
from __future__ import annotations

import streamlit as st

import projection as P
from ui import charts, data, parts

EASE = {1: "very easy", 2: "easy", 3: "average", 4: "hard", 5: "very hard"}


# label -> (colour bar title, value of one cell, its text, table format)
VIEWS = {
    "Expected goals": ("Expected goals", lambda c: c["goals"],
                       lambda c: f"{c['goals']:.2f}", "%.2f"),
    "Clean-sheet chance": ("Clean-sheet chance", lambda c: c["cs"],
                           lambda c: f"{c['cs']:.0%}", "percent"),
    "FPL difficulty": ("FPL difficulty (5 is hardest)",
                       lambda c: sum(g["fdr"] for g in c["games"]) / len(c["games"]),
                       lambda c: " and ".join(str(g["fdr"]) for g in c["games"]), "%.1f"),
}


def choose():
    """Copy a click on the ratings chart into the team box."""
    found = [p["customdata"][0] for p in st.session_state["ratings"].selection.points]
    if found:
        st.session_state["team-id"] = found[0]


def game(g, short):
    return f"{short[g['opponent']]} ({'H' if g['home'] else 'A'})"


def describe(name, gw, cell, short):
    if not cell:
        return f"<b>{name}</b>, GW{gw}<br>No game"
    return f"<b>{name}</b>, GW{gw}<br>" + "<br>".join(
        f"{game(g, short)}: {g['goals']:.2f} expected goals, {g['against']:.2f} against, "
        f"{g['cs']:.0%} clean sheet, difficulty {g['fdr']} ({EASE.get(g['fdr'], 'unknown')})"
        for g in cell["games"])


# ------------------------------------------------------------------- the grid
def grid(ahead, teams, short):
    gws = list(ahead)
    st.subheader(f"Fixtures, GW{gws[0]} to GW{gws[-1]}")
    view = st.segmented_control("Show", list(VIEWS), default="Expected goals",
                                required=True, key="view")
    unit, value, words, fmt = VIEWS[view]
    # a blank is None, because zero would read as a very low number
    values = {t: [value(ahead[g][t]) if t in ahead[g] else None for g in gws]
              for t in teams}
    known = [v for row in values.values() for v in row if v is not None] or [0]
    look, easy_first = {"span": (min(known), max(known))}, view == "FPL difficulty"
    if easy_first:                                # low is good here, so easy is blue
        look = {"span": (1, 5), "scale": [[1 - at, colour] for at, colour
                                          in reversed(charts.diverging())]}

    def rank(t):
        seen = [v for v in values[t] if v is not None]
        if easy_first:
            return sum(seen) / len(seen) if seen else 9
        return -sum(seen)
    order = sorted(teams, key=rank)
    cols, names = [f"GW{g}" for g in gws], [teams[t] for t in order]
    text = [[f"{words(c)}<br>{', '.join(game(g, short) for g in c['games'])}" if c
             else "No game" for c in (ahead[g].get(t) for g in gws)] for t in order]
    cells = [values[t] for t in order]
    chart, table = st.tabs(["Chart", "Table"])
    with chart:
        charts.show(charts.heatmap(
            names, cols, cells, text,
            [[describe(teams[t], g, ahead[g].get(t), short) for g in gws] for t in order],
            unit, x="Gameweek", y="Club", ticks=".0%" if fmt == "percent" else None,
            **look), key="grid")
    with table:
        st.dataframe([{"Club": teams[t], **dict(zip(cols, row))}
                      for t, row in zip(order, cells)], hide_index=True, height="content",
                     column_config={c: st.column_config.NumberColumn(c, format=fmt)
                                    for c in cols})
    st.caption({
        "Expected goals": "Goals the model expects each club to score. A double gameweek "
                          "adds both games. The best run is on top.",
        "Clean-sheet chance": "The chance of keeping at least one clean sheet that "
                              "gameweek. The best run is on top.",
        "FPL difficulty": "FPL's own rating, from 1 (easiest) to 5 (hardest). The model "
                          "does not use it. A double gameweek is coloured by its average. "
                          "The easiest run is on top.",
    }[view])
    undated = sum(f["event"] is None for f in data.fixtures())
    if undated:
        st.caption(f"{undated} postponed game{'s have' if undated != 1 else ' has'} no "
                   "gameweek yet, so more doubles may follow.")
    parts.section(lambda: compare(ahead))


def compare(ahead):
    """Say so when fpl.db holds other numbers than this page."""
    for gw, now in ahead.items():
        old = data.stored_forecast(gw)
        if old.empty:
            continue
        if set(old["team_id"]) != set(now) or any(
                abs(a - b) >= 0.005 for r in old.itertuples() for a, b in
                ((r.lambda_for, now[r.team_id]["goals"]),
                 (r.lambda_against, now[r.team_id]["against"]),
                 (r.p_clean_sheet, now[r.team_id]["cs"]))):
            st.caption("fpl.db holds other values from its last rebuild. This page uses the "
                       "latest FPL data and the current model. Rebuild data to match.")
            return


# ---------------------------------------------------------------- the ratings
def ratings(strength, teams, short, chosen):
    st.subheader("Attack and defence")
    dots = {t: {"id": t, "x": a, "y": d, "label": short[t],
                "hover": f"<b>{teams[t]}</b><br>Scores {a:.2f} times the average<br>"
                         f"Concedes {d:.2f} times the average"}
            for t, (a, d) in strength.items()}
    chart, table = st.tabs(["Chart", "Table"])
    with chart:
        charts.show(charts.ratings(
            [("Other clubs", [d for t, d in dots.items() if t != chosen], False),
             ("Selected", [dots[chosen]], True)],
            "Attack: goals scored against the average", "Defence: goals conceded"),
            key="ratings", on_select=choose, selection_mode="points")
    with table:
        st.dataframe([{"Club": teams[t], "Attack": a, "Defence": d} for t, (a, d) in
                      sorted(strength.items(), key=lambda kv: kv[1][1] - kv[1][0])],
                     hide_index=True, height="content", column_config={
                         c: st.column_config.NumberColumn(c, format="%.2f")
                         for c in ("Attack", "Defence")})
    st.caption("1 is the league average. Further right scores more and higher up concedes "
               "less, so the best clubs are top right. Ratings use this season's xG, or "
               "goals where there is none, pulled toward the average while there are few "
               "games. Click a club to open it below.")


# ------------------------------------------------------------------- one club
def upcoming(team, ahead, short):
    st.subheader("Next games")
    rows = []
    for gw, cells in ahead.items():
        for g in cells[team]["games"] if team in cells else [None]:
            rows.append({"GW": gw, "Opponent": game(g, short) if g else "No game",
                         **({"Goals for": g["goals"], "Goals against": g["against"],
                             "Clean sheet": g["cs"], "Difficulty": g["fdr"]}
                            if g else {})})
    st.dataframe(rows, hide_index=True, height="content", column_config={
        "Goals for": st.column_config.NumberColumn(format="%.2f"),
        "Goals against": st.column_config.NumberColumn(format="%.2f"),
        "Clean sheet": st.column_config.NumberColumn(format="percent")})


def season(team, short):
    st.subheader("xG for and against")
    got = data.results(team)
    if not got:
        st.info("No finished games yet.", icon=":material/hourglass_empty:")
        return
    known = [r for r in got if r["xg"] is not None]
    if not known:
        st.info("fpl.db has no xG for these games. Run Rebuild data on the Tasks page.",
                icon=":material/info:")
    else:
        weeks = [r["gw"] for r in got]
        x = [f"GW{r['gw']}" + (f" {game(r, short)}" if weeks.count(r["gw"]) > 1 else "")
             for r in got]
        charts.show(charts.lines(x, {"xG for": [r["xg"] for r in got],
                                     "xG against": [r["xg_against"] for r in got]},
                                 "Gameweek", "Expected goals"), key="team-xg")
        n = len(known)
        st.caption(f"Per game: {sum(r['xg'] for r in known) / n:.2f} xG for and "
                   f"{sum(r['xg_against'] for r in known) / n:.2f} against. The same "
                   f"games finished {sum(r['scored'] for r in known) / n:.2f} for and "
                   f"{sum(r['conceded'] for r in known) / n:.2f} against."
                   + (" FPL does not split xG between the two games of a double gameweek, "
                      "so those are gaps." if n < len(got) else ""))
    with st.expander("Results"):
        st.dataframe([{"Gameweek": r["gw"], "Opponent": game(r, short),
                       "Score": f"{r['scored']}–{r['conceded']}", "xG for": r["xg"],
                       "xG against": r["xg_against"]} for r in got],
                     hide_index=True, height="content", column_config={
                         c: st.column_config.NumberColumn(c, format="%.2f")
                         for c in ("xG for", "xG against")})


def club(team, ahead, strength, short):
    place = {t: n for n, t in enumerate(
        sorted(strength, key=lambda t: -strength[t][0]), 1)}, {t: n for n, t in enumerate(
            sorted(strength, key=lambda t: strength[t][1]), 1)}
    tiles = st.container(horizontal=True)
    for label, value, rank, tip in (
            ("Attack", strength[team][0], place[0][team], "Higher is better"),
            ("Defence", strength[team][1], place[1][team], "Lower is better")):
        tiles.metric(f"{label}, ranked {rank} of {len(strength)}", f"{value:.2f}",
                     help=f"{tip}. 1 is the league average.")
    st.page_link("views/players.py", label=f"{short[team]} players",
                 icon=":material/arrow_forward:", query_params={"club": short[team]})
    left, right = st.columns(2, gap="large")
    with left:
        upcoming(team, ahead, short)
    with right:
        parts.section(lambda: season(team, short))


def page():
    boot, first = data.bootstrap(), data.next_gameweek()["id"]
    teams = {t["id"]: t["name"] for t in boot["teams"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    ahead = data.forecast([e["id"] for e in boot["events"]
                           if first <= e["id"] < first + P.FORECAST_WEEKS])
    strength = data.team_strengths()
    grid(ahead, teams, short)
    above = st.container()                  # drawn after the box below is read
    st.divider()
    # the id is kept in the address, so other pages can link here with ?team=<id>
    asked = st.query_params.get("team", "")
    if st.session_state.get("team-id") not in teams:
        st.session_state["team-id"] = (
            int(asked) if asked.isdigit() and int(asked) in teams
            else max(strength, key=lambda t: strength[t][0] - strength[t][1]))
    chosen = st.selectbox("Club", sorted(teams, key=teams.get), key="team-id",
                          format_func=teams.get)
    st.query_params["team"] = str(chosen)
    with above:
        ratings(strength, teams, short, chosen)
    club(chosen, ahead, strength, short)


st.title("Fixtures and teams")
parts.section(page)
