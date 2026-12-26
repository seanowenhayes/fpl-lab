"""How good the models are: forecasts this season, and decisions in past ones."""
from __future__ import annotations

from datetime import datetime

import streamlit as st

import squad as S
from ui import charts, data, jobs, parts

NAMES = {"projection": "Projection", "last-3 avg": "Last-3 average",
         "pts/game": "Points per game"}
SCORED = ["0 or less", "1 to 2", "3 to 5", "6 to 9", "10 or more"]   # backtest.SCORES
POSITIONS = {S.GK: "Goalkeepers", S.DEF: "Defenders", S.MID: "Midfielders",
             S.FWD: "Forwards"}
RULES = {"one-week": "One week ahead", "one-week-2.0": "One week, needs 2.0 points",
         "one-week-multi": "One week, several moves", "four-week": "Four-week average, hits",
         "four-week-no-hits": "Four-week average", "planner": "Planner (the verdict)",
         "planner-hits": "Planner, hits allowed"}
SHIPPED, SECOND, HYBRID = "Shipped model", "Second model", "Hybrid model"
PAIR = (0, 3)                               # the first two's colours


def number(label, form="%.2f", **kw):
    return st.column_config.NumberColumn(label, format=form, **kw)


def bins(got):
    """What `charts.calibration` draws for one model."""
    return [{"x": b["proj"], "y": b["actual"],
             "hover": f"<b>Projected {b['lo']} to {b['hi']}</b><br>{b['proj']:.2f} projected"
                      f"<br>{b['actual']:.2f} scored<br>{b['n']:,} player-gameweeks"}
            for b in got["calibration"]]


def weeks_of(got):
    return [f"GW{w['gw']}" for w in got["weeks"]]


# ------------------------------------------------------------- the forecasts
def accuracy():
    with st.spinner("Replaying this season…"):
        got = data.backtest()
    first, last = got["weeks"][0]["gw"], got["weeks"][-1]["gw"]
    st.caption(f"GW{first} to GW{last}, {got['n']:,} player-gameweeks. Each projection uses "
               "only what was known before that deadline.")
    m, c = got["models"]["projection"], got["captaincy"]
    tiles = st.container(horizontal=True)
    tiles.metric("Average error", f"{m['mae']:.2f}",
                 help="Points between projection and result (MAE). Lower is better.")
    tiles.metric("Rank correlation", f"{m['rho']:.3f}",
                 help="1 puts every player in the right order, 0 is no better than chance.")
    tiles.metric("Among those who played", f"{m['rho_played']:.3f}",
                 help="Rank correlation without the players who did not play.")
    tiles.metric("Captain points", f"{c['points']:.2f}",
                 help="Average for the highest projection each gameweek, before doubling.")
    baselines(got)
    st.divider()
    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Predicted against actual")
        spread(got)
    with right:
        st.subheader("Calibration")
        charts.show(charts.calibration({NAMES["projection"]: bins(got)},
                                       "Projected points", "Points scored"),
                    key="calibration")
        st.caption("Above the dotted line, players scored more than projected. Groups of "
                   "fewer than 20 are left out.")
    st.divider()
    by_week(got)
    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Position bias")
        charts.show(charts.columns(
            [POSITIONS[p["pos"]] for p in got["positions"]],
            [p["actual"] - p["proj"] for p in got["positions"]],
            [f"<b>{POSITIONS[p['pos']]}</b><br>{p['actual'] - p['proj']:+.2f} points"
             f"<br>{p['proj']:.2f} projected, {p['actual']:.2f} scored"
             f"<br>{p['n']:,} player-gameweeks" for p in got["positions"]],
            "Position", "Scored minus projected"), key="bias")
        st.caption("Above zero, the model projects that position too low.")
    with right:
        st.subheader("Captaincy")
        charts.show(charts.lines(weeks_of(got), {
            "Model's captain": [w["cap"] for w in got["weeks"]],
            "Average player": [w["field"] for w in got["weeks"]]},
            "Gameweek", "Points"), key="captains")
        st.caption(f"The captain averaged {c['uplift']:+.2f} points against the average "
                   f"player and beat {c['percentile']:.0f}% of players. He is picked from "
                   "everyone, not only your squad.")
    with st.expander("Gameweek by gameweek"):
        parts.section(lambda: week_table(got))


