#!/usr/bin/env python3
"""Ingest match-level FPL player history for past seasons into fpl.db.

    python3 research/ingest_history.py              # 2021-22 .. current season
    python3 research/ingest_history.py --from 2016-17
    python3 research/ingest_history.py --status
    python3 research/ingest_history.py --rebuild

Why a separate script
    The official API only serves match-level stats for the season in progress
    (``/event/{gw}/live/``). ``element-summary/{id}/`` has ``history_past``, but
    that is season *totals*, not rows. So the pre-2026/27 rows come from the
    vaastav/Fantasy-Premier-League archive, which mirrors FPL's own per-gameweek
    CSVs per season back to 2016/17.

    This writes ``player_gw_hist``, which ``build_db.py`` does not drop, so a
    ``./weekly data`` rebuild leaves it alone. Delete fpl.db and you need to
    re-run this.

The join keys
    ``element`` in the archive is a *season-local* id. The stable key is
    ``players_raw.csv.code`` -- the same ``code`` that
    ``bootstrap-static.elements[].code`` carries, and that ``fpl.db.elements``
    already stores. Teams work the same way: ``teams.csv.code``, matching
    ``fpl.db.teams.code``. So history joins to the live season on
    ``elements.code`` with no name matching.

    A player's team for a given gameweek is derived from the fixture
    (``fixtures.csv`` + ``was_home`` + ``opponent_team``) rather than from
    ``players_raw.team_code``, which is the end-of-season value and wrong for
    anyone who moved in January.

Double gameweeks
    A player can appear twice in one gameweek. The primary key is therefore
    (season, element_code, fixture_id), not (season, element_code, gw). ``gw``
    is taken from ``fixtures.csv.event``, which is the authoritative assignment.

Columns the archive does not have before 2022/23
    xG/xA/xGI/xGC arrive in 2022/23; defensive_contribution, recoveries,
    tackles and CBI are only in the 2026/27 archive (FPL added the stats then).
    Absent columns are NULL rather than zero, so ``SUM`` still works and
    ``AVG`` does not quietly lie.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
CACHE = os.path.join(HERE, "cache", "history")
RAW = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data"
UA = "Mozilla/5.0 (compatible; fpl-local/1.0)"

# fpl.db column -> candidate names in the archive CSV, first hit wins.
# Renames happen: 'xP' vs 'expected_points', 'value' is price*10.
COLUMNS = {
    "minutes": ("minutes",),
    "starts": ("starts",),
    "total_points": ("total_points",),
    "goals_scored": ("goals_scored",),
    "assists": ("assists",),
    "clean_sheets": ("clean_sheets",),
    "goals_conceded": ("goals_conceded",),
    "saves": ("saves",),
    "bonus": ("bonus",),
    "bps": ("bps",),
    "ict_index": ("ict_index",),
    "influence": ("influence",),
    "creativity": ("creativity",),
    "threat": ("threat",),
    "expected_goals": ("expected_goals",),
    "expected_assists": ("expected_assists",),
    "expected_goal_involvements": ("expected_goal_involvements",),
    "expected_goals_conceded": ("expected_goals_conceded",),
    "defensive_contribution": ("defensive_contribution",),
    "recoveries": ("recoveries",),
    "tackles": ("tackles",),
    "clearances_blocks_interceptions": ("clearances_blocks_interceptions",),
    "yellow_cards": ("yellow_cards",),
    "red_cards": ("red_cards",),
    "own_goals": ("own_goals",),
    "penalties_missed": ("penalties_missed",),
    "penalties_saved": ("penalties_saved",),
    "value": ("value",),
    "selected": ("selected",),
    "expected_points": ("xP", "expected_points"),
}
INT_COLS = {"minutes", "starts", "total_points", "goals_scored", "assists",
            "clean_sheets", "goals_conceded", "saves", "bonus", "bps",
            "defensive_contribution", "recoveries", "tackles",
            "clearances_blocks_interceptions", "yellow_cards", "red_cards",
            "own_goals", "penalties_missed", "penalties_saved", "value",
            "selected"}

PLAYER_COLS = list(COLUMNS)
HEAD = ["season", "gw", "fixture_id", "element_code", "player", "pos",
        "team_code", "team", "opp_code", "opp", "was_home"]
ALL_COLS = HEAD + PLAYER_COLS

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS player_gw_hist (
    season TEXT NOT NULL,
    gw INTEGER,
    fixture_id INTEGER,
    element_code INTEGER NOT NULL,
    player TEXT, pos TEXT,
    team_code INTEGER, team TEXT,
    opp_code INTEGER, opp TEXT,
    was_home INTEGER,
    {", ".join(PLAYER_COLS)},
    PRIMARY KEY (season, element_code, fixture_id)
);
CREATE INDEX IF NOT EXISTS ix_pgh_code ON player_gw_hist(element_code, season, gw);
CREATE INDEX IF NOT EXISTS ix_pgh_season ON player_gw_hist(season, gw);

CREATE TABLE IF NOT EXISTS teams_hist (
    season TEXT NOT NULL, team_code INTEGER NOT NULL,
    short_name TEXT, name TEXT,
    PRIMARY KEY (season, team_code)
);

CREATE TABLE IF NOT EXISTS fixtures_hist (
    season TEXT NOT NULL, fixture_id INTEGER NOT NULL, gw INTEGER,
    team_h_code INTEGER, team_a_code INTEGER,
    h_short TEXT, a_short TEXT,
    team_h_score INTEGER, team_a_score INTEGER,
    finished INTEGER,
    PRIMARY KEY (season, fixture_id)
);
CREATE INDEX IF NOT EXISTS ix_fxh_season ON fixtures_hist(season, gw);

-- Team-fixture xG, aggregated from the player rows.
--
-- xg_for is additive: a player's expected_goals is his own, so the team's is the
-- sum. expected_goals_conceded is NOT additive -- each player is credited with
-- the team's xGC while he was on the pitch, so a straight SUM is ~11x too big.
-- Dividing by player-minutes puts it back on the 90-minute scale, which is what
-- 90*SUM(xgc)/SUM(minutes) does.
--
-- Only 2023-24 onward is usable: the archive carries the columns in 2022-23 but
-- never populates them (all zeros), and 2021-22 predates xG entirely.
CREATE VIEW IF NOT EXISTS v_team_xg AS
SELECT season, fixture_id, gw, team_code, team, opp_code, was_home,
       SUM(expected_goals) AS xg_for,
       90.0 * SUM(expected_goals_conceded) / NULLIF(SUM(minutes), 0) AS xg_against,
       SUM(goals_scored) AS goals_for,
       MAX(goals_conceded) AS goals_against,
       SUM(minutes) AS minutes
FROM player_gw_hist
WHERE expected_goals IS NOT NULL
GROUP BY season, fixture_id, team_code;
"""


