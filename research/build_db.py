#!/usr/bin/env python3
"""Build fpl.db -- a SQLite mirror of the FPL data, so you can query it yourself.

    python3 research/build_db.py            # build / refresh
    python3 research/build_db.py --status   # table sizes
    ./sql "SELECT ..."                      # ad-hoc query

Tables
    teams, elements, events, fixtures       snapshots from bootstrap-static + fixtures
    player_gw                               one row per player per finished gameweek
    matches                                 Premier League results + closing odds
    v_squad, v_form, v_fixtures_next        convenience views

Only public endpoints are used, so this needs no login. Account state
(bank, free transfers, your squad) comes from research/cache/my-team.json when
that snapshot exists; refresh it with ./weekly refresh && ./weekly install.

Per-gameweek data comes from /event/{gw}/live/, which returns every player in
one call -- 7 requests instead of 700 element-summary calls.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sqlite3
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
CACHE = os.path.join(HERE, "cache")
SNAPSHOT = os.path.join(CACHE, "my-team.json")
API = "https://fantasy.premierleague.com/api"
UA = "Mozilla/5.0 (compatible; fpl-local/1.0)"

sys.path.insert(0, HERE)
import chips as C  # noqa: E402

ODDS_SEASONS = ["2122", "2223", "2324", "2425", "2526", "2627"]
ODDS_BASE = "https://www.football-data.co.uk/mmz4281"



def gameweek_clubs(rows, sides, now_club):
    """{(element_id, gw): club} for each player-gameweek with a fixture.

    ``rows`` is [(element_id, gw, [fixture_id, ...])] from the live payloads'
    ``explain`` blocks, ``sides`` {fixture_id: (home, away)}, ``now_club``
    {element_id: club today}. The live endpoint names the fixture but not the
    player's side. A player's club is in every one of his fixtures and his
    opponent changes each week, so each candidate side is scored by how often
    it recurs in his other gameweeks, nearer ones counting more (1/distance).
    That follows a January mover across the switch, including a game against
    his future club. Ties go to the club today.
    """
    by_el = {}
    for el, gw, fids in rows:
        opts = [set(sides[f]) for f in fids if f in sides]
        if opts:
            by_el.setdefault(el, []).append((gw, set.intersection(*opts),
                                             set.union(*opts)))
    out = {}
    for el, games in by_el.items():
        for gw, common, _ in games:
            if len(common) == 1:
                out[(el, gw)] = next(iter(common))
                continue
            def support(club):
                return sum(1.0 / abs(g - gw) for g, _, seen in games
                           if g != gw and club in seen)
            out[(el, gw)] = max(sorted(common), key=lambda c: (
                support(c), c == now_club.get(el)))
    return out


def get(path, cache_name=None, ttl=3600):
    """Fetch an API path, caching to ``research/cache/<cache_name>`` for ``ttl``.

    ``ttl`` used to be ignored, so a rebuild replayed whatever was cached on
    first run -- that is how fpl.db ended up three gameweeks behind the live
    season. ``ttl=None`` means cache forever (only for immutable payloads).
    """
    fp = None
    if cache_name:
        os.makedirs(CACHE, exist_ok=True)
        fp = os.path.join(CACHE, cache_name)
        if os.path.exists(fp) and (ttl is None or (time.time() - os.path.getmtime(fp)) < ttl):
            return json.load(open(fp))
    req = urllib.request.Request(API + path, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    if fp:
        json.dump(data, open(fp, "w"))
    return data


def fetch_odds(code):
    """Cached odds CSV. Past seasons never change; the current one is refetched
    once a day, keeping the old file if the download fails."""
    os.makedirs(CACHE, exist_ok=True)
    fp = os.path.join(CACHE, f"{code}_E0.csv")
    have = os.path.exists(fp) and os.path.getsize(fp) >= 1000
    stale = have and code == ODDS_SEASONS[-1] \
        and time.time() - os.path.getmtime(fp) > 86400
    if not have or stale:
        req = urllib.request.Request(f"{ODDS_BASE}/{code}/E0.csv",
                                     headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
        except OSError as exc:
            if not have:
                raise
            print(f"  odds {code}: refresh failed ({exc}); using the cached file",
                  file=sys.stderr)
            return fp
        with open(fp, "wb") as fh:
            fh.write(body)
    return fp


SCHEMA = """
DROP VIEW IF EXISTS v_captain_board;
DROP VIEW IF EXISTS v_captain_top;
DROP VIEW IF EXISTS v_squad;
DROP VIEW IF EXISTS v_form;
DROP VIEW IF EXISTS v_fixtures_next;
DROP TABLE IF EXISTS player_proj;
DROP TABLE IF EXISTS team_fixture_proj;
DROP TABLE IF EXISTS my_chips;
DROP TABLE IF EXISTS my_state;
DROP TABLE IF EXISTS my_squad;
DROP TABLE IF EXISTS player_gw;
DROP TABLE IF EXISTS matches;
DROP TABLE IF EXISTS fixtures;
DROP TABLE IF EXISTS elements;
DROP TABLE IF EXISTS events;
DROP TABLE IF EXISTS teams;