def baselines(got):
    st.subheader("Against simple baselines")
    left, right = st.columns([3, 2], gap="large")
    with left:
        score_table({NAMES[k]: m for k, m in got["models"].items()})
        st.caption("The baselines are a player's mean over his last three gameweeks, and "
                   "his points per game this season.")
    with right:
        charts.show(charts.intervals(
            [(f"vs {NAMES[k]}", v["diff"], v["lo"], v["hi"])
             for k, v in got["versus"].items()],
            "Difference in average error"), key="baselines")
        st.caption("Below zero, the projection is more accurate. An interval that crosses "
                   "zero could be chance.")


def score_table(models):
    st.dataframe([{"Model": name, **m} for name, m in models.items()],
                 hide_index=True, column_config={
                     "rmse": number("RMSE", help="Like the average error, but large "
                                                 "misses count for more. Lower is better."),
                     "mae": number("Average error", help="MAE. Lower is better."),
                     "rho": number("Rank correlation", "%.3f", help="Higher is better."),
                     "rho_played": number("Rank, played only", "%.3f")})


def spread(got):
    cal = got["calibration"]
    share = [[b["spread"][k] / b["n"] for b in cal] for k in range(len(SCORED))]
    order = range(len(SCORED) - 1, -1, -1)              # the highest scores on top
    names = [f"{b['lo']} to {b['hi']}" for b in cal]
    charts.show(charts.heatmap(
        [SCORED[k] for k in order], names, [share[k] for k in order],
        [[f"{v:.0%}" for v in share[k]] for k in order],
        [[f"<b>Projected {n}</b><br>{share[k][i]:.1%} scored {SCORED[k]}<br>"
          f"{b['spread'][k]:,} of {b['n']:,} player-gameweeks"
          for i, (n, b) in enumerate(zip(names, cal))] for k in order],
        "Share of column", x="Projected points", y="Points scored", ticks=".0%"),
        key="spread")
    st.caption("Each column adds up to 100%. Even good projections often end in 1 or 2 "
               "points, because single gameweeks are mostly luck.")


def by_week(got):
    st.subheader("Error by gameweek")
    kind = st.segmented_control("Measure", ["Average error", "RMSE", "Rank correlation"],
                                default="Average error", required=True, key="measure")
    key = {"Average error": "mae", "RMSE": "rmse", "Rank correlation": "rho"}[kind]
    charts.show(charts.lines(weeks_of(got), {
        label: [w["models"][k][key] for w in got["weeks"]] for k, label in NAMES.items()},
        "Gameweek", kind + (" (points)" if key != "rho" else "")), key="errors")


def week_table(got):
    names = data.player_names()
    st.dataframe([{
        "Gameweek": w["gw"], "Players": w["n"], **w["models"]["projection"],
        "Top 10": w["top10"], "Field": w["field"],
        "Captain": names.get(w["captain"], str(w["captain"])), "Points": w["cap"],
        "Beat": w["cap_pct"]} for w in got["weeks"]],
        hide_index=True, height="content", column_config={
            "Gameweek": st.column_config.NumberColumn("GW"),
            "rmse": number("RMSE"), "mae": number("Error", help="Average error"),
            "rho": number("Rank", "%.3f", help="Rank correlation"),
            "rho_played": number("Rank, played", "%.3f"),
            "Top 10": number("Top 10", help="Average points of the ten highest projections"),
            "Field": number("Average"), "Points": number("Points", "%d", help="The captain's points"),
            "Beat": number("Beat", "%.0f%%", help="Share of players the captain outscored")})


# ------------------------------------------------------------- the decisions
def begin():
    """Button callback, so what is drawn next already sees the new job."""
    opt = jobs.COMMANDS["replay"].options[0]
    try:
        st.session_state["replay-job"] = jobs.start(
            "replay", {opt.key: st.session_state["replay-mode"]})["id"]
        st.session_state["replay-begun"] = True
    except (jobs.Busy, ValueError, OSError) as e:
        st.session_state["replay-refused"] = str(e)


