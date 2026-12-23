"""The transfer verdict and its plan, then every alternative the commands offer."""
from __future__ import annotations

import streamlit as st

import chip_calendar as CC
import chips as C
import planner as PL
import transfers as T
import wildcard as WC
from ui import charts, data, parts

VERDICT = {"horizon": 5, "hits": 0}      # what ./weekly transfers uses
HIT = 4


def points(label, sign=False):
    return st.column_config.NumberColumn(label, format="%+.2f" if sign else "%.2f")


def pounds(label, sign=False):
    return st.column_config.NumberColumn(label, format="£%+.1fm" if sign else "£%.1fm")


def horizon(key, default):
    """How many gameweeks to look over, no further than the season goes."""
    first = data.next_gameweek()["id"]
    left = max(e["id"] for e in data.bootstrap()["events"]) - first + 1
    top = min(8, left)
    return st.segmented_control("Gameweeks ahead", list(range(1, top + 1)),
                                default=min(default, top), required=True, key=key)


def names():
    """A function from element id to "Player (CLUB)"."""
    return PL.namer(data.bootstrap())


def span(gw, weeks):
    return f"GW{gw}" if weeks == 1 else f"GW{gw} to GW{gw + weeks - 1}"


def capital(text):
    return text[0].upper() + text[1:]


# ---------------------------------------------------------------- the verdict
@st.fragment(parallel=True)
def verdict():
    """The solve takes seconds, so it runs beside the rest of the page."""
    def draw():
        with st.container(horizontal=True):
            ahead = horizon("plan-horizon", VERDICT["horizon"])
            hits = st.segmented_control(
                "Hits allowed per gameweek", [0, 1, 2, 3], default=VERDICT["hits"],
                required=True, key="plan-hits", help="Each hit costs 4 points.")
        case, name = data.plan_case(ahead), names()
        with st.spinner("Solving the transfer plan…"):
            plan = data.plan(case, hits)
        el = {e["id"]: e for e in data.bootstrap()["elements"]}
        text = PL.verdict(plan["weeks"][0], case["ft"], hits, name, el)
        usual = hits == VERDICT["hits"] and len(case["gws"]) == min(
            VERDICT["horizon"], 39 - case["gw"])
        with st.container(border=True):
            st.markdown("**Transfer verdict**" if usual else "**With these settings**")
            st.markdown(f"#### {capital(text)}")
            if not usual:
                st.caption("This is not the verdict. The verdict looks five gameweeks "
                           "ahead and allows no hits."
                           + (" Allowing hits lost about 0.8 points per gameweek in the "
                              "decision replay." if hits else ""))
        tiles = st.container(horizontal=True)
        tiles.metric("Plan", f"{plan['points']:.1f}",
                     help="Projected points over these gameweeks, less any hits")
        tiles.metric("No transfers", f"{plan['hold_points']:.1f}",
                     help="The same gameweeks with the fifteen you own now")
        tiles.metric("Difference", f"{plan['points'] - plan['hold_points']:+.1f}")
        weeks(case, plan, name, el)
    parts.section(draw)


def weeks(case, plan, name, el):
    order = lambda ids: sorted(ids, key=lambda i: el[i]["element_type"])  # noqa: E731
    chart, table = st.columns([1, 2], gap="large")
    with chart:
        charts.show(charts.lines(
            [f"GW{g}" for g in case["gws"]],
            {"Plan": [w["xi_pts"] for w in plan["weeks"]],
             "No transfers": [w["xi_pts"] for w in plan["hold_weeks"]]},
            "Gameweek", "Projected points"), key="plan-weeks")
    with table:
        st.dataframe([{
            "Gameweek": g,
            "Moves": ", ".join(f"{name(o)} → {name(i)}" for o, i in
                               zip(order(w["out"]), order(w["in"]))) or "None",
            "Captain": el[w["captain"]]["web_name"], "Free": round(w["ft"]),
            **({"Hits": -HIT * w["hits"]} if any(x["hits"] for x in plan["weeks"]) else {}),
            "Plan": w["xi_pts"], "No transfers": h["xi_pts"]}
            for g, w, h in zip(case["gws"], plan["weeks"], plan["hold_weeks"])],
            hide_index=True, column_config={
                "Gameweek": st.column_config.NumberColumn("GW"),
                "Free": st.column_config.NumberColumn("Free"),
                "Hits": st.column_config.NumberColumn("Hit points"),
                "Plan": points("Plan"), "No transfers": points("No transfers")})
        st.caption("Only the first gameweek is advice. The rest is planned again next "
                   "week. Weekly points are before hits, with the captain "
                   "doubled. Free is the free transfers you would have.")


