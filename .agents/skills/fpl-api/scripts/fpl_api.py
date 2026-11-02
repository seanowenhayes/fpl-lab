#!/usr/bin/env python3
"""Query the official Fantasy Premier League (FPL) public API.

Usage:
    python3 fpl_api.py bootstrap
    python3 fpl_api.py find Haaland
    python3 fpl_api.py player 411
    python3 fpl_api.py player Salah
    python3 fpl_api.py team [ENTRY_ID] [--gw 7]   # ENTRY_ID optional if a default exists
    python3 fpl_api.py fixtures [--gw 7]
    python3 fpl_api.py leagues 1234567
    python3 fpl_api.py live [--gw 7]
    python3 fpl_api.py dreamteam [--gw 7]

Stdlib only. Responses are cached for 5 minutes in $TMPDIR/fpl_skill_cache.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://fantasy.premierleague.com/api"
CACHE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "fpl_skill_cache")
TTL = 300
UA = "Mozilla/5.0 (compatible; fpl-skill/1.0)"


def session_headers():
    """Auth headers from env or the nearest .fpl-session.json.

    Supports the modern FPL OAuth Bearer token (x-api-authorization) and/or a
    legacy Cookie header. Returns {} when nothing is configured.
    """
    cookie = os.environ.get("FPL_COOKIE")
    authz = os.environ.get("FPL_AUTHORIZATION")
    if cookie or authz:
        out = {}
        if cookie:
            out["Cookie"] = cookie.strip()
        if authz:
            out["x-api-authorization"] = authz.strip()
        return out
    d = os.path.abspath(os.getcwd())
    while True:
        fp = os.path.join(d, ".fpl-session.json")
        if os.path.exists(fp):
            try:
                with open(fp) as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                return {}
            out = {}
            if data.get("cookie"):
                out["Cookie"] = str(data["cookie"]).strip()
            if data.get("authorization"):
                out["x-api-authorization"] = str(data["authorization"]).strip()
            return out
        parent = os.path.dirname(d)
        if parent == d:
            return {}
        d = parent


TOKEN_URL = "https://account.premierleague.com/as/token"
CLIENT_ID = "bfcbaf69-aade-4c1b-8f00-c1cb8a193030"


def _session_file():
    d = os.path.abspath(os.getcwd())
    while True:
        fp = os.path.join(d, ".fpl-session.json")
        if os.path.exists(fp):
            return fp
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def token_seconds_left():
    """Seconds until the stored Bearer token expires, or None if unknown."""
    fp = _session_file()
    if not fp:
        return None
    try:
        with open(fp) as fh:
            authz = (json.load(fh).get("authorization") or "").strip()
    except (OSError, ValueError):
        return None
    token = authz.split(" ", 1)[1] if authz.lower().startswith("bearer ") else authz
    try:
        import base64
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return int(json.loads(base64.urlsafe_b64decode(payload)).get("exp", 0)) - int(time.time())
    except (IndexError, ValueError):
        return None


def refresh_session():
    """Best-effort OAuth refresh of .fpl-session.json. Returns seconds left, or None."""
    fp = _session_file()
    if not fp:
        print("no .fpl-session.json found", file=sys.stderr)
        return None
    try:
        with open(fp) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    rt = data.get("refresh_token")
    if not rt:
        print("no refresh_token stored", file=sys.stderr)
        return None
    body = urllib.parse.urlencode({"grant_type": "refresh_token",
                                   "refresh_token": rt, "client_id": CLIENT_ID}).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, headers={
        "User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json", "Origin": "https://fantasy.premierleague.com",
        "Referer": "https://fantasy.premierleague.com/"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as exc:
        print(f"refresh failed: HTTP {exc.code} {exc.read()[:160]!r}", file=sys.stderr)
        return None
    data["authorization"] = "Bearer " + out["access_token"]
    if out.get("refresh_token"):
        data["refresh_token"] = out["refresh_token"]
    with open(fp, "w") as fh:
        json.dump(data, fh, indent=2)
    return token_seconds_left()


def fetch(path: str, ttl: int = TTL, soft: bool = False, auth: bool = False,
          strict: bool = True):
    """GET BASE+path as JSON, cached on disk for ttl seconds (auth is never cached).

    soft=True    -> return None on 403/404 instead of exiting.
    strict=False -> return None on an auth 401/403 instead of exiting, so callers
                    can fall back to the public endpoint.
    """
    headers = {"User-Agent": UA}
    if auth:
        sh = session_headers()
        if not sh:
            print("no session: set FPL_COOKIE/FPL_AUTHORIZATION or add .fpl-session.json",
                  file=sys.stderr)
            sys.exit(1)
        headers.update(sh)
    os.makedirs(CACHE, exist_ok=True)
    key = "".join(c if c.isalnum() else "_" for c in path)[:180]
    fp = os.path.join(CACHE, key + ".json")
    if not auth and os.path.exists(fp) and time.time() - os.path.getmtime(fp) < ttl:
        with open(fp) as fh:
            return json.load(fh)
    req = urllib.request.Request(BASE + path, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if soft and exc.code in (403, 404):
            return None
        if auth and exc.code in (401, 403):
            if not strict:
                return None
            print(f"session expired or invalid (HTTP {exc.code}): re-capture the FPL token",
                  file=sys.stderr)
            sys.exit(2)
        print(f"HTTP {exc.code} fetching {BASE + path}", file=sys.stderr)
        sys.exit(1)
    if not auth:
        with open(fp, "w") as fh:
            json.dump(data, fh)
    return data


def maps(boot):
    return ({t["id"]: t["singular_name_short"] for t in boot["element_types"]},
            {t["id"]: t["short_name"] for t in boot["teams"]})


def label(elem, pos, team):
    return (f"id {elem['id']:>4}  {elem['web_name']:<16} {pos[elem['element_type']]:<3} "
            f"{team[elem['team']]:<4} £{elem['now_cost'] / 10:>4.1f}m  "
            f"own {elem['selected_by_percent']:>5}%  {elem['status']}")


def find_by_name(boot, name):
    q = name.lower()
    hits = [e for e in boot["elements"]
            if q in e["web_name"].lower() or q in e["second_name"].lower()]
    hits.sort(key=lambda e: -float(e["selected_by_percent"]))
    return hits


CONFIG_NAME = ".fpl.json"


def default_entry():
    """Resolve the default entry id from $FPL_ENTRY_ID or .fpl.json (searched upward)."""
    env = os.environ.get("FPL_ENTRY_ID")
    if env:
        return str(env).strip()
    d = os.path.abspath(os.getcwd())
    while True:
        fp = os.path.join(d, CONFIG_NAME)
        if os.path.exists(fp):
            try:
                with open(fp) as fh:
                    val = json.load(fh).get("entry_id")
            except (OSError, ValueError):
                val = None
            if val:
                return str(val).strip()
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def run_bootstrap():
    boot = fetch("/bootstrap-static/")
    cur = next((e for e in boot["events"] if e.get("is_current")), None)
    nxt = next((e for e in boot["events"] if e.get("is_next")), None)
    print(f"total players: {boot['total_players']:,}")
    print(f"current GW: {cur['name'] if cur else '-'}   next GW: {nxt['name'] if nxt else '-'}")
    for e in boot["events"]:
        if e.get("is_current") or e.get("is_next"):
            print(f"  {e['name']}: deadline {e['deadline_time']} finished={e['finished']}")
    print(f"\nplayers: {len(boot['elements'])}   teams: {len(boot['teams'])}")


def run_find(boot, name):
    pos, team = maps(boot)
    hits = find_by_name(boot, name)
    if not hits:
        print(f"no player matching {name!r}", file=sys.stderr)
        sys.exit(1)
    for e in hits[:20]:
        print(label(e, pos, team))


def run_player(boot, ref):
    pos, team = maps(boot)
    if ref.isdigit():
        elem = next((e for e in boot["elements"] if e["id"] == int(ref)), None)
    else:
        hits = find_by_name(boot, ref)
        elem = hits[0] if hits else None
    if not elem:
        print(f"no player matching {ref!r}", file=sys.stderr)
        sys.exit(1)
    print(label(elem, pos, team))
    print(f"form {elem['form']}  ppg {elem['points_per_game']}  total {elem['total_points']}  "
          f"xGI {elem['expected_goal_involvements']}  news: {elem['news'] or '-'}")
    hist = fetch(f"/element-summary/{elem['id']}/").get("history", [])
    if not hist:
        print("no gameweek history yet")
        return
    print(f"\n{'GW':>3} {'pts':>4} {'min':>4} {'value':>7} {'selected':>11} {'in':>9} {'out':>8}")
    for row in hist:
        print(f"{row['round']:>3} {row['total_points']:>4} {row['minutes']:>4} "
              f"{row['value'] / 10:>6.1f}m {row['selected']:>11,} "
              f"{row['transfers_in']:>9,} {row['transfers_out']:>8,}")


def run_team(boot, entry, gw):
    info = fetch(f"/entry/{entry}/")
    pos, team = maps(boot)
    if gw is None:
        cur = next((e for e in boot["events"] if e.get("is_current")), None)
        nxt = next((e for e in boot["events"] if e.get("is_next")), None)
        gw = (cur or nxt)["id"]
    picks = fetch(f"/entry/{entry}/event/{gw}/picks/", soft=True)
    print(f"{info.get('name') or 'unnamed team'} "
          f"({info.get('player_first_name')} {info.get('player_last_name')})")
    print(f"overall rank: {info.get('summary_overall_rank')}  "
          f"points: {info.get('summary_overall_points')}")
    if not picks:
        print(f"picks for GW{gw} not available yet")
        return
    by_id = {e["id"]: e for e in boot["elements"]}
    hist = picks["entry_history"]
    print(f"\nbank £{hist['bank'] / 10:.1f}m  value £{hist['value'] / 10:.1f}m  "
          f"GW points {hist['points']}")
    for p in sorted(picks["picks"], key=lambda p: p["position"]):
        e = by_id[p["element"]]
        mark = ""
        if p["multiplier"] == 2:
            mark = " (C)"
        elif p["multiplier"] == 3:
            mark = " (TC)"
        elif p["is_vice_captain"]:
            mark = " (V)"
        print(f"  {p['position']:>2}. {e['web_name']:<16} {pos[e['element_type']]} "
              f"{team[e['team']]:<4} £{e['now_cost'] / 10:>4.1f}m{mark}")


def run_fixtures(gw):
    fixtures = fetch("/fixtures/", ttl=600)
    teams = {t["id"]: t for t in fetch("/bootstrap-static/")["teams"]}
    if gw is not None:
        fixtures = [f for f in fixtures if f["event"] == gw]
    for f in fixtures:
        h, a = teams[f["team_h"]], teams[f["team_a"]]
        score = (f"{f['team_h_score']}-{f['team_a_score']}"
                 if f["team_h_score"] is not None else "v")
        print(f"GW{f['event']}  {h['short_name']:<4} {score:^5} {a['short_name']:<4}  "
              f"{f['kickoff_time'] or 'TBC'}")


def run_leagues(entry):
    info = fetch(f"/entry/{entry}/")
    for kind in ("classic", "h2h"):
        for lg in info.get("leagues", {}).get(kind, []):
            print(f"{kind:<7} id={lg['id']:<8} {lg['name']}")


def run_live(boot, gw):
    if gw is None:
        ev = (next((e for e in boot["events"] if e.get("is_current")), None)
              or next((e for e in boot["events"] if e.get("is_next")), None))
        gw = ev["id"]
    teams = {t["id"]: t["short_name"] for t in boot["teams"]}
    pos = {t["id"]: t["singular_name_short"] for t in boot["element_types"]}
    data = fetch(f"/event/{gw}/live/", ttl=60)
    by_id = {e["id"]: e for e in boot["elements"]}
    rows = sorted(data["elements"], key=lambda r: -r["stats"]["total_points"])
    print(f"GW{gw} live: top points scorers")
    for r in rows[:20]:
        e = by_id[r["id"]]
        s = r["stats"]
        print(f"  {e['web_name']:<16} {pos[e['element_type']]} {teams[e['team']]:<4} "
              f"pts {s['total_points']:>3}  min {s['minutes']:>3}  bps {s['bps']:>3}")


def run_dreamteam(gw):
    boot = fetch("/bootstrap-static/")
    if gw is None:
        done = [e for e in boot["events"] if e["finished"]]
        gw = done[-1]["id"]
    data = fetch(f"/dream-team/{gw}/")
    teams = {t["id"]: t["short_name"] for t in boot["teams"]}
    pos = {t["id"]: t["singular_name_short"] for t in boot["element_types"]}
    by_id = {e["id"]: e for e in boot["elements"]}
    print(f"GW{gw} dream team")
    for p in data.get("team", []):
        e = by_id.get(p["element"])
        if e:
            print(f"  {p['position']}: {e['web_name']:<16} {pos[e['element_type']]} "
                  f"{teams[e['team']]:<4} pts {p['points']}")


def run_my_team(boot, entry):
    """Authenticated current squad: pending transfers, bank, FT status, chips."""
    data = fetch(f"/my-team/{entry}/", auth=True, strict=False)
    if not data:
        return False
    pos, team = maps(boot)
    by_id = {e["id"]: e for e in boot["elements"]}
    t = data.get("transfers", {})
    print(f"my-team (live) for entry {entry}")
    print(f"  bank £{t.get('bank', 0) / 10:.1f}m   squad value £{t.get('value', 0) / 10:.1f}m   "
          f"transfers made {t.get('made')}   hit {t.get('cost')}   status {t.get('status')}")
    for k, v in sorted(t.items()):
        if k not in ("bank", "value", "made", "cost", "status"):
            print(f"  transfers.{k}: {v}")
    picks = data.get("picks", [])
    print(f"\n{'pos':>3} {'player':<16} {'pos':<3} {'team':<4} {'sell':>6}  flags")
    for p in sorted(picks, key=lambda p: p["position"]):
        e = by_id.get(p["element"])
        if not e:
            continue
        flags = []
        if p.get("is_captain"):
            flags.append("C")
        if p.get("is_vice_captain"):
            flags.append("V")
        if p.get("multiplier", 1) > 1 and not p.get("is_captain"):
            flags.append(f"x{p['multiplier']}")
        sell = (p.get("selling_price") or 0) / 10
        print(f"{p['position']:>3} {e['web_name']:<16} {pos[e['element_type']]:<3} {team[e['team']]:<4} "
              f"{sell:>5.1f}m  {' '.join(flags)}")
    chips = data.get("chips", [])
    if chips:
        print("\nchips: " + ", ".join(
            f"{c.get('name')}={c.get('status_for_entry')}" for c in chips))


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("bootstrap")
    p = sub.add_parser("find"); p.add_argument("name")
    p = sub.add_parser("player"); p.add_argument("ref")
    p = sub.add_parser("team"); p.add_argument("entry", nargs="?"); p.add_argument("--gw", type=int)
    p = sub.add_parser("my-team"); p.add_argument("entry", nargs="?")
    sub.add_parser("refresh")
    p = sub.add_parser("fixtures"); p.add_argument("--gw", type=int)
    p = sub.add_parser("leagues"); p.add_argument("entry")
    p = sub.add_parser("live"); p.add_argument("--gw", type=int)
    p = sub.add_parser("dreamteam"); p.add_argument("--gw", type=int)
    args = ap.parse_args()

    if args.cmd == "bootstrap":
        run_bootstrap()
        return
    if args.cmd == "refresh":
        left = refresh_session()
        print("refresh unavailable - re-capture the token from the browser" if left is None
              else f"refreshed; token valid ~{left // 60} min")
        return
    boot = fetch("/bootstrap-static/")
    if args.cmd == "find":
        run_find(boot, args.name)
    elif args.cmd == "player":
        run_player(boot, args.ref)
    elif args.cmd == "team":
        entry = args.entry or default_entry()
        if not entry:
            ap.error('no entry id: pass one, set FPL_ENTRY_ID, or add "entry_id" to .fpl.json')
        # A stale cookie must not block the public picks endpoint: if the
        # authenticated my-team call fails, fall back to /entry/{id}/event/{gw}/picks/.
        if args.gw is None and session_headers() and run_my_team(boot, entry) is not False:
            pass
        else:
            run_team(boot, entry, args.gw)
    elif args.cmd == "my-team":
        entry = args.entry or default_entry()
        if not entry:
            ap.error('no entry id: pass one, set FPL_ENTRY_ID, or add "entry_id" to .fpl.json')
        run_my_team(boot, entry)
    elif args.cmd == "fixtures":
        run_fixtures(args.gw)
    elif args.cmd == "leagues":
        run_leagues(args.entry)
    elif args.cmd == "live":
        run_live(boot, args.gw)
    elif args.cmd == "dreamteam":
        run_dreamteam(args.gw)


if __name__ == "__main__":
    main()
