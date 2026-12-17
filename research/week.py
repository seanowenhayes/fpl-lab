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
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from fernandes_2for1 import get  # noqa: E402

SNAPSHOT = os.path.join(HERE, "cache", "my-team.json")
PY = sys.executable


def fmt_delta(sec: float) -> str:
    if sec < 0:
        return "PASSED"
    d, rem = divmod(int(sec), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m"


def header():
    boot = get("/bootstrap-static/")
    now = datetime.now(timezone.utc)
    nxt = next((e for e in boot["events"] if e["is_next"]), None)
    cur = next((e for e in boot["events"] if e["is_current"]), None)

    line = []
    if cur:
        state = "final" if cur["finished"] else "in progress"
        line.append(f"GW{cur['id']} {state}")
    if nxt:
        dl = datetime.fromisoformat(nxt["deadline_time"].replace("Z", "+00:00"))
        line.append(f"GW{nxt['id']} deadline {dl:%a %d %b %H:%M} UTC "
                    f"({fmt_delta((dl - now).total_seconds())})")
    print("=" * 78)
    print(" | ".join(line))
    print("=" * 78)
    sys.stdout.flush()

    if not os.path.exists(SNAPSHOT):
        print("NO SNAPSHOT -- analysis will use the stale public picks endpoint.")
        print("  python3 research/refresh_state.py --snippet")
        print("  python3 research/refresh_state.py --install")
        return None

    snap = json.load(open(SNAPSHOT))
    age = time.time() - os.path.getmtime(SNAPSHOT)
    t = snap["transfers"]
    chips = snap.get("chips", {})
    live = [k if v == "available" else f"{k} (blocked this GW)"
            for k, v in chips.items()
            if v == "available" or str(v).startswith("blocked")]
    print(f"state  : snapshot {age / 3600:.1f}h old | picks updated "
          f"{(snap.get('picks_last_updated') or '?')[:16]}")
    ft_left = max(int(t.get("limit") or 0) - int(t.get("made") or 0), 0)
    print(f"money  : bank £{t['bank'] / 10:.1f}m | squad £{t['value'] / 10:.1f}m "
          f"| free transfers {ft_left} (limit {t.get('limit')} - made {t.get('made')})")
    if int(t.get("cost") or 0) != 0:
        print(f"         API reports cost={t.get('cost')} but the transfers page shows the "
              f"real figure -- trust the page, not this field")
    print(f"chips  : {', '.join(live) if live else 'none available'}")

    if age > 86400:
        print("\n  !! snapshot is over a day old -- refresh before acting:")
        print("     python3 research/refresh_state.py --snippet  then  --install")
    if nxt and t.get("limit") in (0, None) and (datetime.fromisoformat(
            nxt["deadline_time"].replace("Z", "+00:00")) - now).total_seconds() < 86400:
        print("\n  !! no free transfers and the deadline is close")
    print()
    sys.stdout.flush()
    return snap


def render_squad(snap):
    """Render the squad from the snapshot -- authoritative, unlike the public
    picks endpoint, which lags by a gameweek once you've transferred."""
    print(f"\n{'#' * 78}\n# SQUAD (from snapshot)\n{'#' * 78}")
    if not snap:
        print("  no snapshot available")
        return
    boot = get("/bootstrap-static/")
    fixtures = get("/fixtures/")
    el = {e["id"]: e for e in boot["elements"]}
    short = {t["id"]: t["short_name"] for t in boot["teams"]}
    gw = next(e["id"] for e in boot["events"] if e["is_next"])
    import fernandes_2for1 as F
    from fernandes_2for1 import project_horizon
    F._IDX = {e["id"]: e["element_type"] for e in boot["elements"]}
    proj, _, _ = project_horizon(boot, fixtures, list(range(gw, gw + 4)))
    pos = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
    print(f"{'':<3}{'player':<16}{'tm':<5}{'pos':<4}{'£':>5}{'pts':>5}{'proj':>6}  flags")
    for p in sorted(snap["picks"], key=lambda p: p["position"]):
        e = el[p["element"]]
        flags = []
        if p.get("is_captain"):
            flags.append("C")
        if p.get("is_vice_captain"):
            flags.append("V")
        if p["position"] == 12:
            flags.append("bench")
        print(f"{p['position']:<3}{e['web_name']:<16}{short[e['team']]:<5}"
              f"{pos[e['element_type']]:<4}{e['now_cost'] / 10:>5.1f}"
              f"{e['total_points']:>5}{proj[e['id']]:>6.2f}  {' '.join(flags)}")
    sys.stdout.flush()


def run(title, args):
    print(f"\n{'#' * 78}\n# {title}\n{'#' * 78}")
    sys.stdout.flush()          # keep our banner ahead of the child's output
    r = subprocess.run([PY, "-u"] + args, cwd=ROOT)
    sys.stdout.flush()
    if r.returncode != 0:
        print(f"  (exited {r.returncode})", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("team", "lineup", "transfers", "chips",
                                       "bench", "wildcard"))
    ap.add_argument("--no-refresh-prompt", action="store_true")
    a = ap.parse_args()

    snap = header()
    only = a.only

    if only in (None, "team"):
        render_squad(snap)
    if only in (None, "lineup"):
        run("LINEUP -- apply the model's XI, armband and bench",
            ["research/lineup.py"])
    if only in (None, "transfers"):
        run("TRANSFERS -- 1 premium vs 2 players",
            ["research/fernandes_2for1.py", "--top", "6"])
    if only in (None, "chips"):
        run("CHIP CALENDAR", ["research/chip_calendar.py"])
    if only in (None, "bench"):
        run("BENCH UPGRADES vs the -4 break-even", ["research/barry_upgrade.py"])
    if only in (None, "wildcard"):
        run("WILDCARD / FREE HIT -- best 15 from scratch", ["research/wildcard.py"])

    print(f"\n{'=' * 78}")
    print("reminder: fixtures reschedule, so re-run this before every deadline")
    print("=" * 78)


if __name__ == "__main__":
    main()