# ----------------------------------------------------------- alternative moves
def moves():
    case = data.move_case(horizon("moves-horizon", 4))
    with st.spinner("Pricing every one- and two-transfer move…"):
        found = data.moves(case)
    name, best = names(), found["best"]

    def said(ids):
        return " + ".join(name(i) for i in ids)
    if best["out"]:
        st.markdown(f"Highest projection: **{said(best['out'])} → {said(best['in'])}**")
        cost = (f", after {HIT * best['hits']} points of hits. It takes "
                f"{T.break_even(best['hits'], found['gross']):.1f} gameweeks to repay"
                if best["hits"] else "")
        st.caption(f"{best['gain']:+.2f} points per gameweek over "
                   f"{span(case['gw'], case['horizon'])}{cost}.")
    else:
        st.markdown("Highest projection: **no transfer**")
    share = T.form_share(found)
    if share:
        st.caption(f"Before hits it gains {found['gross']:+.2f} per gameweek, or "
                   f"{found['gross_without_form']:+.2f} without recent form, so "
                   f"{share} is form. Form is the least reliable input.")
    for title, options in (("One transfer", found["singles"]),
                           ("Two transfers", found["doubles"])):
        st.markdown(f"**{title}**")
        if not options:
            st.caption("No legal move fits your budget.")
            continue
        st.dataframe([{"Out": said(o["out"]), "In": said(o["in"]), "Gain": o["gain"],
                       "Points": o["points"], "Hit": -HIT * o["hits"],
                       "Cost": o["net"] / 10} for o in options],
                     hide_index=True, height="content", column_config={
                         "Gain": points("Gain after hits", sign=True),
                         "Points": points("Points before hits"),
                         "Hit": st.column_config.NumberColumn("Hit points"),
                         "Cost": pounds("Extra cost", sign=True)})
    st.caption(f"Points per gameweek for your best XI and captain. No transfer scores "
               f"{found['base']:.2f}. Hits are spread over the gameweeks shown. Every move "
               "sells at least one of your four weakest players by projection.")