def run():
    if st.session_state.pop("replay-begun", False):
        st.rerun()                          # the whole page, to start `watch`
    opt = jobs.COMMANDS["replay"].options[0]
    with st.container(horizontal=True, vertical_alignment="bottom"):
        st.selectbox(opt.label, [n for n, _ in opt.choices], key="replay-mode",
                     width=320, help="The first two take under a minute. The planner takes "
                     "a few minutes, and comparing every policy takes longest.")
        st.button("Run replay", icon=":material/play_arrow:", key="run-replay",
                  on_click=begin, disabled=jobs.current() is not None)
    refused = st.session_state.pop("replay-refused", None)
    if refused:
        st.error(f"Not started. {refused}", icon=":material/block:")
    job = jobs.get(st.session_state.get("replay-job") or "")
    if job and job["state"] not in ("running", "done"):
        st.warning(f"The last replay did not finish ({job['state']}). Its output is on the "
                   "Tasks page.", icon=":material/error:")


def title(got):
    when = f"{datetime.fromisoformat(got['created']):%d %b %Y, %H:%M}"
    if got["kind"] == "policies":
        kind = f"{len(got['policies'])} transfer rules"
    else:
        kind = "Squad held" if got["settings"].get("no_transfers") else "Model against last-3"
    return f"{kind} · {when}"


def decisions():
    st.caption("What the tool would have told you in past seasons, scored in FPL points with "
               "real prices, budgets and autosubs. No chips are played.")
    run()
    saved = data.replays()
    if not saved:
        st.info("No replay has been saved yet. Run one above.",
                icon=":material/hourglass_empty:")
        return
    newest = next(iter(saved))
    if st.session_state.get("newest-replay") != newest:       # a new one has finished
        st.session_state["newest-replay"] = st.session_state["saved-replay"] = newest
    if st.session_state.get("saved-replay") not in saved:
        st.session_state["saved-replay"] = newest
    got = saved[st.selectbox("Saved replay", list(saved), key="saved-replay", width=320,
                             format_func=lambda n: title(saved[n]))]
    other = {k: v for k, v in got["settings"].items() if k not in ("no_transfers", "policy")}
    if other:
        st.caption("Settings changed from the usual: "
                   + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in other.items()))
    (policies if got["kind"] == "policies" else against_last3)(got)


def held_out(season):
    if season:
        st.caption(f"{season} is held out: settings are no longer tuned on it, so it is the "
                   "fairest test. The current settings were chosen before that began.")


def against_last3(got):
    t = got["total"]
    diff, lo, hi, p = t["versus"]
    tiles = st.container(horizontal=True)
    tiles.metric("Model", f"{t['model']:.2f}", help="Points per gameweek")
    tiles.metric("Last-3 averages", f"{t['last3']:.2f}",
                 help="The same rules, choosing by each player's last three gameweeks")
    tiles.metric("Difference", f"{diff:+.2f}",
                 help=f"95% interval {lo:+.2f} to {hi:+.2f}. The model was ahead in "
                      f"{p:.1%} of resamples.")
    tiles.metric("Best possible", f"{t['oracle']:.2f}",
                 help="The best XI in hindsight from every player, ignoring budget")
    st.caption(f"Points per gameweek over {t['n']} gameweeks. Transfers here follow the "
               "one-week rule, not the planner that gives the verdict.")
    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Model minus last-3 averages")
        rows = [(r["season"] + (" (held out)" if r["season"] == got["holdout"] else ""),
                 *r["versus"][:3]) for r in got["seasons"]]
        charts.show(charts.intervals(rows + [("All seasons", diff, lo, hi)],
                                     "Points per gameweek"), key="replay-ci")
        st.caption("Above zero, the model is better. An interval that crosses zero could be "
                   "chance. The true uncertainty is a little wider, because each season is "
                   "one chain of squads.")
    with right:
        st.subheader("Running lead over a season")
        seasons = [r["season"] for r in got["seasons"]]
        if st.session_state.get("replay-season") not in seasons:
            st.session_state["replay-season"] = seasons[-1]
        season = st.segmented_control("Season", seasons, required=True, key="replay-season")
        weeks, lead, total = [w for w in got["weeks"] if w["season"] == season], [], 0
        for w in weeks:
            total += w["model"] - w["last3"]
            lead.append(total)
        charts.show(charts.lines([f"GW{w['gw']}" for w in weeks], {"Lead": lead},
                                 "Gameweek", "Points ahead of last-3"), key="replay-lead")
    st.dataframe([{"Season": r["season"], "Gameweeks": r["n"], "Model": r["model"],
                   "Last-3": r["last3"], "Best": r["oracle"], "Field": r["field"],
                   "Captain": r["cap"], "Moves": r["moves"], "Subs": r["subs"]}
                  for r in got["seasons"] + [{"season": "All", **t}]],
                 hide_index=True, column_config={
                     "Model": number("Model"), "Last-3": number("Last-3 averages"),
                     "Best": number("Best possible"),
                     "Field": number("Average players", help="Eleven average players"),
                     "Captain": number("Captain points"), "Moves": number("Transfers"),
                     "Subs": number("Autosubs")})
    held_out(got["holdout"])


