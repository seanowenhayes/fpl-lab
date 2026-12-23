"""Every player's price against projection, and how one projection was reached."""
from __future__ import annotations

import streamlit as st

import week as W
from ui import charts, data, parts

AVERAGE = "Average"
NOTE = {"blank": "No game in GW{gw}, so the projection is zero.",
        "no minutes": "No minutes this season, so there is no rate to work from and "
                      "the projection is zero."}


# ------------------------------------------------------------------ every player
def choose(ids, key):
    """Copy a click on the chart or table into the player box."""
    picked = st.session_state[key].selection
    if key == "scatter":
        found = [p["customdata"][0] for p in picked.points]
    else:
        found = [ids[r] for r in picked.rows if r < len(ids)]
    if found:
        st.session_state["player"] = found[0]


def rows_for(gws, proj):
    boot, mine = data.bootstrap(), data.my_ids()
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    out = []
    for e in boot["elements"]:
        points = [proj[g].get(e["id"], 0.0) for g in gws]
        out.append({"id": e["id"], "player": e["web_name"], "team": short[e["team"]],
                    "pos": W.POS[e["element_type"]], "price": e["now_cost"] / 10,
                    "proj": sum(points) / len(points), "points": e["total_points"],
                    "minutes": e["minutes"], "form": float(e.get("form") or 0),
                    "owned": float(e.get("selected_by_percent") or 0),
                    "news": e.get("news") or "", "mine": e["id"] in mine})
    return out


def filters(rows, gws):
    # other pages link here with ?club=<short name>, which then acts as a normal filter
    if st.query_params.get("club") in {r["team"] for r in rows}:
        st.session_state["clubs"] = [st.query_params.pop("club")]
    bar = st.container(horizontal=True, vertical_alignment="bottom")
    with bar:
        when = st.segmented_control(
            "Projection for", [AVERAGE] + gws, default=gws[0], required=True, key="when",
            format_func=lambda g: f"GW{gws[0]}–{gws[-1]} average" if g == AVERAGE
            else f"GW{g}")
        pos = st.pills("Position", list(W.POS.values()), selection_mode="multi", key="pos")
    bar = st.container(horizontal=True, vertical_alignment="bottom")
    with bar:
        clubs = st.multiselect("Club", sorted({r["team"] for r in rows}), key="clubs",
                               placeholder="Every club", width=260)
        top = max(r["price"] for r in rows)
        low = min(r["price"] for r in rows)
        price = st.slider("Highest price", low, max(top, low + 0.1), max(top, low + 0.1),
                          0.1, format="£%.1fm", key="price", width=220)
        minutes = st.slider("Fewest minutes this season", 0,
                            max(max(r["minutes"] for r in rows), 90), 90, 90,
                            key="minutes", width=220)
        only = st.toggle("Only my team", key="only")

    def keep(r):
        return ((not pos or r["pos"] in pos) and (not clubs or r["team"] in clubs)
                and r["price"] <= price + 1e-9 and r["minutes"] >= minutes
                and (r["mine"] or not only))
    return when, keep


def named(rows, chosen):
    """Ids to label on the chart: the player chosen, then the five best projections
    that are far enough from a name already placed to be readable."""
    placed = [r for r in rows if r["id"] == chosen]
    for r in sorted(rows, key=lambda r: -r["proj"])[:5]:
        if all(abs(r["price"] - o["price"]) > 1.2 or abs(r["proj"] - o["proj"]) > 0.4
               for o in placed):
            placed.append(r)
    return {r["id"] for r in placed}


def everyone(rows, unit, chosen):
    st.caption(f"{len(rows)} players. Click a point, or a row in the table, to open "
               "the player below.")
    if not rows:
        st.info("No player matches these filters.", icon=":material/filter_alt_off:")
        return
    labelled = named(rows, chosen)
    dots = [{"id": r["id"], "x": r["price"], "y": r["proj"], "mine": r["mine"],
             "label": r["player"] if r["id"] in labelled else "",
             "hover": f"<b>{r['player']}</b> ({r['team']}, {r['pos']})<br>"
                      f"£{r['price']:.1f}m, {r['proj']:.2f} projected points<br>"
                      f"{r['points']} points so far, owned by {r['owned']:.1f}%"
                      + (f"<br>{r['news']}" if r["news"] else "")} for r in rows]
    groups = [("Other players", [d for d in dots if not d["mine"] and d["id"] != chosen], False),
              ("Your team", [d for d in dots if d["mine"] and d["id"] != chosen], False),
              ("Selected", [d for d in dots if d["id"] == chosen], True)]
    chart, table = st.tabs(["Chart", "Table"])
    with chart:
        charts.show(charts.scatter(groups, "Price (£m)", unit), key="scatter",
                    on_select=lambda: choose(None, "scatter"), selection_mode="points")
    with table:
        rows = sorted(rows, key=lambda r: -r["proj"])
        ids = [r["id"] for r in rows]
        st.dataframe(
            rows, hide_index=True, key="table", selection_mode="single-row",
            on_select=lambda: choose(ids, "table"),
            column_order=("player", "team", "pos", "price", "proj", "points", "minutes",
                          "form", "owned", "mine", "news"),
            column_config={
                "player": "Player", "team": "Club", "pos": "Position",
                "price": st.column_config.NumberColumn("Price", format="£%.1fm"),
                "proj": st.column_config.NumberColumn("Projected", format="%.2f"),
                "points": "Points so far", "minutes": "Minutes",
                "form": st.column_config.NumberColumn("Form", format="%.1f"),
                "owned": st.column_config.NumberColumn("Owned", format="%.1f%%"),
                "mine": "Your team", "news": "News"})