CREATE TABLE teams (
    id INTEGER PRIMARY KEY, name TEXT, short_name TEXT, code INTEGER,
    position INTEGER, played INTEGER, win INTEGER, draw INTEGER, loss INTEGER,
    points INTEGER, form TEXT,
    strength_overall_home INTEGER, strength_overall_away INTEGER,
    strength_attack_home INTEGER, strength_attack_away INTEGER,
    strength_defence_home INTEGER, strength_defence_away INTEGER
);

CREATE TABLE events (
    id INTEGER PRIMARY KEY, name TEXT, deadline_time TEXT, finished INTEGER,
    is_current INTEGER, is_next INTEGER, is_previous INTEGER,
    average_entry_score INTEGER, highest_score INTEGER,
    most_captained INTEGER, most_selected INTEGER, most_transferred_in INTEGER
);

CREATE TABLE elements (
    id INTEGER PRIMARY KEY, code INTEGER, first_name TEXT, second_name TEXT,
    web_name TEXT, team_id INTEGER, element_type INTEGER, now_cost INTEGER,
    total_points INTEGER, event_points INTEGER, minutes INTEGER, starts INTEGER,
    goals_scored INTEGER, assists INTEGER, clean_sheets INTEGER,
    goals_conceded INTEGER, bonus INTEGER, bps INTEGER, ict_index REAL,
    influence REAL, creativity REAL, threat REAL,
    expected_goals REAL, expected_assists REAL, expected_goal_involvements REAL,
    expected_goals_conceded REAL,
    expected_goal_involvements_per_90 REAL, expected_goals_conceded_per_90 REAL,
    defensive_contribution INTEGER, defensive_contribution_per_90 REAL,
    points_per_game REAL, form REAL, selected_by_percent REAL,
    transfers_in INTEGER, transfers_out INTEGER,
    cost_change_start INTEGER, cost_change_event INTEGER,
    status TEXT, news TEXT, chance_of_playing_next_round INTEGER,
    penalties_order INTEGER, corners_and_indirect_freekicks_order INTEGER,
    direct_freekicks_order INTEGER,
    FOREIGN KEY (team_id) REFERENCES teams(id)
);

CREATE TABLE fixtures (
    id INTEGER PRIMARY KEY, event INTEGER, kickoff_time TEXT,
    team_h INTEGER, team_a INTEGER, team_h_score INTEGER, team_a_score INTEGER,
    finished INTEGER, started INTEGER, minutes INTEGER,
    team_h_difficulty INTEGER, team_a_difficulty INTEGER
);

CREATE TABLE player_gw (
    element_id INTEGER, gw INTEGER, total_points INTEGER, minutes INTEGER,
    starts INTEGER, goals_scored INTEGER, assists INTEGER, clean_sheets INTEGER,
    goals_conceded INTEGER, saves INTEGER, bonus INTEGER, bps INTEGER,
    ict_index REAL, influence REAL, creativity REAL, threat REAL,
    expected_goals REAL, expected_assists REAL, expected_goal_involvements REAL,
    expected_goals_conceded REAL, defensive_contribution INTEGER,
    recoveries INTEGER, tackles INTEGER,
    clearances_blocks_interceptions INTEGER,
    yellow_cards INTEGER, red_cards INTEGER, own_goals INTEGER,
    penalties_missed INTEGER, penalties_saved INTEGER,
    in_dreamteam INTEGER,
    team_id INTEGER,  -- club this gameweek (from the live explain block),
                      -- not elements.team_id, which is the club today
    PRIMARY KEY (element_id, gw)
);

