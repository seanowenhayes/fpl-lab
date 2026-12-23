"""Your picks against the model's XI, from the same fifteen players."""
from __future__ import annotations

from itertools import zip_longest

import streamlit as st

import week as W
from ui import charts, data, parts


def gap(advice):
    best = advice["best"].score
    a, b, c = st.columns(3)
    a.metric("Your picks", f"{advice['your_score']:.2f}",
             help="Projected points for your XI, with the captain doubled")
    b.metric("Model's XI", f"{best:.2f}",
             help="The best legal XI and captain from the same fifteen players")
    c.metric("Gap", f"{best - advice['your_score']:+.2f}",
             help="Projected points you gain by copying the model's XI. It is free.")
    if not advice["legal"]:
        st.warning("Your XI is not a legal formation.", icon=":material/warning:")


def totals(weeks):
    """Predicted team score per gameweek. ``weeks`` is {gameweek: advice}."""
    st.subheader(f"Predicted team score, GW{min(weeks)} to GW{max(weeks)}")
    rows = []
    for who, score in (("Your picks", lambda a: a["your_score"]),
                       ("Model's XI", lambda a: a["best"].score)):
        points = {f"GW{g}": score(a) for g, a in weeks.items()}
        rows.append({"Team": who, **points, "Total": sum(points.values())})
    st.dataframe(rows, hide_index=True, column_config={
        c: st.column_config.NumberColumn(c, format="%.1f") for c in rows[0] if c != "Team"})
    st.caption("Eleven starters with the captain doubled, from the fifteen you own now, "
               "with no transfers or chips. Your picks keeps today's XI and captain every "
               "week. The model's XI picks again each week.")


def pitches(advice, boot, fixtures):
    best = advice["best"]
    moved = advice["swaps_in"] + advice["swaps_out"]
    yours, model = st.columns(2, gap="large")
    with yours:
        st.subheader("Your picks")
        draw = lambda ids: parts.pitch_players(                   # noqa: E731
            ids, advice, boot, fixtures, advice["your_captain"], advice["your_vice"],
            moved)
        charts.show(charts.pitch(draw(advice["your_xi"]), draw(advice["bench_now"]),
                                 "Swapped by the model"), key="your-xi")
    with model:
        st.subheader("Model's XI")
        draw = lambda ps: parts.pitch_players(                    # noqa: E731
            [p["id"] for p in ps], advice, boot, fixtures, best.captain["id"],
            best.vice["id"] if best.vice else None, moved)
        charts.show(charts.pitch(draw(best.xi), draw(best.bench), "Swapped from your picks"),
                    key="model-xi")


def changes(advice, el, later):
    best, proj = advice["best"], advice["proj"]

    def show(i):
        return f"{el[i]['web_name']} ({proj.get(i, 0.0):.2f})" if i else "none"

    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Swaps")
        moves = [{"Change": "XI", "Now": show(o), "Model": show(i)}
                 for o, i in zip_longest(advice["swaps_out"], advice["swaps_in"])]
        for title, now, then in (
                ("Captain", advice["your_captain"], best.captain["id"]),
                ("Vice-captain", advice["your_vice"], best.vice and best.vice["id"])):
            if now != then:
                moves.append({"Change": title, "Now": show(now), "Model": show(then)})
        if moves:
            st.dataframe(moves, hide_index=True)
            if later:
                st.caption("Projected points in brackets. This is a look ahead, so wait "
                           "until that gameweek is next before changing your team.")
            else:
                st.caption("Projected points in brackets. Make the changes in the FPL "
                           "app, then refresh your team.")
                st.page_link("views/tasks.py", label="Refresh your team")
        else:
            st.success("Your XI and captains already match the model.",
                       icon=":material/check_circle:")
    with right:
        st.subheader("Bench order")
        order = [p["id"] for p in best.bench]
        st.dataframe([{"Slot": slot, "Now": show(a), "Model": show(b)} for slot, a, b in
                      zip_longest(("Goalkeeper", "First sub", "Second sub", "Third sub"),
                                  advice["bench_now"], order)], hide_index=True)
        st.caption("Your bench order already matches the model."
                   if order == advice["bench_now"] else
                   "FPL brings on the first substitute who keeps the formation legal.")


def outlook(advice, boot, fixtures):
    case = data.plan_case()
    gws, proj = case["gws"], case["proj"]
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    games = [parts.opponents(boot, fixtures, g) for g in gws]
    ids = advice["your_xi"] + advice["bench_now"]
    names = [f"{el[i]['web_name']} ({short[el[i]['team']]})" for i in ids]
    cols = [f"GW{g}" for g in gws]
    st.subheader(f"Projected points, GW{gws[0]} to GW{gws[-1]}")
    chart, table = st.tabs(["Chart", "Table"])
    text, hover = [], []
    for i, who in zip(ids, names):
        against = [g.get(el[i]["team"]) for g in games]
        text.append([f"{v:.1f}<br>{a}" if a else "No game"
                     for v, a in zip(proj[i], against)])
        hover.append([f"<b>{who}</b><br>{c}: {a or 'no game'}<br>{v:.2f} projected points"
                      for c, v, a in zip(cols, proj[i], against)])
    with chart:
        charts.show(charts.heatmap(names, cols, [proj[i] for i in ids], text, hover,
                                   "Projected points", x="Gameweek",
                                   y="Your players, in pick order"), key="outlook")
    with table:
        st.dataframe([{"Player": who, "Position": W.POS[el[i]["element_type"]],
                       **dict(zip(cols, proj[i])), "Total": sum(proj[i])} for i, who in zip(ids, names)],
                     hide_index=True, column_config={
                         c: st.column_config.NumberColumn(c, format="%.2f")
                         for c in cols + ["Total"]})


def page():
    status, boot, fixtures = data.snapshot(), data.bootstrap(), data.fixtures()
    first = data.next_gameweek()["id"]
    weeks = {g["id"]: data.lineup(g["id"]) for g in boot["events"]
             if first <= g["id"] < first + 5}
    gw = st.segmented_control("Gameweek", list(weeks), default=first, required=True,
                              key="team-gw", format_func=lambda g: f"GW{g}")
    advice = weeks[gw]
    st.caption(f"Scored for GW{advice['gw']}. Your picks were last changed "
               f"{(status['picks_updated'] or 'at an unknown time')[:16].replace('T', ' ')}.")
    parts.stale_warning(status)
    gap(advice)
    totals(weeks)
    pitches(advice, boot, fixtures)
    changes(advice, {e["id"]: e for e in boot["elements"]}, gw != first)
    outlook(advice, boot, fixtures)


st.title("My team")
parts.section(page)