def policies(got):
    name = lambda n: RULES.get(n, n)                              # noqa: E731
    base, holdout = got["base"], got["holdout"]
    rows = sorted(got["policies"], key=lambda r: -r["all"])
    sets = {"All gameweeks": "all"}
    if holdout and any("hold" in r["versus"] and "tune" in r["versus"] for r in rows):
        sets |= {"Tuning seasons": "tune", f"{holdout} (held out)": "hold"}
    st.subheader(f"Transfer rules against “{name(base)}”")
    if len(rows) > 1:
        if st.session_state.get("rule-set") not in sets:
            st.session_state["rule-set"] = "All gameweeks"
        part = sets[st.segmented_control("Gameweeks", list(sets), required=True,
                                         key="rule-set")]
        charts.show(charts.intervals([(name(r["name"]), *r["versus"][part][:3])
                                      for r in rows if part in r["versus"]],
                                     "Points per gameweek, after hits"), key="rules-ci")
        st.caption("Above zero, the rule beats the baseline. An interval that crosses zero "
                   "could be chance.")
    st.dataframe([{"Rule": name(r["name"]) + (" (baseline)" if r["name"] == base else ""),
                   "All": r["all"], "Tuning": r["tune"], "Held out": r["hold"],
                   "Moves": r["moves"], "Hits": r["hits"]} for r in rows],
                 hide_index=True, column_config={
                     "All": number("All gameweeks"), "Tuning": number("Tuning seasons"),
                     "Held out": number("Held out"), "Moves": number("Transfers"),
                     "Hits": number("Hits taken")})
    st.caption(f"Points per gameweek after hits, over {got['gameweeks']} gameweeks. Each is "
               f"the mean of {got['squads']} squads started at different times.")
    held_out(holdout)


# ------------------------------------------- the models that give no advice
def against_shipped(got, name, slots, key):
    """One other model's season beside the shipped model's."""
    shipped, (other, versus) = data.backtest(), got
    better = versus["diff"] < 0
    clear = versus["lo"] > 0 or versus["hi"] < 0
    st.markdown(f"Its average error is **{abs(versus['diff']):.2f} points "
                f"{'smaller' if better else 'larger'}** than the shipped model's "
                f"(95% interval {versus['lo']:+.2f} to {versus['hi']:+.2f}, "
                f"{'clear' if clear else 'could be chance'}), over the same "
                f"{versus['n']:,} player-gameweeks.")
    score_table({SHIPPED: shipped["models"]["projection"],
                 name: other["models"]["projection"]})
    st.caption("Average error favours a model that projects low, because most players score "
               "little. RMSE does not, so it is the fairer of the two.")
    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Average error by gameweek")
        by_gw = {w["gw"]: w["models"]["projection"]["mae"] for w in other["weeks"]}
        charts.show(charts.lines(weeks_of(shipped), {
            SHIPPED: [w["models"]["projection"]["mae"] for w in shipped["weeks"]],
            name: [by_gw.get(w["gw"]) for w in shipped["weeks"]]},
            "Gameweek", "Average error (points)", slots=slots), key=f"{key}-errors")
    with right:
        st.subheader("Calibration")
        charts.show(charts.calibration({SHIPPED: bins(shipped), name: bins(other)},
                                       "Projected points", "Points scored", slots=slots),
                    key=f"{key}-calibration")
    a, b = shipped["captaincy"]["points"], other["captaincy"]["points"]
    st.caption(f"Captains averaged {a:.2f} points for the shipped model and {b:.2f} for the "
               f"{name.lower()}, from only {len(shipped['weeks'])} picks each. That is too "
               "few to prefer either.")


