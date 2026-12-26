"""Run the `./weekly` commands, watch them, and look back at old runs."""
from __future__ import annotations

import os
import time
from datetime import datetime

import streamlit as st

import refresh_state as RS
import week as W
from ui import jobs

STATES = {"running": "Running", "done": "Finished", "failed": "Failed",
          "cancelled": "Cancelled", "interrupted": "Interrupted"}


def took(record):
    s = jobs.seconds(record)
    return "unknown" if s is None else f"{s:.0f}s" if s < 60 else f"{s // 60:.0f}m {s % 60:.0f}s"


def when(record):
    return f"{datetime.fromtimestamp(record['started']):%a %d %b, %H:%M:%S}"


def typed(record):
    return " ".join(["./weekly", *record["args"]])


def key(name, opt):
    return f"{name}-{opt.key}"


# ------------------------------------------------------------------- starting
def begin(name):
    """Button callback, so the page below already sees the new job."""
    values = {o.key: st.session_state.get(key(name, o), o.default)
              for o in jobs.COMMANDS[name].options}
    try:
        st.session_state["show"] = jobs.start(name, values)["id"]
    except (jobs.Busy, ValueError, OSError) as e:
        st.session_state["refused"] = str(e)


def option(name, opt):
    k, tip = key(name, opt), opt.help or None
    if isinstance(opt, jobs.Number):
        st.number_input(opt.label, opt.low, opt.high, opt.default, step=1, key=k, help=tip)
    elif isinstance(opt, jobs.Choice):
        st.selectbox(opt.label, [n for n, _ in opt.choices], key=k, help=tip)
    else:
        st.checkbox(opt.label, opt.default, key=k, help=tip)


def command(name, busy):
    cmd = jobs.COMMANDS[name]
    with st.container(border=True):
        text, button = st.columns([3, 1], vertical_alignment="center")
        text.markdown(f"**{cmd.label}**")
        text.caption(cmd.help)
        button.button("Run", key=f"run-{name}", on_click=begin, args=(name,),
                      disabled=busy, width="stretch",
                      help=" ".join(["./weekly", *cmd.args]))
        if cmd.options:
            with st.expander("Options"):
                for opt in cmd.options:
                    option(name, opt)


def refresh_team(busy):
    """FPL only answers a logged-in browser: the extension's, or this by hand."""
    with st.container(border=True):
        st.markdown("**Refresh your team**")
        st.caption("With the Chrome extension installed, visiting the FPL site does this "
                   "for you. docs/usage.md explains the setup. By hand:")
        st.markdown(
            "1. Open [fantasy.premierleague.com](https://fantasy.premierleague.com) "
            "and log in.\n"
            "2. Open the browser console, paste this and press Enter. "
            "It downloads `my-team.json`.")
        st.code(RS.SNIPPET.format(entry=RS.ENTRY), language="javascript", wrap_lines=True)
        st.markdown("3. Install the download. This also rebuilds `fpl.db`.")
        st.button("Install", key="run-install", on_click=begin, args=("install",),
                  disabled=busy, type="primary", help="./weekly install")
        found = RS.find_download()
        if found:
            st.caption(f"Found {os.path.basename(found)}, downloaded "
                       f"{W.fmt_delta(time.time() - os.path.getmtime(found))} ago.")
        else:
            st.caption("There was no my-team.json in Downloads when this page loaded.")


# ------------------------------------------------------------------- watching
def outcome(job):
    state = job["state"]
    if state == "running":
        st.info(f"Running for {took(job)}", icon=":material/progress_activity:")
    elif state == "done":
        st.success(f"Finished in {took(job)}", icon=":material/check_circle:")
    elif state == "failed":
        code = job["exit_code"]
        st.error(f"Failed after {took(job)}"
                 + (f" with exit code {code}" if code is not None else "")
                 + ". The output below shows the error.", icon=":material/error:")
    elif state == "cancelled":
        st.warning(f"Cancelled after {took(job)}", icon=":material/cancel:")
    else:
        st.warning("Interrupted: it stopped without finishing, for example because "
                   "the Mac restarted.", icon=":material/power_off:")
    if job["rebuilds"] and state not in ("running", "done"):
        st.caption("If it had started rebuilding, fpl.db is incomplete. "
                   "Run Rebuild data to repair it.")


def panel(shown, running):
    """One job's output. Repeats every second while a job runs."""
    now = jobs.current()
    if running and (now is None or now["id"] != running):
        st.rerun()              # the job ended: redraw the buttons and the history
    job = jobs.get(shown) if shown else None
    if job is None:
        st.info("Nothing has run yet. Pick a command to start.")
        return
    title, stop = st.columns([3, 1], vertical_alignment="center")
    title.markdown(f"**{job['label']}** · {when(job)}")
    title.caption(f"`{typed(job)}`")
    if job["state"] == "running":
        asked = jobs.cancelling(job["id"])
        stop.button("Cancelling…" if asked else "Cancel", key="cancel", disabled=asked,
                    on_click=jobs.cancel, args=(job["id"],), width="stretch")
    outcome(job)
    with st.container(height=520, autoscroll=True):
        st.code(jobs.output(job["id"]) or "No output yet.", language=None)


def past(records):
    st.subheader("History")
    if not records:
        st.caption("Jobs you run appear here.")
        return
    st.dataframe([{"Started": when(r), "Task": r["label"], "Command": typed(r),
                   "Result": STATES[r["state"]], "Took": took(r)} for r in records],
                 hide_index=True)
    st.caption(f"The last {jobs.KEEP} jobs are kept. Output is saved in research/cache/ui/.")


st.title("Tasks")
now, records = jobs.current(), jobs.history()
if now and st.session_state.get("seen") != now["id"]:       # started here or in another tab
    st.session_state["seen"] = st.session_state["show"] = now["id"]
labels = {r["id"]: f"{r['label']} · {when(r)}" for r in records}
if st.session_state.get("show") not in labels:
    st.session_state.pop("show", None)

left, right = st.columns([2, 3], gap="large")
with left:
    for tab, group in zip(st.tabs(jobs.GROUPS), jobs.GROUPS):
        with tab:
            if group == jobs.DATA:
                refresh_team(bool(now))
            for name, cmd in jobs.COMMANDS.items():
                if cmd.group == group and cmd.button and name != "install":
                    command(name, bool(now))
with right:
    refused = st.session_state.pop("refused", None)
    if refused:
        st.error(f"Not started. {refused}", icon=":material/block:")
    if records:
        st.selectbox("Show the output of", list(labels), format_func=labels.get, key="show")
    st.fragment(panel, run_every=1 if now else None)(
        st.session_state.get("show"), now["id"] if now else None)

past(records)