# ------------------------------------------------------------------- one player
def describe(step, short, position):
    """(axis label, explanation) for one step of a projection's trace."""
    kind = step["step"]
    if kind == "rate":
        return "Points per 90", (
            f"{step['points']} points in {step['minutes']} minutes, pulled toward "
            f"{step['target']:.2f}, the average for a {position}")
    if kind == "minutes":
        return "Minutes", f"Expected to play {step['expected']:.0f} of 90 minutes"
    if kind == "fixture":
        game = f"{short[step['opponent']]} ({'H' if step['home'] else 'A'})"
        size = f"{step['multiplier']:.2f} times an average fixture"
        return game, f"A second game, worth {size}" if step["extra"] else f"Worth {size}"
    if kind == "form":
        return "Form", ("Not used this early in the season" if step["form"] is None else
                        f"{step['weight']:.0%} of the projection is FPL form, "
                        f"now {step['form']:.1f}")
    if kind == "availability":
        return "Availability", f"{step['chance']:.0%} chance of being available"
    return "Floor", "A projection cannot be below zero"


def why(e, gw, trace, short):
    st.subheader(f"Why this projection for GW{gw}?")
    got = trace[e["id"]]
    if got["why_zero"]:
        st.info(NOTE[got["why_zero"]].format(gw=gw), icon=":material/event_busy:")
    else:
        steps, running, rows, hover = got["steps"], 0.0, [], []
        for s in steps:
            label, text = describe(s, short, W.POS[e["element_type"]])
            if any(r["Step"] == label for r in rows):    # the same opponent twice
                label += ", second game"
            running += s["delta"]
            rows.append({"Step": label, "Change": s["delta"], "Total": running,
                         "Reason": text})
            hover.append(f"<b>{label}</b><br>{text}<br>{s['delta']:+.2f}, "
                         f"making {running:.2f}")
        chart, table = st.tabs(["Chart", "Table"])
        with chart:
            charts.show(charts.waterfall([r["Step"] for r in rows],
                                         [s["delta"] for s in steps], got["final"],
                                         hover, "projected points"), key="why")
        with table:
            st.dataframe(rows, hide_index=True, column_config={
                "Change": st.column_config.NumberColumn(format="%+.2f"),
                "Total": st.column_config.NumberColumn(format="%.2f"),
                "Reason": st.column_config.TextColumn(width="large")})
        st.caption("It starts from points per 90 minutes. Each step then adds or takes "
                   "away points. Blue adds, red takes away.")

    def compare():
        old = data.stored_projection(e["id"], gw)
        if old is not None and abs(old - got["final"]) >= 0.005:
            st.caption(f"fpl.db holds {old:.2f} from its last rebuild. This page uses "
                       "the latest FPL data and the current model. Rebuild data to match.")
    parts.section(compare)


def season(e, boot, fixtures):
    st.subheader("This season")
    got = data.played(e["id"])
    if got.empty:
        st.info("No gameweeks recorded yet. Run Rebuild data on the Tasks page if this "
                "player is new.", icon=":material/hourglass_empty:")
        return
    gws = [f"GW{g}" for g in got["gw"]]
    against = [parts.opponents(boot, fixtures, r.gw).get(r.team_id, "no game")
               for r in got.itertuples()]
    a, b = st.columns(2, gap="large")
    with a:
        st.markdown("**Points**")
        charts.show(charts.columns(gws, got["total_points"], [
            f"<b>{g}</b>: {o}<br>{r.total_points} points<br>{r.goals_scored} goals, "
            f"{r.assists} assists, {r.bonus} bonus"
            for g, o, r in zip(gws, against, got.itertuples())],
            "Gameweek", "Points"), key="points")
    with b:
        st.markdown("**Minutes**")
        charts.show(charts.columns(gws, got["minutes"], [
            f"<b>{g}</b>: {o}<br>{r.minutes} minutes"
            for g, o, r in zip(gws, against, got.itertuples())],
            "Gameweek", "Minutes"), key="minutes-played")
    st.markdown("**Goals against expected goals (xG), running total**")
    if got["expected_goals"].isna().all():
        st.info("FPL has published no xG for this player.", icon=":material/info:")
    else:
        charts.show(charts.lines(gws, {
            "Goals": got["goals_scored"].cumsum(),
            "xG": got["expected_goals"].fillna(0).cumsum()}, "Gameweek", "Goals"),
            key="xg")
        gap = got["goals_scored"].sum() - got["expected_goals"].sum()
        st.caption(f"{abs(gap):.1f} goals {'more' if gap >= 0 else 'fewer'} than the "
                   "chances were worth.")
    with st.expander("Table"):
        st.dataframe(got.drop(columns="team_id").assign(opponent=against),
                     hide_index=True, column_config={
                         "gw": "Gameweek", "minutes": "Minutes", "total_points": "Points",
                         "goals_scored": "Goals", "assists": "Assists",
                         "expected_goals": "xG", "expected_assists": "xA",
                         "bonus": "Bonus", "clean_sheets": "Clean sheets",
                         "opponent": "Opponent"})


