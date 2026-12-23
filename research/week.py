#!/usr/bin/env python3
"""One command a week: update state, then analyse the squad.

    python3 research/week.py

Prints a header (deadline, snapshot age, free transfers, chips), then runs the
analysis scripts in order. It refuses to be quietly wrong: if the snapshot is
stale it says so, and if a chip expires inside the window it flags it.

Refresh the account state first:
    python3 research/refresh_state.py --snippet
    python3 research/refresh_state.py --install

Options:
    --no-refresh-prompt   skip the reminder when the snapshot is stale
    --only team|lineup|transfers|chips|bench|wildcard
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import chips as C  # noqa: E402
import refresh_state as RS  # noqa: E402
from projection import get  # noqa: E402

PY = sys.executable
POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}


def fmt_delta(sec: float) -> str:
    if sec < 0:
        return "PASSED"
    d, rem = divmod(int(sec), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m"


def gameweek_status(boot, now=None):
    """Where the season is: current and next gameweek, and time to the deadline."""
    now = now or datetime.now(timezone.utc)
    nxt = next((e for e in boot["events"] if e["is_next"]), None)
    cur = next((e for e in boot["events"] if e["is_current"]), None)
    deadline = (datetime.fromisoformat(nxt["deadline_time"].replace("Z", "+00:00"))
                if nxt else None)
    return {"current": cur, "next": nxt, "deadline": deadline,
            "seconds_left": (deadline - now).total_seconds() if nxt else None}


def held_chips(snap, boot, gw):
    """{chip: status} for the unplayed chips of the set covering ``gw``."""
    return {k: v for k, v in C.in_gameweek(snap.get("chips"), boot["chips"], gw).items()
            if C.held(v)}


def header():
    boot = get("/bootstrap-static/")
    gws = gameweek_status(boot)
    cur, nxt = gws["current"], gws["next"]

    line = []
    if cur:
        state = "final" if cur["finished"] else "in progress"
        line.append(f"GW{cur['id']} {state}")
    if nxt:
        line.append(f"GW{nxt['id']} deadline {gws['deadline']:%a %d %b %H:%M} UTC "
                    f"({fmt_delta(gws['seconds_left'])})")
    print("=" * 78)
    print(" | ".join(line))
    print("=" * 78)
    sys.stdout.flush()

    st = RS.load_status()
    if st is None:
        print("NO SNAPSHOT -- analysis will use the stale public picks endpoint.")
        print("  python3 research/refresh_state.py --snippet")
        print("  python3 research/refresh_state.py --install")
        return None

    snap, age, ft_left = st["snapshot"], st["age"], st["free_transfers"]
    t = snap["transfers"]
    live = [k if v == "available" else f"{k} (blocked this GW)"
            for k, v in held_chips(snap, boot, nxt["id"] if nxt else 38).items()]
    print(f"state  : snapshot {age / 3600:.1f}h old | picks updated "
          f"{(snap.get('picks_last_updated') or '?')[:16]}")
    print(f"money  : bank £{t['bank'] / 10:.1f}m | squad £{t['value'] / 10:.1f}m "
          f"| free transfers {ft_left} (limit {t.get('limit')} - made {t.get('made')})")
    print(f"chips  : {', '.join(live) if live else 'none available'}")

    if st["stale"]:
        print("\n  !! snapshot is over a day old -- refresh before acting:")
        print("     python3 research/refresh_state.py --snippet  then  --install")
    if nxt and ft_left == 0 and gws["seconds_left"] < 86400:
        print("\n  !! no free transfers and the deadline is close")
    print()
    sys.stdout.flush()
    return snap


def squad_rows(snap, boot, fixtures, horizon=4):
    """Your fifteen in pick order, with the mean projection per gameweek."""
    from projection import project_horizon
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    gw = next(e["id"] for e in boot["events"] if e["is_next"])
    proj, _, _ = project_horizon(boot, fixtures, list(range(gw, gw + horizon)))
    rows = []
    for p in sorted(snap["picks"], key=lambda p: p["position"]):
        e = el[p["element"]]
        rows.append({"position": p["position"], "id": e["id"], "player": e["web_name"],
                     "team": short[e["team"]], "pos": POS[e["element_type"]],
                     "price": e["now_cost"] / 10, "points": e["total_points"],
                     "proj": proj[e["id"]], "captain": bool(p.get("is_captain")),
                     "vice": bool(p.get("is_vice_captain"))})
    return rows


def render_squad(snap):
    """Render the squad from the snapshot -- authoritative, unlike the public
    picks endpoint, which lags by a gameweek once you've transferred."""
    print(f"\n{'#' * 78}\n# SQUAD (from snapshot)\n{'#' * 78}")
    if not snap:
        print("  no snapshot available")
        return
    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    print(f"{'':<3}{'player':<16}{'tm':<5}{'pos':<4}{'£':>5}{'pts':>5}{'proj':>6}  flags")
    for r in squad_rows(snap, boot, fixtures):
        flags = [name for name, on in (("C", r["captain"]), ("V", r["vice"]),
                                       ("bench", r["position"] == 12)) if on]
        print(f"{r['position']:<3}{r['player']:<16}{r['team']:<5}"
              f"{r['pos']:<4}{r['price']:>5.1f}"
              f"{r['points']:>5}{r['proj']:>6.2f}  {' '.join(flags)}")
    sys.stdout.flush()


def run(title, args):
    print(f"\n{'#' * 78}\n# {title}\n{'#' * 78}")
    sys.stdout.flush()          # keep our banner ahead of the child's output
    r = subprocess.run([PY, "-u"] + args, cwd=ROOT,
                       env={**os.environ, "FPL_JOURNAL": "1"})   # record the advice
    sys.stdout.flush()
    if r.returncode != 0:
        print(f"  (exited {r.returncode})", file=sys.stderr)
    return r.returncode == 0


def main():
    """Returns 1 if any section failed, so a caller can tell without reading the output."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("team", "lineup", "transfers", "chips",
                                       "bench", "wildcard"))
    ap.add_argument("--no-refresh-prompt", action="store_true")
    a = ap.parse_args()

    snap = header()
    only, ok = a.only, []

    if only in (None, "team"):
        render_squad(snap)
    if only in (None, "lineup"):
        ok.append(run("LINEUP -- apply the model's XI, armband and bench",
                      ["research/lineup.py"]))
    if only in (None, "transfers"):
        ok.append(run("TRANSFERS -- the verdict", ["research/planner.py"]))
    if only in (None, "chips"):
        ok.append(run("CHIP CALENDAR", ["research/chip_calendar.py"]))
    if only in (None, "bench"):
        ok.append(run("BENCH UPGRADES vs the -4 break-even", ["research/barry_upgrade.py"]))
    if only in (None, "wildcard"):
        ok.append(run("WILDCARD / FREE HIT -- best 15 from scratch", ["research/wildcard.py"]))

    print(f"\n{'=' * 78}")
    print("reminder: fixtures reschedule, so re-run this before every deadline")
    print("=" * 78)
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
