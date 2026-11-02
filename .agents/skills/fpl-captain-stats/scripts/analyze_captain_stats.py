#!/usr/bin/env python3
"""Which pre-gameweek stats actually predict next-gameweek FPL points?

Builds a per-player / per-gameweek panel from the public API and reports:
  1. Spearman correlations of pre-GW stats with next-GW points
  2. ceiling analysis: what separates a "haul" (>=10 pts) from the rest
  3. precision@10: does the stat pick the real top-10 scorers?
  4. a captain simulation vs the actual best captain
  5. a watchlist for the upcoming gameweek

Usage:
  python3 analyze_captain_stats.py [--window 3] [--min-minutes 60]
                                   [--positions MID,FWD] [--top 15] [--refresh]

Stdlib only. Everything is cached under $TMPDIR/fpl_skill_cache.
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = "https://fantasy.premierleague.com/api"
CACHE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "fpl_skill_cache")
ES_DIR = os.path.join(CACHE, "es")
UA = "Mozilla/5.0 (compatible; fpl-skill/1.0)"

STAT = {
    "xGI": "expected_goal_involvements", "xG": "expected_goals", "xA": "expected_assists",
    "ict": "ict_index", "threat": "threat", "creativity": "creativity",
    "influence": "influence", "bps": "bps", "minutes": "minutes", "points": "total_points",
}
POS_NAME = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}


def fetch(path, refresh=False):
    os.makedirs(CACHE, exist_ok=True)
    key = "".join(c if c.isalnum() else "_" for c in path)[:180]
    fp = os.path.join(CACHE, key + ".json")
    if os.path.exists(fp) and not refresh:
        with open(fp) as fh:
            return json.load(fh)
    req = urllib.request.Request(BASE + path, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    with open(fp, "w") as fh:
        json.dump(data, fh)
    return data


def fetch_elements(ids, refresh=False):
    os.makedirs(ES_DIR, exist_ok=True)

    def one(pid):
        fp = os.path.join(ES_DIR, f"{pid}.json")
        if os.path.exists(fp) and not refresh:
            return
        req = urllib.request.Request(f"{BASE}/element-summary/{pid}/",
                                     headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                with open(fp, "wb") as fh:
                    fh.write(resp.read())
        except urllib.error.HTTPError:
            pass

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(one, ids))


# ---- stats helpers ---------------------------------------------------------
def rank(x):
    o = sorted(range(len(x)), key=lambda i: x[i])
    r = [0.0] * len(x)
    i = 0
    while i < len(o):
        j = i
        while j + 1 < len(o) and x[o[j + 1]] == x[o[i]]:
            j += 1
        for k in range(i, j + 1):
            r[o[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def pear(x, y):
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sx = sum((a - mx) ** 2 for a in x) ** 0.5
    sy = sum((a - my) ** 2 for a in y) ** 0.5
    if sx == 0 or sy == 0:
        return 0.0
    return sum((a - mx) * (bb - my) for a, bb in zip(x, y)) / (sx * sy)


def spearman(x, y):
    return pear(rank(x), rank(y))


def zscores(vals):
    m = sum(vals) / len(vals)
    sd = (sum((v - m) ** 2 for v in vals) / len(vals)) ** 0.5 or 1.0
    return [(v - m) / sd for v in vals]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window", type=int, default=3)
    ap.add_argument("--min-minutes", type=int, default=60)
    ap.add_argument("--positions", default="MID,FWD")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    want_pos = {k: i for i, k in POS_NAME.items()}
    positions = {want_pos[p.strip().upper()] for p in args.positions.split(",")}

    boot = fetch("/bootstrap-static/", args.refresh)
    els = {e["id"]: e for e in boot["elements"]}
    total = int(boot["total_players"]) or 1
    finished = [e["id"] for e in boot["events"] if e["finished"]]
    nxt = (next((e for e in boot["events"] if e.get("is_next")), None)
           or next((e for e in boot["events"] if e.get("is_current")), None))

    live = {g: {r["id"]: r["stats"]
                for r in fetch(f"/event/{g}/live/", args.refresh)["elements"]}
            for g in finished}
    fetch_elements(list(els), args.refresh)
    own = {}
    for pid in els:
        try:
            with open(os.path.join(ES_DIR, f"{pid}.json")) as fh:
                for r in json.load(fh).get("history", []):
                    own[(pid, r["round"])] = r["selected"]
        except (OSError, ValueError):
            pass
    fdr = {}
    for f in fetch("/fixtures/", args.refresh):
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
        f["last_xG"] = G(pid, gws[-1], "xG")
        o = [own.get((pid, g)) for g in gws if own.get((pid, g))]
        f["mean_own"] = (sum(o) / len(o)) / total * 100 if o else 0.0
        f["pos"] = els[pid]["element_type"]
        f["fdr"] = fdr.get((els[pid]["team"], t), 3)
        return f

    team_name = {t["id"]: t["short_name"] for t in boot["teams"]}

    print(f"finished GWs: {finished}   window: last {args.window}   "
          f"positions: {args.positions}   min prior mins: {args.min_minutes}")

    # 1. correlations
    rows = []
    for t in finished:
        for pid in els:
            f = feats(pid, t)
            if not (f and f["pos"] in positions and f["mean_minutes"] >= args.min_minutes):
                continue
            p = G(pid, t, "points")
            if p is not None:
                rows.append((t, pid, f, p))
    print(f"\nobservations: {len(rows)} player-gameweeks "
          f"({len(finished)} gameweeks, so treat these as indicative, not definitive)\n")
    target_gws = sorted({r[0] for r in rows})
    print("Spearman correlation of pre-GW stat with NEXT-GW points:")
    out = []
    for k in list(rows[0][2].keys()):
        x = [r[2][k] for r in rows]
        y = [r[3] for r in rows]
        per = [spearman([r[2][k] for r in rows if r[0] == t],
                        [r[3] for r in rows if r[0] == t]) for t in target_gws]
        out.append((spearman(x, y), k, per))
    for rho, k, per in sorted(out, key=lambda z: -abs(z[0]))[:12]:
        print(f"  {k:<17} rho={rho:+.3f}   per-GW {['%+.2f' % p for p in per]}")

    # 2. ceiling
    hauls = [r for r in rows if r[3] >= 10]
    rest = [r for r in rows if r[3] < 10]
    if hauls:
        print(f"\nCEILING: hauls (>=10 pts) are {len(hauls)}/{len(rows)} "
              f"({100 * len(hauls) / len(rows):.0f}%). Mean feature, haul vs not:")
        for k in ["mean_xG", "mean_xGI", "mean_ict", "mean_threat", "mean_bps",
                  "mean_points", "mean_own", "fdr"]:
            h = sum(r[2][k] for r in hauls) / len(hauls)
            n = sum(r[2][k] for r in rest) / len(rest)
            print(f"  {k:<15} haul {h:7.2f}   non-haul {n:7.2f}")

    # 3. precision@10
    print("\nPrecision@10: overlap of the feature's top-10 with the real top-10 scorers:")
    for k in ["mean_xG", "mean_xGI", "mean_ict", "mean_threat", "mean_bps",
              "mean_points", "mean_own", "last_xG"]:
        ov = 0
        for t in target_gws:
            sub = [r for r in rows if r[0] == t]
            act = {r[1] for r in sorted(sub, key=lambda r: -r[3])[:10]}
            pred = {r[1] for r in sorted(sub, key=lambda r: -r[2][k])[:10]}
            ov += len(act & pred)
        print(f"  {k:<15} {ov}/{10 * len(target_gws)}")

    # 4. captain simulation
    print(f"\nCAPTAIN SIMULATION (avg pts of the player each rule captains):")
    for lbl, key in [("best mean xG", "mean_xG"), ("best mean xGI", "mean_xGI"),
                     ("best mean ICT", "mean_ict"), ("best mean pts", "mean_points"),
                     ("highest owned", "mean_own")]:
        tot = [max((r for r in rows if r[0] == t), key=lambda r: r[2][key])[3]
               for t in target_gws]
        print(f"  {lbl:<16} {sum(tot) / len(tot):.1f} pts/GW  ({tot})")
    best = [max(r[3] for r in rows if r[0] == t) for t in target_gws]
    print(f"  {'actual best':<16} {sum(best) / len(best):.1f} pts/GW  ({best})")

    # 5. upcoming-GW watchlist
    if nxt:
        t = nxt["id"]
        pool = []
        for pid in els:
            if els[pid]["status"] != "a":
                continue
            f = feats(pid, t)
            if f and f["pos"] in positions and f["mean_minutes"] >= args.min_minutes:
                pool.append((pid, f))
        if pool:
            keys = ["mean_xG", "mean_ict", "mean_own", "fdr", "mean_minutes"]
            z = {k: zscores([f[k] for _, f in pool]) for k in keys}
            for i, (pid, f) in enumerate(pool):
                f["composite"] = z["mean_xG"][i] + z["mean_ict"][i] + z["mean_own"][i] - 0.5 * z["fdr"][i]
            pool.sort(key=lambda pf: -pf[1]["composite"])
            print(f"\nWATCHLIST for {nxt['name']} (composite = z(xG)+z(ICT)+z(own)-0.5*z(FDR), "
                  f"over GW{finished[-args.window] if len(finished) >= args.window else finished[0]}"
                  f"-GW{finished[-1]}):")
            print(f"  {'player':<16} {'pos':<3} {'team':<4} {'xG/gm':>6} {'ICT/gm':>6} "
                  f"{'own%':>5} {'FDR':>3} {'comp':>5}")
            for pid, f in pool[:args.top]:
                e = els[pid]
                print(f"  {e['web_name']:<16} {POS_NAME[f['pos']]:<3} "
                      f"{team_name[e['team']]:<4} "
                      f"{f['mean_xG']:>6.2f} {f['mean_ict']:>6.2f} {f['mean_own']:>5.1f} "
                      f"{f['fdr']:>3} {f['composite']:>+5.2f}")


if __name__ == "__main__":
    main()