def download(url, fp):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        data = r.read()
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, "wb") as fh:
        fh.write(data)
    return data


MISSING = os.path.join(CACHE, "_missing.json")


def _missing_set():
    try:
        return set(json.load(open(MISSING)))
    except Exception:                                            # noqa: BLE001
        return set()


def _mark_missing(rel):
    """Remember a 404 so re-runs do not re-probe it.

    GitHub raw throttles after a few hundred unauthenticated requests, and a
    throttled probe is a long stall rather than a fast 404 -- which is how the
    first version of this script hung on the live season's blank gameweeks.
    """
    s = _missing_set()
    s.add(rel)
    os.makedirs(CACHE, exist_ok=True)
    json.dump(sorted(s), open(MISSING, "w"))


class NotArchived(Exception):
    """The archive has no file for this path (blank/not-yet-played gameweek)."""


def fetch_csv(season, rel, refresh=False):
    """Cached fetch of one archive CSV, parsed to a list of dicts.

    Completed seasons are immutable, so a cached file is always reused; only
    the live season passes ``refresh=True``, and only on an explicit ``--rebuild``.
    """
    key = f"{season}/{rel}"
    fp = os.path.join(CACHE, key)
    if os.path.exists(fp) and not refresh:
        raw = open(fp, "rb").read()
    elif key in _missing_set() and not refresh:
        raise NotArchived(key)
    else:
        try:
            raw = download(f"{RAW}/{key}", fp)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                _mark_missing(key)
                raise NotArchived(key) from None
            raise
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))