# --------------------------------------------------------------------- chips
def chips():
    sets = dict(data.chip_sets())
    start = next(iter(sets))
    if len(sets) > 1:
        start = st.segmented_control(
            "Chip set", list(sets), default=start, required=True, key="chip-set",
            format_func=lambda g: f"GW{g} to GW{sets[g]}",
            help="Each half of the season has its own chips. Unplayed ones are lost.")
    case = data.chip_case(start, sets[start])
    held = [parts.CHIPS.get(k, k) + ("" if v == "available" else
                                     f" (blocked in GW{start})")
            for k, v in case["chips"].items() if C.held(v)]
    st.markdown(f"Unplayed in this set: **{', '.join(held) or 'none'}**")
    if not case["proj"]:
        st.info("Triple Captain and Free Hit are both used, so there is nothing to time.",
                icon=":material/check_circle:")
        return
    with st.spinner("Scoring every gameweek…"):
        got = data.chip_calendar(case)
    el = case["el"]
    who = lambda r: el[r["captain"]]["web_name"]                  # noqa: E731
    triple, free = got["split"] or (got["best_tc"], got["best_fh"])
    tiles = st.container(horizontal=True)
    for label, live, row, key in (("Triple Captain", got["tc_live"], triple, "tc"),
                                  ("Free Hit", got["fh_live"], free, "fh")):
        with tiles.container(border=True, width=300):
            st.metric(f"Best week for {label}",
                      f"GW{row['gw']}" if row else "None left" if live else "Used")
            if row:
                st.caption(f"{row[key]:+.2f} projected points"
                           + (f", on {who(row)}" if key == "tc" else ""))
    if got["split"]:
        st.caption(f"Both are best in GW{got['best_tc']['gw']}. Only one chip can be "
                   "played per gameweek, so this is the best pair of different weeks.")
    elif triple and free and triple["gw"] == free["gw"]:
        st.caption("Only one chip can be played per gameweek, so you can use only one "
                   "of these.")
    rows = got["rows"]
    series = {label: [r[key] for r in rows] for label, live, key in
              (("Triple Captain", got["tc_live"], "tc"),
               ("Free Hit", got["fh_live"], "fh")) if live}
    charts.show(charts.lines([f"GW{r['gw']}" for r in rows], series, "Gameweek",
                             "Extra projected points"), key="chip-weeks")
    if len(series) == 1:
        st.caption(f"Extra projected points from a {next(iter(series))}.")
    if got["fh_live"]:
        low, high = (f(r["fh"] - r["bench_share"] for r in rows) for f in (min, max))
        gain = f"{low:+.2f}" if len(rows) == 1 else f"{low:+.2f} to {high:+.2f}"
        st.caption("Free Hit compares the best squad you could afford with your own XI. As "
                   "in ./weekly chips, it counts 15% of the new squad's bench and none of "
                   f"yours, which flatters it. Without that it is worth {gain}.")
    with st.expander("Gameweek by gameweek"):
        st.dataframe([{"Gameweek": r["gw"], "Captain": who(r), "Captain points": r["cap_p"],
                       "Your XI": r["mine"],
                       **({"Free Hit XI": r["free"], "Free Hit gain": r["fh"]}
                          if got["fh_live"] else {})} for r in rows],
                     hide_index=True, height="content", column_config={
                         "Captain points": points("Captain points"),
                         "Your XI": points("Your XI"),
                         "Free Hit XI": points("Free Hit XI"),
                         "Free Hit gain": points("Free Hit gain", sign=True)})
    if got["tc_week"]:
        st.markdown(f"**Best captains in GW{got['tc_week']}**")
        proj, name = case["proj"][got["tc_week"]], names()
        st.dataframe([{"Player": name(i), "Price": el[i]["now_cost"] / 10,
                       "Points": proj[i], "Yours": i in case["squad"]}
                      for i in CC.captain_targets(case, got["tc_week"])],
                     hide_index=True, column_config={
                         "Price": pounds("Price"), "Points": points("Projected points")})
    st.caption("Every week assumes the fifteen you own now. The model does not time the "
               "Wildcard or Bench Boost.")


# ------------------------------------------------------------------ wildcard
def squad_spots(players, xi, mine, short):
    """The dicts `charts.pitch` draws for an optimised squad."""
    badge = {xi.captain["id"]: " (C)"}
    if xi.vice:
        badge[xi.vice["id"]] = " (V)"
    return [{"pos": p["pos"], "label": p["name"] + badge.get(p["id"], ""),
             "under": f"{short[p['club']]} £{p['cost'] / 10:.1f}m", "value": p["proj"],
             "changed": p["id"] not in mine,
             "hover": f"<b>{p['name']}</b> ({short[p['club']]})<br>£{p['cost'] / 10:.1f}m"
                      f"<br>{p['proj']:.2f} projected points per gameweek"} for p in players]


