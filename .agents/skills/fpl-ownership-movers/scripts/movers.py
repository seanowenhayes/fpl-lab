#!/usr/bin/env python3
"""FPL ownership and price movers.

Views:
  * live net transfers for the current/next gameweek (bootstrap-static)
  * ownership change during the last finished gameweek (element-summary history)
  * this gameweek's price risers and fallers

Usage:
  python3 movers.py [--top 15] [--gw N] [--no-history]

Stdlib only. Cached for 5 minutes in $TMPDIR/fpl_skill_cache.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "https://fantasy.premierleague.com/api"
CACHE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "fpl_skill_cache")
TTL = 300
UA = "Mozilla/5.0 (compatible; fpl-skill/1.0)"


def fetch(path, ttl=TTL):
    os.makedirs(CACHE, exist_ok=True)
    key = "".join(c if c.isalnum() else "_" for c in path)[:180]
    fp = os.path.join(CACHE, key + ".json")
    if os.path.exists(fp) and time.time() - os.path.getmtime(fp) < ttl:
        with open(fp) as fh:
            return json.load(fh)
    req = urllib.request.Request(BASE + path, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code} fetching {BASE + path}", file=sys.stderr)
        sys.exit(1)
    with open(fp, "w") as fh:
        json.dump(data, fh)
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--gw", type=int, default=None)
    ap.add_argument("--no-history", action="store_true")
    args = ap.parse_args()

    boot = fetch("/bootstrap-static/")
    total = int(boot["total_players"]) or 1
    els = boot["elements"]
    by_id = {e["id"]: e for e in els}
    pos = {t["id"]: t["singular_name_short"] for t in boot["element_types"]}
    team = {t["id"]: t["short_name"] for t in boot["teams"]}
    cur = next((e for e in boot["events"] if e.get("is_current")), None)
    nxt = next((e for e in boot["events"] if e.get("is_next")), None)
    ev = nxt or cur

    live = sorted(els, key=lambda e: -(e["transfers_in_event"] - e["transfers_out_event"]))
    if ev:
        print(f"Live transfers for {ev['name']} "
              f"(accumulating until {ev['deadline_time']})")
    print(f"\nTop {args.top} net transfers IN this GW:")
    for e in live[:args.top]:
        net = e["transfers_in_event"] - e["transfers_out_event"]
        print(f"  {e['web_name']:<16} {pos[e['element_type']]} {team[e['team']]:<4} "
              f"in {e['transfers_in_event']:>9,}  out {e['transfers_out_event']:>8,}  "
              f"net {net:>+9,}  own {e['selected_by_percent']:>5}%")

    print(f"\nTop {args.top} ownership:")
    for e in sorted(els, key=lambda e: -float(e["selected_by_percent"]))[:args.top]:
        print(f"  {e['web_name']:<16} {pos[e['element_type']]} {team[e['team']]:<4} "
              f"own {e['selected_by_percent']:>5}%  £{e['now_cost'] / 10:>4.1f}m  "
              f"form {e['form']:>4}")

    movers = sorted(els, key=lambda e: -e["cost_change_event"])
    print(f"\nPrice risers this GW:")
    for e in movers[:5]:
        if e["cost_change_event"] > 0:
            print(f"  {e['web_name']:<16} +{e['cost_change_event'] / 10:.1f}m  "
                  f"now £{e['now_cost'] / 10:.1f}m  in {e['transfers_in_event']:,}")
    print(f"\nPrice fallers this GW:")
    for e in movers[-5:][::-1]:
        if e["cost_change_event"] < 0:
            print(f"  {e['web_name']:<16} {e['cost_change_event'] / 10:.1f}m  "
                  f"now £{e['now_cost'] / 10:.1f}m  out {e['transfers_out_event']:,}")

    if args.no_history:
        return
    gw = args.gw
    if gw is None:
        done = [e for e in boot["events"] if e["finished"]]
        gw = done[-1]["id"] if done else None
    if not gw:
        return
    print(f"\nOwnership change during GW{gw} "
          f"(exact 'selected' delta, out of {total:,} managers):")
    top_own = sorted(els, key=lambda e: -float(e["selected_by_percent"]))[:args.top]
    cand = {e["id"] for e in live[:args.top]} | {e["id"] for e in top_own}
    rows = []
    for pid in cand:
        e = by_id[pid]
        hist = fetch(f"/element-summary/{pid}/").get("history", [])
        c = next((r for r in hist if r["round"] == gw), None)
        if not c:
            continue
        p = next((r for r in hist if r["round"] == gw - 1), None)
        delta = c["selected"] - (p["selected"] if p else c["selected"])
        rows.append((delta, e, c))
    rows.sort(key=lambda r: -r[0])
    for delta, e, c in rows:
        pct = 100.0 * c["selected"] / total
        print(f"  {e['web_name']:<16} {pos[e['element_type']]} {team[e['team']]:<4} "
              f"own {pct:5.1f}%  Δ{delta:>+9,}  ({100.0 * delta / total:+.2f}pp)  "
              f"£{c['value'] / 10:.1f}m")


if __name__ == "__main__":
    main()