def as_int(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return int(f)


def as_float(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def num(v, cast=int):
    return as_int(v) if cast is int else as_float(v)


def season_rows(season, verbose=False, refresh=False):
    """Return one tuple per (player, fixture) for a season."""
    players = fetch_csv(season, "players_raw.csv", refresh)
    teams = fetch_csv(season, "teams.csv", refresh)
    fixtures = fetch_csv(season, "fixtures.csv", refresh)

    # season-local id -> stable code / display name
    pcode = {as_int(r.get("id")): as_int(r.get("code")) for r in players}
    pname = {as_int(r.get("id")): (r.get("web_name")
                                   or f"{r.get('first_name','')} {r.get('second_name','')}".strip())
             for r in players}
    ppos = {as_int(r.get("id")): {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}.get(
        as_int(r.get("element_type"))) for r in players}
    tinfo = {as_int(r.get("id")): (as_int(r.get("code")), r.get("short_name"),
                                   r.get("name")) for r in teams}
    fx = {}
    for r in fixtures:
        fid = as_int(r.get("id"))
        if fid is None:
            continue
        fx[fid] = (as_int(r.get("event")), as_int(r.get("team_h")),
                   as_int(r.get("team_a")),
                   str(r.get("finished", "")).strip().lower() == "true")

    # Bound the loop by the last gameweek that has actually been played: the
    # fixture list is published for all 38 up front, but the per-GW CSVs only
    # exist once the gameweek is done.
    played = [v[0] for v in fx.values() if v[0] and v[3]]
    max_gw = max(played) if played else max((v[0] or 0) for v in fx.values())

    rows = []
    misses = 0
    for gw in range(1, max_gw + 1):
        try:
            recs = fetch_csv(season, f"gws/gw{gw}.csv", refresh)
        except NotArchived:
            misses += 1
            if misses >= 2:
                break
            continue
        misses = 0
        if verbose:
            print(f"  {season} gw{gw:<3}{len(recs):>5} rows", flush=True)
        for r in recs:
            el = as_int(r.get("element"))
            fid = as_int(r.get("fixture"))
            if el is None or fid is None:
                continue
            code = pcode.get(el)
            if code is None:
                continue
            event, th, ta, _fin = fx.get(fid, (as_int(r.get("round")), None, None, False))
            want_home = str(r.get("was_home", "")).strip().lower() == "true"
            opp_id = as_int(r.get("opponent_team"))
            # player's own team comes from the fixture, not players_raw.team
            if th is not None and ta is not None:
                own_id = th if want_home else ta
            else:
                own_id = None
            tcode, tshort, _ = tinfo.get(own_id, (None, None, None))
            ocode, oshort, _ = tinfo.get(opp_id, (None, None, None))

            vals = []
            for col in PLAYER_COLS:
                raw = None
                for cand in COLUMNS[col]:
                    if cand in r and r[cand] not in ("", None):
                        raw = r[cand]
                        break
                vals.append(num(raw, int if col in INT_COLS else float))

            rows.append(tuple(
                [season, event if event is not None else gw, fid, code,
                 pname.get(el), ppos.get(el), tcode, tshort, ocode, oshort,
                 int(want_home)] + vals))
    return rows


def connect():
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    return con


def _files_for(seasons):
    """Every archive path this script needs, in a stable order."""
    out = []
    for s in seasons:
        out += [f"{s}/players_raw.csv", f"{s}/teams.csv", f"{s}/fixtures.csv"]
        out += [f"{s}/gws/gw{gw}.csv" for gw in range(1, 39)]
    return out


def prefetch(seasons, workers=16, verbose=True, refresh=False):
    """Download missing CSVs concurrently; sequential ingest is then cache-only.

    230 small files over one connection takes minutes; over 16 it takes
    seconds. 404s are ignored (blank gameweeks have no file).
    """
    todo = [f for f in _files_for(seasons)
            if refresh or not os.path.exists(os.path.join(CACHE, f))]
    if verbose:
        print(f"prefetch: {len(todo)} file(s) missing")
    done = [0]

    def one(rel):
        try:
            download(f"{RAW}/{rel}", os.path.join(CACHE, rel))
            done[0] += 1
        except Exception:                                        # noqa: BLE001
            pass

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(one, todo))
    if verbose:
        print(f"prefetch: {done[0]} downloaded")


def season_tables(season, refresh=False):
    """(teams_hist rows, fixtures_hist rows) for one season.

    This is the season's own fixture universe. Without it a historical replay
    has player rows but no opponent, no score, and therefore no ratings -- the
    live ``fixtures``/``teams`` tables only describe the season in progress.
    """
    teams = fetch_csv(season, "teams.csv", refresh)
    fixtures = fetch_csv(season, "fixtures.csv", refresh)

    tinfo = {}
    trows = []
    for r in teams:
        tid = as_int(r.get("id"))
        code = as_int(r.get("code"))
        if tid is None or code is None:
            continue
        tinfo[tid] = (code, r.get("short_name"))
        trows.append((season, code, r.get("short_name"), r.get("name")))

    frows = []
    for r in fixtures:
        fid = as_int(r.get("id"))
        if fid is None:
            continue
        th, ta = as_int(r.get("team_h")), as_int(r.get("team_a"))
        hc, hs = tinfo.get(th, (None, None))
        ac, asn = tinfo.get(ta, (None, None))
        frows.append((
            season, fid, as_int(r.get("event")), hc, ac, hs, asn,
            as_int(r.get("team_h_score")), as_int(r.get("team_a_score")),
            int(str(r.get("finished", "")).strip().lower() == "true")))
    return trows, frows


def ingest(seasons, rebuild=False, verbose=True, refresh=False):
    refresh = refresh or rebuild
    con = connect()
    if rebuild:
        con.execute("DELETE FROM player_gw_hist")
        con.execute("DELETE FROM fixtures_hist")
        con.execute("DELETE FROM teams_hist")
        con.commit()
        if verbose:
            print("cleared player_gw_hist, fixtures_hist, teams_hist")
    total = 0
    for s in seasons:
        if verbose:
            print(f"{s}")
        try:
            trows, frows = season_tables(s, refresh=refresh)
            con.executemany(
                "INSERT OR REPLACE INTO teams_hist VALUES (?,?,?,?)", trows)
            con.executemany(
                "INSERT OR REPLACE INTO fixtures_hist VALUES (?,?,?,?,?,?,?,?,?,?)",
                frows)
            con.commit()
        except Exception as exc:                                 # noqa: BLE001
            print(f"  !! {s} fixtures: {exc}", file=sys.stderr)
        try:
            rows = season_rows(s, verbose=verbose, refresh=refresh)
        except Exception as exc:                                 # noqa: BLE001
            print(f"  !! {s}: {exc}", file=sys.stderr)
            continue
        con.executemany(
            f"INSERT OR REPLACE INTO player_gw_hist VALUES ({','.join('?' * len(ALL_COLS))})",
            rows)
        con.commit()
        total += len(rows)
        if verbose:
            print(f"  -> {len(rows)} rows")
    con.close()
    return total


def status():
    if not os.path.exists(DB):
        print("no fpl.db")
        return 1
    con = sqlite3.connect(DB)
    has = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='player_gw_hist'"
    ).fetchone()
    if not has:
        print("player_gw_hist: missing -- run ingest_history.py")
        return 1
    print(f"{'season':<10}{'gws':>5}{'rows':>8}{'players':>9}{'fixtures':>10}{'xG rows':>9}")
    for row in con.execute("""
        SELECT season, COUNT(DISTINCT gw), COUNT(*), COUNT(DISTINCT element_code),
               COUNT(DISTINCT fixture_id), COUNT(expected_goals)
        FROM player_gw_hist GROUP BY season ORDER BY season"""):
        print(f"{row[0]:<10}{row[1]:>5}{row[2]:>8}{row[3]:>9}{row[4]:>10}{row[5]:>9}")
    tot = con.execute("SELECT COUNT(*), COUNT(DISTINCT element_code) FROM player_gw_hist").fetchone()
    print(f"{'TOTAL':<10}{'':>5}{tot[0]:>8}{tot[1]:>9}")
    for t, label in (("fixtures_hist", "fixtures"), ("teams_hist", "team-seasons")):
        try:
            n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            print(f"{label}: {n}")
        except sqlite3.OperationalError:
            print(f"{label}: table missing")
    dgw = con.execute("""
        SELECT COUNT(*) FROM (
            SELECT season, element_code, gw FROM player_gw_hist
            GROUP BY season, element_code, gw HAVING COUNT(*) > 1)""").fetchone()[0]
    print(f"\ndouble-gameweek player-rows: {dgw}")
    live = con.execute("SELECT COUNT(*) FROM elements").fetchone()[0]
    matched = con.execute("""
        SELECT COUNT(DISTINCT h.element_code) FROM player_gw_hist h
        JOIN elements e ON e.code = h.element_code""").fetchone()[0]
    print(f"current-season players (elements.code) matched in history: {matched} / {live}")

    # Integrity: player goals + own goals must equal the real match totals.
    # This is the check that catches a dropped gameweek or a bad join, and it
    # reconciles to the goal, so it is a strong one.
    print(f"\n{'season':<10}{'player':>8}{'own':>6}{'sum':>7}{'match':>8}  ok")
    rows = con.execute("""
        WITH p AS (
            SELECT season, SUM(goals_scored) g, SUM(own_goals) og
            FROM player_gw_hist GROUP BY season)
        SELECT p.season, p.g, p.og,
               (SELECT SUM(m.fthg + m.ftag) FROM matches m
                WHERE '20' || substr(m.season, 1, 2) || '-' || substr(m.season, 3, 2)
                      = p.season) AS mg
        FROM p ORDER BY p.season""").fetchall()
    bad = 0
    for season, g, og, mg in rows:
        g, og = g or 0, og or 0
        if mg is None:
            print(f"{season:<10}{g:>8}{og:>6}{g + og:>7}{'-':>8}  no odds/match rows")
            continue
        ok = (g + og) == mg
        bad += not ok
        print(f"{season:<10}{g:>8}{og:>6}{g + og:>7}{mg:>8}  {'yes' if ok else 'MISMATCH'}")
    con.close()
    return 0 if not bad else 1