def wildcard():
    case = data.wildcard_case(horizon("wildcard-horizon", 4))
    with st.spinner("Building the best squad you can afford…"):
        found = data.wildcard(case)
    xi, weeks_ahead = found["xi"], case["horizon"]
    text = WC.verdict(case["chip"], found["gain"]).replace(" --", ",")
    st.markdown(f"**{capital(text)}**")
    tiles = st.container(horizontal=True)
    tiles.metric("New squad", f"{xi.score:.2f}", help="Projected points per gameweek")
    tiles.metric("Your squad", f"{found['my_score']:.2f}",
                 help="Projected points per gameweek")
    tiles.metric("Gain per gameweek", f"{found['gain']:+.2f}")
    tiles.metric("Money left", f"£{(case['budget'] - found['cost']) / 10:.1f}m",
                 help=f"From £{case['budget'] / 10:.1f}m: what your squad sells for, "
                      "plus the bank")
    st.caption(f"Averaged over {span(case['gw'], weeks_ahead)}. As in ./weekly wildcard, "
               "the new squad counts 15% of its bench and yours does not, which flatters "
               f"it. Without that the gain is {found['gain'] - found['bench_share']:+.2f}.")
    boot, name = data.bootstrap(), names()
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    left, right = st.columns([3, 2], gap="large")
    with left:
        draw = lambda ps: squad_spots(ps, xi, set(case["squad"]), short)  # noqa: E731
        charts.show(charts.pitch(draw(xi.xi), draw(xi.bench), "New player",
                                 same="You own"), key="wildcard-xi")
    with right:
        cost = {p["id"]: p["cost"] for p in case["pool"]}
        for title, ids, price in (("Out", found["out"], case["sell"]),
                                  ("In", found["in"], cost)):
            st.markdown(f"**{title} ({len(ids)})**")
            st.dataframe([{"Player": name(i), "Price": price[i] / 10,
                           "Points": case["proj"].get(i, 0.0)} for i in ids],
                         hide_index=True, height="content", column_config={
                             "Price": pounds("Sells for" if title == "Out" else "Price"),
                             "Points": points("Points per gameweek")})


# ------------------------------------------------------------------- upgrades
def upgrades():
    el = {e["id"]: e for e in data.bootstrap()["elements"]}
    squad, name = data.squad_state()[0], names()
    with st.container(horizontal=True, vertical_alignment="bottom"):
        target = st.selectbox("Player to replace", [None] + squad, key="upgrade", width=300,
                              format_func=lambda i: name(i) if i else
                              "Weakest by projection")
        ahead = horizon("upgrade-horizon", 8)
    got = data.upgrades(target, ahead)
    out, rows = el[got["target"]], got["rows"]
    st.markdown(f"**{name(out['id'])}**: £{out['now_cost'] / 10:.1f}m, "
                f"{got['proj'].get(out['id'], 0.0):.2f} projected points per gameweek, "
                f"{out['total_points']} points so far. "
                f"Up to £{got['budget'] / 10:.1f}m for a replacement.")
    if not rows:
        st.info(f"No affordable replacement gains points, so keep {out['web_name']}.",
                icon=":material/check_circle:")
        return
    st.dataframe([{"Player": name(i), "Gain": gain, "Cost": net / 10,
                   "Total": gain * ahead - HIT, "Repaid": HIT / gain,
                   "Owned": float(el[i]["selected_by_percent"]),
                   "So far": el[i]["total_points"]} for gain, i, net in rows[:8]],
                 hide_index=True, height="content", column_config={
                     "Gain": points("Gain per gameweek", sign=True),
                     "Cost": pounds("Extra cost", sign=True),
                     "Total": points("Total after a hit", sign=True),
                     "Repaid": st.column_config.NumberColumn("Gameweeks to repay a hit",
                                                             format="%.1f"),
                     "Owned": st.column_config.NumberColumn("Owned by", format="%.1f%%"),
                     "So far": st.column_config.NumberColumn("Points so far")})
    st.caption(f"Averaged over {span(got['gw'], ahead)}, for your best XI and captain. Use a "
               "free transfer only: taking hits lost the decision replay. As in ./weekly "
               "bench, the budget uses the player's current price, which can be above "
               "what FPL pays you for them.")


SECTIONS = {"Other moves": moves, "Chip timing": chips, "Wildcard squad": wildcard,
            "Player upgrades": upgrades}


@st.fragment(parallel=True)
def alternatives():
    """Only the open tab is worked out, and only this part reruns to do it."""
    for tab, draw in zip(st.tabs(list(SECTIONS), key="section", on_change="rerun"),
                         SECTIONS.values()):
        if tab.open:
            with tab:
                parts.section(draw)


st.title("Transfers and chips")
try:
    parts.stale_warning(data.snapshot())
except data.Unavailable:
    pass                                # each part below says so
verdict()
st.divider()
st.subheader("Alternatives")
st.caption("Options to look through. None of them is the verdict above, and they can "
           "disagree with it.")
alternatives()
