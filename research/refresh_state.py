#!/usr/bin/env python3
"""Refresh the authenticated account snapshot, and install it.

FPL sits behind DataDome: /api/my-team/ returns 403 to curl, Python and any
non-browser client. Only a real logged-in browser can fetch it. So the refresh
is two steps, both of them yours:

  1.  python3 research/refresh_state.py --snippet
      paste the printed JavaScript into the browser console on any
      fantasy.premierleague.com page. It downloads my-team.json.

  2.  python3 research/refresh_state.py --install
      finds the newest my-team.json in ~/Downloads, validates it, and writes
      research/cache/my-team.json in the shape the analysis scripts expect.

Usage:
    python3 research/refresh_state.py --snippet
    python3 research/refresh_state.py --install [PATH]
    python3 research/refresh_state.py --status
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from chips import from_payload  # noqa: E402

SNAPSHOT = os.path.join(HERE, "cache", "my-team.json")
ENTRY = json.load(open(os.path.join(os.path.dirname(HERE), ".fpl.json")))["entry_id"]

STALE_AFTER = 86400          # seconds: older than a day, refresh before trusting it

SNIPPET = """fetch('/api/my-team/{entry}/', {{credentials: 'include'}})
  .then(r => r.json())
  .then(d => {{
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(d)], {{type: 'application/json'}}));
    a.download = 'my-team.json';
    a.click();
  }});"""


def normalise(raw: dict) -> dict:
    """Turn the raw /api/my-team/ payload into the snapshot shape."""
    picks = []
    for p in raw["picks"]:
        picks.append({
            "position": p["position"],
            "element": p["element"],
            "selling_price": p.get("selling_price"),
            "purchase_price": p.get("purchase_price"),
            "is_captain": p.get("is_captain", False),
            "is_vice_captain": p.get("is_vice_captain", False),
        })
    t = raw.get("transfers", {})
    return {
        "_source": "browser fetch of /api/my-team/",
        "_captured": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "picks_last_updated": raw.get("picks_last_updated"),
        "transfers": {k: t.get(k) for k in ("cost", "status", "limit", "made", "bank", "value")},
        "picks": picks,
        "chips": from_payload(raw.get("chips")),
    }


def ft_left(t):
    return max(int(t.get("limit") or 0) - int(t.get("made") or 0), 0)


def validate(snap: dict) -> list[str]:
    problems = []
    if len(snap.get("picks", [])) != 15:
        problems.append(f"expected 15 picks, found {len(snap.get('picks', []))}")
    t = snap.get("transfers") or {}
    for k in ("bank", "value", "limit"):
        if t.get(k) is None:
            problems.append(f"transfers.{k} missing")
    if not snap.get("pick_last_updated") and not snap.get("picks_last_updated"):
        problems.append("picks_last_updated missing")
    if any(p.get("selling_price") is None for p in snap.get("picks", [])):
        problems.append("selling_price missing on some picks")
    return problems


def find_download(path=None):
    if path:
        return path
    cands = glob.glob(os.path.expanduser("~/Downloads/my-team*.json"))
    if not cands:
        return None
    return max(cands, key=os.path.getmtime)


def load_status():
    """The installed snapshot with its age and derived fields, or None.

    Money is in 0.1m, as FPL sends it. ``age`` is in seconds."""
    if not os.path.exists(SNAPSHOT):
        return None
    with open(SNAPSHOT) as fh:
        snap = json.load(fh)
    t = snap["transfers"]
    age = time.time() - os.path.getmtime(SNAPSHOT)
    return {"snapshot": snap, "age": age, "stale": age > STALE_AFTER,
            "bank": t["bank"], "value": t["value"], "free_transfers": ft_left(t),
            "picks_updated": snap.get("picks_last_updated")}


def status():
    st = load_status()
    if st is None:
        print("no snapshot -- run --snippet then --install")
        return 1
    snap, age = st["snapshot"], st["age"]
    t = snap["transfers"]
    print(f"snapshot: {SNAPSHOT}")
    print(f"  file age      : {age / 3600:.1f}h")
    print(f"  captured      : {snap.get('_captured') or 'unknown'}")
    print(f"  picks updated : {snap.get('picks_last_updated') or 'unknown'}")
    print(f"  bank          : £{t['bank'] / 10:.1f}m   squad £{t['value'] / 10:.1f}m")
    print(f"  free transfers: {ft_left(t)} left ({t['limit']} - {t['made']} made)"
          + ("" if ft_left(t) else "   the next transfer costs 4 points"))
    rows = snap.get("chips") or []
    if isinstance(rows, dict):
        rows = [{"name": n, "status": st} for n, st in rows.items()]
    print("  chips         : " + ", ".join(
        f"{c['name']} {c['status']}" + (f" (GW{c['start']}-{c['stop']})" if c.get("stop") else "")
        for c in rows))
    if st["stale"]:
        print("  WARNING: older than a day -- refresh before trusting it")
    return 0


def install(path=None):
    src = find_download(path)
    if not src:
        print("no my-team*.json found in ~/Downloads", file=sys.stderr)
        print("run --snippet first, then save the file from the browser", file=sys.stderr)
        return 1
    raw = json.load(open(src))
    if "picks" not in raw:
        print(f"{src} is not a my-team payload (no 'picks')", file=sys.stderr)
        return 1
    snap = normalise(raw)
    problems = validate(snap)
    if problems:
        print("snapshot failed validation:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(SNAPSHOT), exist_ok=True)
    json.dump(snap, open(SNAPSHOT, "w"), indent=2)
    t = snap["transfers"]
    print(f"installed {src} -> {SNAPSHOT}")
    print(f"  bank £{t['bank'] / 10:.1f}m | FT {ft_left(t)} "
          f"| picks updated {snap['picks_last_updated']}")
    try:
        os.remove(src)
    except OSError:
        pass
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snippet", action="store_true", help="print the browser console snippet")
    ap.add_argument("--install", nargs="?", const="", default=None,
                    help="install the downloaded my-team.json (optionally give a path)")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()

    if a.snippet:
        print("Paste this into the browser console on fantasy.premierleague.com\n"
              "(any page on that domain works -- e.g. the Fixtures page):\n")
        print(SNIPPET.format(entry=ENTRY))
        print("\nIt downloads my-team.json. Then: python3 research/refresh_state.py --install")
        return 0
    if a.install is not None:
        return install(a.install or None)
    return status()


if __name__ == "__main__":
    sys.exit(main())