def expand(first):
    """'2021-22' -> ['2021-22', ..., '2026-27'] using the archive's naming."""
    names = ["2016-17", "2017-18", "2018-19", "2019-20", "2020-21", "2021-22",
             "2022-23", "2023-24", "2024-25", "2025-26", "2026-27"]
    if first not in names:
        raise SystemExit(f"unknown season {first!r}; pick one of {', '.join(names)}")
    return names[names.index(first):]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="first", default="2021-22",
                    help="first season to ingest (default 2021-22, which is what "
                         "matches/odds covers)")
    ap.add_argument("--status", action="store_true", help="print coverage and exit")
    ap.add_argument("--rebuild", action="store_true", help="clear the table and refetch")
    ap.add_argument("--current", action="store_true",
                    help="refetch the season in progress only")
    ap.add_argument("--workers", type=int, default=16, help="parallel downloads")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args(argv)

    if a.status:
        return status()

    if not os.path.exists(DB):
        raise SystemExit("fpl.db missing -- run ./weekly data first (it creates "
                         "elements/teams, which this joins to)")
    seasons = expand(a.first)
    if a.current:
        seasons = seasons[-1:]
    print(f"ingesting {len(seasons)} season(s): {seasons[0]} .. {seasons[-1]}")
    prefetch(seasons, workers=a.workers, verbose=not a.quiet, refresh=a.rebuild or a.current)
    total = ingest(seasons, rebuild=a.rebuild, verbose=not a.quiet,
                   refresh=a.current)
    print(f"\ndone: {total} rows")
    if a.current:
        return 0
    return status()


if __name__ == "__main__":
    sys.exit(main())
