#!/usr/bin/env python3
"""One-page captain + transfer brief for the default FPL entry.

Pulls the default entry id from .fpl.json / $FPL_ENTRY_ID, then prints:
  * the latest published squad with form/xGI/ICT/ownership and the next fixture
  * a captain shortlist (same composite as the watchlist in this skill)
  * injury/doubt flags
  * affordable transfer suggestions that respect the max-3-per-club rule
  * with --plan, a multi-transfer plan using N free transfers

Usage:
  python3 captain_brief.py [--entry ID] [--gw N] [--window 3]
  python3 captain_brief.py --plan --fts 4
Stdlib only. Cached under $TMPDIR/fpl_skill_cache.
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

BASE = "https://fantasy.premierleague.com/api"
CACHE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "fpl_skill_cache")
ES_DIR = os.path.join(CACHE, "es")
UA = "Mozilla/5.0 (compatible; fpl-skill/1.0)"
STAT = {"xG": "expected_goals", "ict": "ict_index", "bps": "bps",
        "minutes": "minutes", "points": "total_points"}
POS_NAME = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}


def session_headers():
    """Auth headers from env or the nearest .fpl-session.json (OAuth bearer and/or cookie)."""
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


def fetch(path, soft=False, auth=False):
    headers = {"User-Agent": UA}
    if auth:
        headers.update(session_headers())
    os.makedirs(CACHE, exist_ok=True)
    key = "".join(c if c.isalnum() else "_" for c in path)[:180]
    fp = os.path.join(CACHE, key + ".json")
    if not auth and os.path.exists(fp):
        with open(fp) as fh:
            return json.load(fh)
    req = urllib.request.Request(BASE + path, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if soft and exc.code in (403, 404):
            return None
        raise
    if not auth:
        with open(fp, "w") as fh:
            json.dump(data, fh)
    return data


def default_entry():
    env = os.environ.get("FPL_ENTRY_ID")
    if env:
        return str(env).strip()
    d = os.path.abspath(os.getcwd())
    while True:
        fp = os.path.join(d, ".fpl.json")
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
            return None
        d = parent


def fetch_elements(ids):
    os.makedirs(ES_DIR, exist_ok=True)

    def one(pid):
        fp = os.path.join(ES_DIR, f"{pid}.json")
        if os.path.exists(fp):
            return
        try:
            req = urllib.request.Request(f"{BASE}/element-summary/{pid}/",
                                         headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as resp:
                with open(fp, "wb") as fh:
                    fh.write(resp.read())
        except urllib.error.HTTPError:
            pass

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(one, ids))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--entry")
    ap.add_argument("--gw", type=int)
    ap.add_argument("--window", type=int, default=3)
    ap.add_argument("--plan", action="store_true", help="propose multi-transfer moves")
    ap.add_argument("--fts", type=int, default=1, help="free transfers available (with --plan)")
    args = ap.parse_args()

    entry = args.entry or default_entry()
    if not entry:
        raise SystemExit('no entry id: pass --entry, set FPL_ENTRY_ID, or add "entry_id" to .fpl.json')

    boot = fetch("/bootstrap-static/")
    els = {e["id"]: e for e in boot["elements"]}
    total = int(boot["total_players"]) or 1
    team_name = {t["id"]: t["short_name"] for t in boot["teams"]}
    finished = [e["id"] for e in boot["events"] if e["finished"]]
    nxt = (next((e for e in boot["events"] if e.get("is_next")), None)
           or next((e for e in boot["events"] if e.get("is_current")), None))
    target = args.gw or nxt["id"]
    live_squad = fetch(f"/my-team/{entry}/", soft=True, auth=True) if session_headers() else None
    if live_squad:
        tr = live_squad.get("transfers", {})
        picks = {"picks": live_squad.get("picks", []),
                 "entry_history": {"bank": tr.get("bank", 0), "value": tr.get("value", 0)}}
        squad_gw = f"LIVE /my-team (updated {live_squad.get('picks_last_updated', '?')})"
    else:
        order = [e["id"] for e in boot["events"] if e.get("is_current")] + \
                [e["id"] for e in boot["events"] if e["finished"]][::-1]
        squad_gw = picks = None
        for gw in order:
            picks = fetch(f"/entry/{entry}/event/{gw}/picks/", soft=True)
            if picks:
                squad_gw = f"GW{gw} (published)"
                break
    if not picks:
        raise SystemExit(f"no picks for entry {entry}")

    live = {g: {r["id"]: r["stats"]
                for r in fetch(f"/event/{g}/live/")["elements"]}
            for g in finished if g < target}
    fetch_elements(list(els))
    own = {}
    for pid in els:
        try:
            with open(os.path.join(ES_DIR, f"{pid}.json")) as fh:
                for r in json.load(fh).get("history", []):
                    own[(pid, r["round"])] = r["selected"]
        except (OSError, ValueError):
            pass
    fixtures = fetch("/fixtures/")
    fdr = {}
    for f in fixtures:
        if f["event"]:
            fdr[(f["team_h"], f["event"])] = f["team_h_difficulty"]
            fdr[(f["team_a"], f["event"])] = f["team_a_difficulty"]

    def G(pid, gw, k):
        s = live.get(gw, {}).get(pid)
        if not s:
            return None
        try:
            return float(s.get(STAT[k]))
        except (TypeError, ValueError):
            return None

    def feats(pid, t):
        gws = [g for g in range(1, t) if G(pid, g, "points") is not None][-args.window:]
        if not gws:
            return None
        f = {}
        for k in STAT:
            vs = [v for v in (G(pid, g, k) for g in gws) if v is not None]
            f["mean_" + k] = sum(vs) / len(vs) if vs else 0.0
        o = [own.get((pid, g)) for g in gws if own.get((pid, g))]
        f["mean_own"] = (sum(o) / len(o)) / total * 100 if o else 0.0
        f["pos"] = els[pid]["element_type"]
        f["fdr"] = fdr.get((els[pid]["team"], t), 3)
        return f

    def fixture(tid, gw=None):
        for f in fixtures:
            if f["event"] != (gw or target):
                continue
            if f["team_h"] == tid:
                return f"{team_name[f['team_a']]}(H)", f["team_h_difficulty"]
            if f["team_a"] == tid:
                return f"{team_name[f['team_h']]}(A)", f["team_a_difficulty"]
        return "BLANK", 0

    # features + z-scores over regular starters (all positions)
    F = {}
    for pid in els:
        f = feats(pid, target)
        if f:
            F[pid] = f
    base = [pid for pid in F if els[pid]["status"] == "a" and F[pid]["mean_minutes"] >= 60]

    def stat(vals):
        m = sum(vals) / len(vals)
        return m, (sum((v - m) ** 2 for v in vals) / len(vals)) ** 0.5 or 1.0

    S = {k: stat([F[p][k] for p in base])
         for k in ("mean_xG", "mean_ict", "mean_own", "mean_bps", "fdr")}

    def zval(k, pid):
        m, sd = S[k]
        return (F[pid][k] - m) / sd

    def score(pid):
        if pid not in F:
            return -99.0
        s = zval("mean_ict", pid) + zval("mean_own", pid) - 0.5 * zval("fdr", pid)
        s += zval("mean_xG", pid) if F[pid]["pos"] in (3, 4) else zval("mean_bps", pid)
        return s

    comp = {pid: score(pid) for pid in base if F[pid]["pos"] in (3, 4)}
    pool = [(pid, F[pid]) for pid in base if F[pid]["pos"] in (3, 4)]

    squad = {p["position"]: p for p in picks["picks"]}
    bank = picks["entry_history"]["bank"] / 10
    print(f"Entry {entry}   squad: {squad_gw}   target: GW{target}   bank £{bank:.1f}m")
    if live_squad:
        tr = live_squad.get("transfers", {})
        print(f"  live: transfers made {tr.get('made')}   hit {tr.get('cost')}   "
              f"FT limit {tr.get('limit')}   status {tr.get('status')}")
    print(f"\n{'#':>2} {'player':<16} {'pos':<3} {'team':<4} {'£':>5} {'form':>4} {'xGI':>5} "
          f"{'ICT':>5} {'own':>5} {'score':>6}  {'GW'+str(target):<9} {'st':<2} news")
    for pos_i in range(1, 16):
        p = squad[pos_i]
        e = els[p["element"]]
        o, d = fixture(e["team"])
        tag = " (C)" if p["multiplier"] == 2 else (" (V)" if p["is_vice_captain"] else "")
        c = f"{score(p['element']):+.2f}"
        print(f"{pos_i:>2} {e['web_name']:<16} {POS_NAME[e['element_type']]:<3} {team_name[e['team']]:<4} "
              f"{e['now_cost']/10:>5.1f} {e['form']:>4} {e['expected_goal_involvements']:>5} "
              f"{e['ict_index']:>5} {e['selected_by_percent']:>5} {c:>6}  {o+f' {d}':<9} "
              f"{e['status']:<2} {e['news'] or '-'}{tag}")

    starters = [p["element"] for p in picks["picks"] if p["position"] <= 11]
    ranked = sorted([pid for pid in starters if pid in F], key=lambda pid: -score(pid))
    print("\nCAPTAIN SHORTLIST (starters, by composite):")
    for pid in ranked[:5]:
        e = els[pid]
        print(f"  {e['web_name']:<16} {POS_NAME[e['element_type']]} {team_name[e['team']]:<4} "
              f"score {score(pid):+.2f}  own {e['selected_by_percent']}%  ICT {e['ict_index']}  "
              f"form {e['form']}")
    if ranked:
        print(f"  -> captain {els[ranked[0]]['web_name']}, vice "
              f"{els[ranked[1]]['web_name'] if len(ranked) > 1 else 'TBC'}")

    flagged = [p["element"] for p in picks["picks"] if els[p["element"]]["status"] != "a"]
    print("\nFLAGS:")
    if flagged:
        for pid in flagged:
            e = els[pid]
            print(f"  {e['web_name']:<16} {e['news']} (chance {e['chance_of_playing_next_round']})")
    else:
        print("  none")

    squad_ids = [p["element"] for p in picks["picks"]]
    counts = Counter(els[pid]["team"] for pid in squad_ids)

    if args.plan:
        print(f"\nTRANSFER PLAN (up to {args.fts} free transfers, bank £{bank:.1f}m):")
        cash = bank
        sold, bought, moves = set(), set(), []
        cands = [pid for pid in F if els[pid]["status"] == "a"
                 and F[pid]["mean_minutes"] >= 60 and pid not in set(squad_ids)]
        need = sorted(squad_ids, key=lambda p: (els[p]["status"] == "a", score(p)))
        for out in need:
            if len(moves) >= args.fts or out in sold:
                continue
            oe = els[out]
            if oe["element_type"] == 1:      # don't churn goalkeepers
                continue
            flagged_out = oe["status"] != "a"
            gain = 0.3 if flagged_out else 1.0
            if not flagged_out and float(oe["selected_by_percent"]) >= 30:
                gain = 2.0                   # protect popular/template players
            budget = cash + oe["now_cost"] / 10
            best = None
            for cid in cands:
                if cid in bought or els[cid]["element_type"] != oe["element_type"]:
                    continue
                if els[cid]["now_cost"] / 10 > budget:
                    continue
                if els[cid]["team"] != oe["team"] and counts[els[cid]["team"]] >= 3:
                    continue
                if score(cid) <= score(out) + gain:
                    continue
                if best is None or score(cid) > score(best):
                    best = cid
            if best:
                moves.append((out, best))
                sold.add(out)
                bought.add(best)
                counts[els[out]["team"]] -= 1
                counts[els[best]["team"]] += 1
                cash += els[out]["now_cost"] / 10 - els[best]["now_cost"] / 10
        if not moves:
            print("  no clearly improving move found; rolling your transfers is reasonable")
        else:
            for out, inp in moves:
                oe, ie = els[out], els[inp]
                print(f"  OUT {oe['web_name']:<15} £{oe['now_cost']/10:.1f}m {team_name[oe['team']]:<4}"
                      f" -> IN {ie['web_name']:<15} £{ie['now_cost']/10:.1f}m {team_name[ie['team']]:<4}"
                      f" ({POS_NAME[ie['element_type']]})  score {score(out):+.2f} -> {score(inp):+.2f}")
            print(f"  {len(moves)} move(s) of {args.fts} FT   bank after: £{cash:.1f}m")
    else:
        print("\nTRANSFER IDEAS (respecting max 3 per club):")
        any_idea = False
        for pid in sorted(flagged, key=lambda x: score(x)):
            e = els[pid]
            budget = e["now_cost"] / 10 + bank
            cands = []
            for cid in base:
                ce = els[cid]
                if ce["id"] == pid or ce["id"] in set(squad_ids):
                    continue
                if ce["element_type"] != e["element_type"] or ce["now_cost"] / 10 > budget:
                    continue
                if counts[ce["team"]] >= 3 and ce["team"] != e["team"]:
                    continue
                cands.append((score(cid), cid))
            cands.sort(reverse=True)
            if cands:
                any_idea = True
                opts = ", ".join(f"{els[c]['web_name']} (£{els[c]['now_cost']/10:.1f}m, "
                                 f"own {els[c]['selected_by_percent']}%, score {v:+.2f})"
                                 for v, c in cands[:2])
                print(f"  {e['web_name']} -> {opts}")
        if not any_idea:
            print("  nothing urgent; rolling your transfer is reasonable")

    print("\nTop of the league-wide watchlist for context:")
    for pid in sorted(comp, key=lambda p: -comp[p])[:6]:
        e = els[pid]
        o, d = fixture(e["team"])
        print(f"  {e['web_name']:<16} {POS_NAME[F[pid]['pos']]} {team_name[e['team']]:<4} "
              f"score {comp[pid]:+.2f}  own {F[pid]['mean_own']:.1f}%  {o} FDR{d}")


if __name__ == "__main__":
    main()