CREATE TABLE matches (
    season TEXT, div TEXT, match_date TEXT, home_team TEXT, away_team TEXT,
    fthg INTEGER, ftag INTEGER, ftr TEXT,
    odds_h REAL, odds_d REAL, odds_a REAL,
    odds_over25 REAL, odds_under25 REAL,
    PRIMARY KEY (season, home_team, away_team, match_date)
);

CREATE TABLE team_fixture_proj (
    event INTEGER, team_id INTEGER, opponent_id INTEGER, was_home INTEGER,
    lambda_for REAL, lambda_against REAL, p_clean_sheet REAL, fdr INTEGER,
    PRIMARY KEY (event, team_id)
);

CREATE TABLE player_proj (
    element_id INTEGER, event INTEGER, proj REAL,
    PRIMARY KEY (element_id, event)
);

CREATE TABLE my_squad (
    position INTEGER, element_id INTEGER PRIMARY KEY, selling_price INTEGER,
    purchase_price INTEGER, is_captain INTEGER, is_vice_captain INTEGER
);
CREATE TABLE my_state (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE my_chips (name TEXT PRIMARY KEY, status TEXT);  -- the set in play next gameweek

CREATE VIEW v_squad AS
SELECT s.position, e.id AS element_id, e.web_name, t.short_name AS team,
       CASE e.element_type WHEN 1 THEN 'GKP' WHEN 2 THEN 'DEF'
            WHEN 3 THEN 'MID' ELSE 'FWD' END AS pos,
       e.now_cost / 10.0 AS price, s.selling_price / 10.0 AS sell,
       e.total_points AS pts, e.minutes, e.starts,
       ROUND(e.total_points * 90.0 / NULLIF(e.minutes, 0), 2) AS pts_per_90,
       e.expected_goal_involvements_per_90 AS xgi90,
       e.selected_by_percent AS own_pct,
       s.is_captain, s.is_vice_captain
FROM my_squad s JOIN elements e ON e.id = s.element_id
JOIN teams t ON t.id = e.team_id
ORDER BY s.position;

CREATE VIEW v_form AS
SELECT e.id AS element_id, e.web_name, t.short_name AS team,
       e.now_cost / 10.0 AS price,
       CASE e.element_type WHEN 1 THEN 'GKP' WHEN 2 THEN 'DEF'
            WHEN 3 THEN 'MID' ELSE 'FWD' END AS pos,
       COUNT(p.gw) AS gws, SUM(p.minutes) AS mins, SUM(p.total_points) AS pts,
       ROUND(SUM(p.total_points) * 90.0 / NULLIF(SUM(p.minutes), 0), 2) AS pts_per_90,
       SUM(p.goals_scored) AS goals, SUM(p.assists) AS assists,
       SUM(p.bonus) AS bonus, ROUND(AVG(p.bps), 1) AS avg_bps,
       e.expected_goal_involvements_per_90 AS xgi90,
       e.selected_by_percent AS own_pct
FROM elements e JOIN teams t ON t.id = e.team_id
LEFT JOIN player_gw p ON p.element_id = e.id
GROUP BY e.id;

CREATE VIEW v_captain_board AS
SELECT pp.event, s.position, e.web_name, t.short_name AS team,
       CASE e.element_type WHEN 1 THEN 'GKP' WHEN 2 THEN 'DEF'
            WHEN 3 THEN 'MID' ELSE 'FWD' END AS pos,
       e.now_cost / 10.0 AS price,
       ot.short_name AS opponent,
       CASE tf.was_home WHEN 1 THEN 'H' ELSE 'A' END AS venue,
       tf.fdr, ROUND(tf.lambda_for, 2) AS team_xg,
       ROUND(tf.p_clean_sheet, 3) AS p_cs, ROUND(pp.proj, 2) AS proj,
       s.is_captain
FROM player_proj pp
JOIN my_squad s  ON s.element_id = pp.element_id
JOIN elements e  ON e.id = pp.element_id
JOIN teams t     ON t.id = e.team_id
JOIN team_fixture_proj tf ON tf.event = pp.event AND tf.team_id = e.team_id
JOIN teams ot    ON ot.id = tf.opponent_id
ORDER BY pp.event, pp.proj DESC;

CREATE VIEW v_captain_top AS
SELECT pp.event, e.web_name, t.short_name AS team,
       CASE e.element_type WHEN 1 THEN 'GKP' WHEN 2 THEN 'DEF'
            WHEN 3 THEN 'MID' ELSE 'FWD' END AS pos,
       e.now_cost / 10.0 AS price,
       ot.short_name AS opponent,
       CASE tf.was_home WHEN 1 THEN 'H' ELSE 'A' END AS venue,
       tf.fdr, ROUND(tf.lambda_for, 2) AS team_xg,
       ROUND(tf.p_clean_sheet, 3) AS p_cs, ROUND(pp.proj, 2) AS proj,
       e.selected_by_percent AS own_pct,
       EXISTS (SELECT 1 FROM my_squad m WHERE m.element_id = e.id) AS owned
FROM player_proj pp
JOIN elements e  ON e.id = pp.element_id
JOIN teams t     ON t.id = e.team_id
JOIN team_fixture_proj tf ON tf.event = pp.event AND tf.team_id = e.team_id
JOIN teams ot    ON ot.id = tf.opponent_id
ORDER BY pp.event, pp.proj DESC;

CREATE VIEW v_fixtures_next AS
SELECT f.event, f.kickoff_time, th.short_name AS home, ta.short_name AS away,
       f.team_h_difficulty AS fdr_home, f.team_a_difficulty AS fdr_away
FROM fixtures f JOIN teams th ON th.id = f.team_h
JOIN teams ta ON ta.id = f.team_a
WHERE f.finished = 0 ORDER BY f.event, f.kickoff_time;
"""


def num(v, cast=float):
    try:
        return cast(v)
    except (TypeError, ValueError):
        return None


def build(verbose=True):
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    cur = con.cursor()

    boot = get("/bootstrap-static/", "bootstrap.json", ttl=300)
    fixtures = get("/fixtures/", "fixtures.json", ttl=300)

    cur.executemany(
        "INSERT INTO teams VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(t["id"], t["name"], t["short_name"], t["code"], t["position"],
          t["played"], t["win"], t["draw"], t["loss"], t["points"], t["form"],
          t["strength_overall_home"], t["strength_overall_away"],
          t["strength_attack_home"], t["strength_attack_away"],
          t["strength_defence_home"], t["strength_defence_away"])
         for t in boot["teams"]])

    cur.executemany(
        "INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(e["id"], e["name"], e["deadline_time"], int(e["finished"]),
          int(e["is_current"]), int(e["is_next"]), int(e["is_previous"]),
          e["average_entry_score"], e["highest_score"], e["most_captained"],
          e["most_selected"], e["most_transferred_in"])
         for e in boot["events"]])

    cols = ["id", "code", "first_name", "second_name", "web_name", "team",
            "element_type", "now_cost", "total_points", "event_points",
            "minutes", "starts", "goals_scored", "assists", "clean_sheets",
            "goals_conceded", "bonus", "bps", "ict_index", "influence",
            "creativity", "threat", "expected_goals", "expected_assists",
            "expected_goal_involvements", "expected_goals_conceded",
            "expected_goal_involvements_per_90",
            "expected_goals_conceded_per_90", "defensive_contribution",
            "defensive_contribution_per_90", "points_per_game", "form",
            "selected_by_percent", "transfers_in", "transfers_out",
            "cost_change_start", "cost_change_event", "status", "news",
            "chance_of_playing_next_round", "penalties_order",
            "corners_and_indirect_freekicks_order", "direct_freekicks_order"]
    rows = []
    for e in boot["elements"]:
        r = []
        for c in cols:
            v = e.get(c)
            if c in ("id", "code", "team", "element_type", "now_cost",
                     "total_points", "event_points", "minutes", "starts",
                     "goals_scored", "assists", "clean_sheets", "goals_conceded",
                     "bonus", "bps", "defensive_contribution", "transfers_in",
                     "transfers_out", "cost_change_start", "cost_change_event",
                     "chance_of_playing_next_round", "penalties_order",
                     "corners_and_indirect_freekicks_order",
                     "direct_freekicks_order"):
                r.append(num(v, int))
            elif c == "selected_by_percent":
                r.append(num(v, float))
            elif c in ("first_name", "second_name", "web_name", "status", "news"):
                r.append(v)
            else:
                r.append(num(v, float))
        rows.append(tuple(r))
    cur.executemany(f"INSERT INTO elements VALUES ({','.join('?' * len(cols))})", rows)

    cur.executemany(
        "INSERT INTO fixtures VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(f["id"], f["event"], f["kickoff_time"], f["team_h"], f["team_a"],
          f["team_h_score"], f["team_a_score"], int(f["finished"]),
          int(f["started"]), f["minutes"], f["team_h_difficulty"],
          f["team_a_difficulty"]) for f in fixtures])

    # ---- per-gameweek player stats: one request per GW covers everyone
    done = [e["id"] for e in boot["events"] if e["finished"]]
    cur_gw = next((e["id"] for e in boot["events"] if e["is_current"]), None)
    gws = done + ([cur_gw] if cur_gw and cur_gw not in done else [])
    sides = {f["id"]: (f["team_h"], f["team_a"]) for f in fixtures}
    now_club = {e["id"]: e["team"] for e in boot["elements"]}
    pending, pgw = [], 0
    for gw in gws:
        if verbose:
            print(f"  gw{gw:<3}", end="", flush=True)
        live = get(f"/event/{gw}/live/", f"live_{gw}.json")
        batch = []
        for el in live["elements"]:
            s = el["stats"]
            batch.append((
                el["id"], gw, s.get("total_points"), s.get("minutes"),
                s.get("starts"), s.get("goals_scored"), s.get("assists"),
                s.get("clean_sheets"), s.get("goals_conceded"), s.get("saves"),
                s.get("bonus"), s.get("bps"), num(s.get("ict_index")),
                num(s.get("influence")), num(s.get("creativity")),
                num(s.get("threat")), num(s.get("expected_goals")),
                num(s.get("expected_assists")),
                num(s.get("expected_goal_involvements")),
                num(s.get("expected_goals_conceded")),
                s.get("defensive_contribution"), s.get("recoveries"),
                s.get("tackles"), s.get("clearances_blocks_interceptions"),
                s.get("yellow_cards"), s.get("red_cards"), s.get("own_goals"),
                s.get("penalties_missed"), s.get("penalties_saved"),
                int(bool(s.get("in_dreamteam"))), None))
            pending.append((el["id"], gw,
                            [x.get("fixture") for x in el.get("explain") or []]))
        cur.executemany(
            f"INSERT OR REPLACE INTO player_gw VALUES ({','.join('?' * 31)})", batch)
        pgw += len(batch)
    cur.executemany("UPDATE player_gw SET team_id = ? WHERE element_id = ? AND gw = ?",
                    [(club, el, gw) for (el, gw), club in
                     gameweek_clubs(pending, sides, now_club).items()])
    if verbose:
        print()

    # ---- historical matches with closing odds
    mrows = 0
    import csv as _csv
    for code in ODDS_SEASONS:
        try:
            fp = fetch_odds(code)
        except Exception:                                       # noqa: BLE001
            continue
        with open(fp, newline="", encoding="utf-8-sig") as fh:
            for row in _csv.DictReader(fh):
                gh, ga = num(row.get("FTHG"), int), num(row.get("FTAG"), int)
                if gh is None or ga is None:
                    continue
                o = [num(row.get(k)) for k in ("AvgCH", "AvgCD", "AvgCA")]
                if any(x is None or x <= 1 for x in o):
                    o = [num(row.get(k)) for k in ("AvgH", "AvgD", "AvgA")]
                cur.execute(
                    "INSERT OR REPLACE INTO matches VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (code, row.get("Div"), row.get("Date"), row.get("HomeTeam"),
                     row.get("AwayTeam"), gh, ga, row.get("FTR"),
                     o[0] if o[0] and o[0] > 1 else None,
                     o[1] if o[1] and o[1] > 1 else None,
                     o[2] if o[2] and o[2] > 1 else None,
                     num(row.get("AvgC>2.5") or row.get("Avg>2.5")),
                     num(row.get("AvgC<2.5") or row.get("Avg<2.5"))))
                mrows += 1

    # ---- fixture + player projections (the same model the optimiser uses)
    import projection as P
    # read through this connection: the rows are not committed yet, so any other
    # one would find no xG and the projections would quietly use goals instead
    xg = P.team_xg_by_fixture(con) if P.USE_XG else {}
    upcoming = [e["id"] for e in boot["events"] if not e["finished"]]
    n_proj = 0
    by_event = {}
    rat, short = P.build_ratings(boot, fixtures, xg)
    for gw in upcoming[:P.FORECAST_WEEKS]:
        proj = P.project(boot, fixtures, gw, xg=xg)[0]
        totals = P.team_totals(P.fixture_forecast(rat, short, fixtures, gw))
        by_event[gw] = proj
        teams_gw = {}
        for f in fixtures:
            if f["event"] != gw:
                continue
            teams_gw[f["team_h"]] = (f["team_a"], 1, f["team_h_difficulty"])
            teams_gw[f["team_a"]] = (f["team_h"], 0, f["team_a_difficulty"])
        cur.executemany(
            "INSERT OR REPLACE INTO team_fixture_proj VALUES (?,?,?,?,?,?,?,?)",
            [(gw, tid, opp, home, *totals.get(tid, (None, None, None)), fdr)
             for tid, (opp, home, fdr) in teams_gw.items()])
        cur.executemany(
            "INSERT OR REPLACE INTO player_proj VALUES (?,?,?)",
            [(eid, gw, p) for eid, p in proj.items() if p > 0])
        n_proj += 1

    # ---- models on trial: recorded for later, used by no advice
    trials = {}
    for name, module in (("hybrid", "hybrid"), ("trees", "ml_model")):
        try:
            trials[name] = importlib.import_module(module).project(
                con, boot, fixtures, upcoming[:P.FORECAST_WEEKS], xg)
        except Exception as e:            # a trial must never stop the rebuild
            print(f"{name} model not recorded: {type(e).__name__}: {e}", file=sys.stderr)

    # ---- your account, if a snapshot exists
    if os.path.exists(SNAPSHOT):
        snap = json.load(open(SNAPSHOT))
        cur.executemany(
            "INSERT INTO my_squad VALUES (?,?,?,?,?,?)",
            [(p["position"], p["element"], p.get("selling_price"),
              p.get("purchase_price"), int(bool(p.get("is_captain"))),
              int(bool(p.get("is_vice_captain")))) for p in snap["picks"]])
        for k, v in snap["transfers"].items():
            cur.execute("INSERT INTO my_state VALUES (?,?)", (k, str(v)))
        cur.execute("INSERT INTO my_state VALUES ('picks_last_updated',?)",
                    (snap.get("picks_last_updated") or "",))
        cur.executemany("INSERT INTO my_chips VALUES (?,?)",
                        list(C.in_gameweek(snap.get("chips"), boot["chips"],
                                           upcoming[0] if upcoming else 38).items()))
        account = "yes"
    else:
        account = "no snapshot (./weekly refresh && ./weekly install)"

    con.commit()

    # ---- the part no rebuild can bring back (see journal.py)
    import journal as J
    jcon = J.connect()
    J.record_state(jcon, boot, by_event,
                   json.load(open(SNAPSHOT)) if os.path.exists(SNAPSHOT) else None,
                   trials=trials)
    jcon.close()
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("teams", "elements", "events", "fixtures", "player_gw",
                        "matches", "player_proj", "team_fixture_proj", "my_squad")}
    con.close()
    if verbose:
        print(f"built {DB}")
        print("  " + "  ".join(f"{k}={v}" for k, v in counts.items()))
        print(f"  account state: {account}")
    return counts


def status():
    if not os.path.exists(DB):
        print("no fpl.db -- run python3 research/build_db.py")
        return 1
    con = sqlite3.connect(DB)
    print(f"{DB}  ({os.path.getsize(DB) / 1024:.0f} KB)")
    for (name,) in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        n = con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        print(f"  {name:<12} {n:>6} rows")
    print("views: " + ", ".join(
        r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='view' ORDER BY name")))
    con.close()
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    sys.exit(status() if a.status else (build() and 0) or 0)


if __name__ == "__main__":
    main()
