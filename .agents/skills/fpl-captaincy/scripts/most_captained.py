#!/usr/bin/env python3
"""Report the most-captained FPL player and, for an unpublished gameweek, a
captaincy proxy based on ownership of high-ceiling attackers.

Usage: python3 most_captained.py
Stdlib only. Cached for 5 minutes in $TMPDIR/fpl_skill_cache.
"""
from __future__ import annotations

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
    boot = fetch("/bootstrap-static/")
    els = {e["id"]: e for e in boot["elements"]}
    pos = {t["id"]: t["singular_name_short"] for t in boot["element_types"]}
    team = {t["id"]: t["short_name"] for t in boot["teams"]}
    cur = next((e for e in boot["events"] if e.get("is_current")), None)
    nxt = next((e for e in boot["events"] if e.get("is_next")), None)

    def line(pid):
        e = els.get(pid)
        if not e:
            return "?"
        return (f"{e['web_name']} ({pos[e['element_type']]}, {team[e['team']]}, "
                f"£{e['now_cost'] / 10:.1f}m, own {e['selected_by_percent']}%)")

    if cur:
        print(f"Most recent GW: {cur['name']} (finished={cur['finished']})")
        for key, lbl in [("most_captained", "Most captained"),
                         ("most_vice_captained", "Most vice-captained"),
                         ("most_selected", "Most selected"),
                         ("most_transferred_in", "Most transferred in"),
                         ("top_element", "Top scorer")]:
            val = cur.get(key)
            print(f"  {lbl:<22}: {line(val) if val else 'not published yet'}")

    if nxt:
        print(f"\nUpcoming GW: {nxt['name']} (deadline {nxt['deadline_time']})")
        if nxt.get("most_captained"):
            print("  official most captained:", line(nxt["most_captained"]))
        else:
            print("  official most captained is not published until the GW is finished")
            print("  captaincy proxy: top-owned attacking players")
            atk = [e for e in boot["elements"]
                   if e["element_type"] in (3, 4) and e["status"] == "a"]
            atk.sort(key=lambda e: -float(e["selected_by_percent"]))
            for e in atk[:10]:
                print(f"    {e['web_name']:<16} {pos[e['element_type']]} "
                      f"{team[e['team']]:<4} £{e['now_cost'] / 10:>4.1f}m  "
                      f"own {e['selected_by_percent']:>5}%  form {e['form']:>4}")


if __name__ == "__main__":
    main()