def past(e):
    st.subheader("Past seasons")
    got = data.past_seasons(e["id"])
    if got.empty:
        st.info("No past Premier League seasons in the archive, which starts in 2021-22.",
                icon=":material/history:")
        return
    st.dataframe(got, hide_index=True, column_config={
        "season": "Season", "clubs": "Club", "games": "Games", "starts": "Starts",
        "minutes": "Minutes", "points": "Points",
        "per_90": st.column_config.NumberColumn("Points per 90", format="%.2f"),
        "goals": "Goals", "xg": st.column_config.NumberColumn("xG", format="%.1f"),
        "assists": "Assists", "xa": st.column_config.NumberColumn("xA", format="%.1f")})
    if got["xg"].isna().any():
        st.caption("None means the archive has no starts, xG or xA for that season.")


def history(e, gw):
    st.subheader("Price and projection history")
    got = data.recorded(e["id"], gw)
    if got.empty:
        st.info("journal.db has no record of this player yet. Each data rebuild adds one.",
                icon=":material/history:")
        return
    a, b = st.columns(2, gap="large")
    with a:
        st.markdown("**Price**")
        charts.show(charts.lines(got["ts"], {"Price": got["price"]}, "Recorded (UTC)",
                                 "Price (£m)", step=True), key="price-history")
    with b:
        st.markdown(f"**Projection for GW{gw}**")
        seen = got.dropna(subset="proj")
        if seen.empty:
            st.info(f"No projection for GW{gw} has been recorded yet.",
                    icon=":material/history:")
        else:
            charts.show(charts.lines(seen["ts"], {"Projection": seen["proj"]},
                                     "Recorded (UTC)", "Projected points"),
                        key="projection-history")
    n = len(got)
    st.caption(f"{n} record{'s' if n != 1 else ''} since {got['ts'].iloc[0]:%d %b %Y}. "
               "Each data rebuild adds one, so this grows over the season.")


def detail(e, gw, trace, row, span, total):
    boot, fixtures = data.bootstrap(), data.fixtures()
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    tiles = st.container(horizontal=True)
    for label, value in (("Club", row["team"]), ("Position", row["pos"]),
                         ("Price", f"£{row['price']:.1f}m"),
                         (f"GW{gw} projection", f"{trace[e['id']]['final']:.2f}"),
                         (f"{span} total", f"{total:.2f}"),
                         ("Points so far", row["points"]), ("Form", f"{row['form']:.1f}"),
                         ("Owned by", f"{row['owned']:.1f}%")):
        tiles.metric(label, value)
    if row["news"]:
        st.warning(row["news"], icon=":material/personal_injury:")
    parts.section(lambda: why(e, gw, trace, short))
    parts.section(lambda: season(e, boot, fixtures))
    parts.section(lambda: past(e))
    parts.section(lambda: history(e, gw))


def page():
    boot, first = data.bootstrap(), data.next_gameweek()["id"]
    gws = [g["id"] for g in boot["events"] if first <= g["id"] < first + 5]
    got = {g: data.explain(g) for g in gws}
    proj = {g: p for g, (p, _) in got.items()}
    el = {e["id"]: e for e in boot["elements"]}

    when, keep = filters(rows_for(gws, proj), gws)
    rows = rows_for(gws if when == AVERAGE else [when], proj)
    by_id = {r["id"]: r for r in rows}
    above = st.container()                  # drawn after the box below is read
    st.divider()
    # the id is kept in the address, so other pages can link here with ?player=<id>
    asked = st.query_params.get("player", "")
    if st.session_state.get("player") not in by_id:
        st.session_state["player"] = (int(asked) if asked.isdigit() and int(asked) in by_id
                                      else max(rows, key=lambda r: r["proj"])["id"])
    chosen = st.selectbox(
        "Player", sorted(by_id, key=lambda i: (by_id[i]["player"], i)), key="player",
        format_func=lambda i: f"{by_id[i]['player']} ({by_id[i]['team']}, {by_id[i]['pos']})")
    st.query_params["player"] = str(chosen)
    with above:
        everyone([r for r in rows if keep(r)], "Projected points"
                 + (" per gameweek" if when == AVERAGE else ""), chosen)
    gw = gws[0] if when == AVERAGE else when
    detail(el[chosen], gw, got[gw][1], by_id[chosen],
           f"GW{gws[0]}–{gws[-1]}", sum(proj[g].get(chosen, 0.0) for g in gws))


st.title("Players")
parts.section(page)