def second():
    st.warning("Not the verdict. This is the ds model, a second opinion that is only tested "
               "here. No advice in the dashboard uses it.", icon=":material/science:")
    with st.spinner("Refitting the second model for every gameweek. This takes about "
                    "15 seconds…"):
        got = data.second_model()
    against_shipped(got, SECOND, PAIR, "second")


def hybrid():
    st.warning("On trial, not the verdict. The hybrid averages the shipped model and the "
               "second model, and follows recent minutes. No advice in the dashboard uses "
               "it.", icon=":material/science:")
    st.subheader("Recorded before each deadline")
    recorded(data.trial_record("hybrid"), "hybrid")
    st.divider()
    st.subheader("This season, replayed")
    with st.spinner("Refitting the hybrid for every gameweek. This takes about "
                    "15 seconds…"):
        got = data.hybrid()
    against_shipped(got, HYBRID, (0, 2), "hybrid")


def trees():
    st.warning("On trial, not the verdict. Boosted trees learn from past seasons instead of "
               "following a formula. They forecast better than the hybrid on 2023-24 and "
               "2024-25, but did not provably pick better squads. No advice in the "
               "dashboard uses them.", icon=":material/science:")
    st.subheader("Recorded before each deadline")
    recorded(data.trial_record("trees"), "trees")


def recorded(rows, name):
    if not rows:
        st.info("Nothing to compare yet. Each data rebuild now records both models, and a "
                "gameweek appears here once it has finished.",
                icon=":material/hourglass_empty:")
        return
    st.dataframe([{"GW": r["gw"],
                   **{f"{label}, {who}": r[side][k]
                      for k, label in (("rmse", "RMSE"), ("top10", "Top 10"),
                                       ("best", "Top pick"))
                      for who, side in (("shipped", "shipped"), (name, "trial"))}}
                  for r in rows], hide_index=True, column_config={
                      f"{label}, {who}": number(f"{label}, {who}")
                      for label in ("RMSE", "Top 10") for who in ("shipped", name)})
    lead = sum(r["trial"]["top10"] - r["shipped"]["top10"] for r in rows) / len(rows)
    st.caption(f"What both models really forecast, with the injury news of the day. The "
               f"ten highest projections of the {name} scored {lead:+.2f} points a player "
               f"against the shipped model's, over {len(rows)} "
               f"gameweek{'s' if len(rows) != 1 else ''}. This is the fair test: replays "
               "assume every player was fit.")


SECTIONS = {"Forecasts this season": accuracy, "Decision replays": decisions,
            "Second model (not the verdict)": second,
            "Hybrid model (on trial)": hybrid, "Boosted trees (on trial)": trees}


@st.fragment(parallel=True)
def sections():
    """Only the open tab is worked out, and only this part reruns to do it."""
    for tab, draw in zip(st.tabs(list(SECTIONS), key="section", on_change="rerun"),
                         SECTIONS.values()):
        if tab.open:
            with tab:
                parts.section(draw)


st.title("Model lab")
st.info("Two limits apply to everything here. Past injuries and team news are not recorded, "
        "so every test assumes all players were fit, and scores are higher than you could "
        "have managed. One season is also noisy: trust comparisons between models, not "
        "single numbers.", icon=":material/info:")
parts.watch_job("replay", "Replaying", "A replay")
sections()
