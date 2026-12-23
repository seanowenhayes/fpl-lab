#!/usr/bin/env python3
"""Grade ds_model on past seasons, paired against the shipped model.

    python3 research/ds_hist.py                    # forecast + decision replay
    python3 research/ds_hist.py --no-replay        # forecast metrics only
    python3 research/ds_hist.py --season 2024-25

`ds_model.py --backtest` only replays the season in progress -- a dozen
gameweeks, too few to separate the two models. This replays the xG seasons in
`player_gw_hist` through ds_model's own `replay_gw`, unchanged, by building an
in-memory database per season shaped like the current-season schema:

    teams / fixtures      from teams_hist / fixtures_hist (id = stable code)
    player_gw             that season's rows, double gameweeks summed per
                          player as the live endpoint does
    player_gw_hist        earlier seasons only, plus the v_team_xg view, so the
                          previous-season priors are what they were at the time
    events                one row, so ds_model.current_season() names it
    elements              rebuilt before every target gameweek from rows with
                          gw < t: club and position as of then, not as of May

Both models are scored on the identical player-gameweeks (ids are stable
element codes on both sides), so every difference is paired.

Known limit, shared with the live path: ds_model credits a player's xG to his
club *at the deadline*, so a mid-season transfer moves his earlier xG with him.
The live database cannot do better (`/event/{gw}/live/` carries no club), and
measuring that same code is the point here.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
sys.path.insert(0, HERE)

import backtest as B  # noqa: E402
import backtest_hist as BH  # noqa: E402
import decision_replay as R  # noqa: E402
import ds_model as D  # noqa: E402
import projection as F  # noqa: E402

STAT_COLS = ("minutes", "starts", "total_points", "goals_scored", "assists",
             "clean_sheets", "goals_conceded", "saves", "bonus", "bps",
             "expected_goals", "expected_assists", "defensive_contribution",
             "yellow_cards", "red_cards", "penalties_missed",
             "expected_goals_conceded")
HIST_COLS = ("season", "element_code", "gw", "fixture_id", "team_code",
             "was_home") + STAT_COLS


def season_db(src, season):
    """In-memory database for ``season`` in the current-season schema."""
    db = sqlite3.connect(":memory:")
    year = int(season[:4])
    db.executescript(f"""
        CREATE TABLE events (id INTEGER, deadline_time TEXT);
        INSERT INTO events VALUES (1, '{year}-08-01T00:00:00Z');
        CREATE TABLE teams (id INTEGER PRIMARY KEY, code INTEGER, short_name TEXT);
        CREATE TABLE fixtures (id INTEGER PRIMARY KEY, event INTEGER,
            team_h INTEGER, team_a INTEGER, team_h_score INTEGER,
            team_a_score INTEGER, finished INTEGER);
        CREATE TABLE player_gw (element_id INTEGER, gw INTEGER,
            {", ".join(c + " REAL" for c in STAT_COLS)}, team_id INTEGER);
        CREATE TABLE player_gw_hist ({", ".join(HIST_COLS)});
        CREATE TABLE elements (id INTEGER PRIMARY KEY, code INTEGER,
            team_id INTEGER, element_type INTEGER, web_name TEXT,
            now_cost INTEGER, total_points INTEGER, form REAL,
            selected_by_percent REAL, status TEXT, news TEXT,
            chance_of_playing_next_round INTEGER, penalties_order INTEGER);
        CREATE VIEW v_team_xg AS
        SELECT season, fixture_id, gw, team_code, was_home,
               SUM(expected_goals) AS xg_for,
               90.0 * SUM(expected_goals_conceded) / NULLIF(SUM(minutes), 0)
                   AS xg_against
        FROM player_gw_hist WHERE expected_goals IS NOT NULL
        GROUP BY season, fixture_id, team_code;
    """)
    db.executemany("INSERT INTO teams VALUES (?,?,?)", src.execute(
        "SELECT team_code, team_code, short_name FROM teams_hist WHERE season = ?",
        (season,)))
    db.executemany("INSERT INTO fixtures VALUES (?,?,?,?,?,?,?)", src.execute(
        "SELECT fixture_id, gw, team_h_code, team_a_code, team_h_score, "
        "team_a_score, finished FROM fixtures_hist WHERE season = ?", (season,)))
    sums = ", ".join(f"SUM(COALESCE({c}, 0))" for c in STAT_COLS)
    db.executemany(
        f"INSERT INTO player_gw VALUES ({','.join('?' * (3 + len(STAT_COLS)))})",
        src.execute(f"SELECT element_code, gw, {sums}, MAX(team_code) "
                    f"FROM player_gw_hist "
                    f"WHERE season = ? GROUP BY element_code, gw", (season,)))
    db.executemany(
        f"INSERT INTO player_gw_hist VALUES ({','.join('?' * len(HIST_COLS))})",
        src.execute(f"SELECT {', '.join(HIST_COLS)} FROM player_gw_hist "
                    f"WHERE season < ?", (season,)))
    rows = src.execute(
        "SELECT element_code, gw, team_code, pos, value, player "
        "FROM player_gw_hist WHERE season = ? ORDER BY element_code, gw",
        (season,)).fetchall()
    db.commit()
    return db, rows


def set_elements(db, rows, gw):
    """Rebuild ``elements`` from rows strictly before ``gw``."""
    latest = {}
    for code, g, team, pos, value, name in rows:      # ordered by gw
        if g < gw:
            latest[code] = (team, BH.pos_int(pos), value, name)
    tot = dict(db.execute("SELECT element_id, SUM(total_points) FROM player_gw "
                          "WHERE gw < ? GROUP BY element_id", (gw,)))
    db.execute("DELETE FROM elements")
    db.executemany(
        "INSERT INTO elements VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(code, code, team, pos, name, int(value or 45), int(tot.get(code, 0)),
          0.0, 0.0, "a", "", None, None)
         for code, (team, pos, value, name) in latest.items()])
    db.commit()


def replay_season(src, season, min_history=3, verbose=True, part=(0, 1)):
    """{gw: {code: ds projection}} for every replayable gameweek of a season.

    ``part=(i, n)`` replays every n-th gameweek starting at the i-th. Each one
    rebuilds ``elements`` from scratch, so they are independent of each other.
    """
    db, rows = season_db(src, season)
    gws = sorted({r[1] for r in rows})
    out = {}
    try:
        for gw in gws:
            before = sum(1 for g in gws if g < gw)
            if before < min_history or before % part[1] != part[0]:
                continue
            set_elements(db, rows, gw)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    got = D.replay_gw(db, gw)
            except (RuntimeError, KeyError, ValueError) as exc:
                if verbose:
                    print(f"  {season} GW{gw}: {exc}", file=sys.stderr)
                continue
            if got:
                out[gw] = {r["id"]: r["proj"] for r in got}
    finally:
        db.close()
    if verbose:
        print(f"  {season}: {len(out)} gameweeks", flush=True)
    return out


def _replay_part(args):
    season, min_history, part = args
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        return season, replay_season(con, season, min_history, False, part)
    finally:
        con.close()


def replay_parallel(seasons, min_history, jobs):
    """{(season, gw): projections}, spread over ``jobs`` processes."""
    parts = [(s, min_history, (i, jobs)) for s in seasons for i in range(jobs)]
    out = {}
    with ProcessPoolExecutor(jobs) as pool:
        for season, weeks in pool.map(_replay_part, parts):
            out.update({(season, gw): proj for gw, proj in weeks.items()})
    for s in seasons:
        print(f"  {s}: {sum(1 for k in out if k[0] == s)} gameweeks", flush=True)
    return out


def paired_report(cases, ds, name="ds_model"):
    """Both models on identical rows: the shipped projection's own case set."""
    ship_all, ds_all, act_all, played, tops, caps = [], [], [], [], {}, {}
    n_cases = 0
    for case in cases:
        d = ds.get((case["season"], case["gw"]))
        if d is None:
            continue
        n_cases += 1
        sp = BH.project(case)
        rows = []
        for e in case["elements"]:
            eid = e["id"]
            a, mins = case["actual"].get(eid, (0, 0))
            rows.append((sp.get(eid, 0.0), d.get(eid, 0.0), a, mins > 0))
        ship_all += [r[0] for r in rows]
        ds_all += [r[1] for r in rows]
        act_all += [r[2] for r in rows]
        played += [r[3] for r in rows]
        for k, who in ((0, "shipped"), (1, name)):
            top = sorted(rows, key=lambda r: -r[k])[:10]
            tops.setdefault(who, []).append(B.mean([r[2] for r in top]))
            caps.setdefault(who, []).append(max(rows, key=lambda r: r[k])[2])

    print(f"\n{n_cases} gameweeks, {len(act_all)} player-gameweeks, identical rows\n")
    print(f"{'model':<10}{'RMSE':>8}{'MAE':>8}{'MAEpl':>8}{'rho':>7}"
          f"{'rho(pl)':>9}{'top10':>8}{'cap':>7}")
    for who, pred in (("shipped", ship_all), (name, ds_all)):
        pp = [p for p, f in zip(pred, played) if f]
        ap = [a for a, f in zip(act_all, played) if f]
        print(f"{who:<10}{B.rmse(pred, act_all):>8.4f}{B.mae(pred, act_all):>8.3f}"
              f"{B.mae(pp, ap):>8.3f}{B.spearman(pred, act_all):>7.3f}"
              f"{B.spearman(pp, ap):>9.3f}{B.mean(tops[who]):>8.2f}"
              f"{B.mean(caps[who]):>7.2f}")

    print(f"\n{name} minus shipped (negative = {name} better on error):")
    for label, f in (("MSE", lambda x: x * x), ("MAE", abs)):
        e_ds = [f(p - a) for p, a in zip(ds_all, act_all)]
        e_sh = [f(p - a) for p, a in zip(ship_all, act_all)]
        d, lo, hi, pw = B.bootstrap_diff(e_ds, e_sh)
        print(f"  {label:<4} {d:+.4f}  95% CI [{lo:+.4f}, {hi:+.4f}]  "
              f"P(better)={pw:.3f}")
    # per-gameweek decision metrics: positive = the other model better
    for label, key in (("top-10 mean actual", tops), ("captain points", caps)):
        diffs = [a - b for a, b in zip(key[name], key["shipped"])]
        d, lo, hi, pw = B.bootstrap_diff([-x for x in diffs], [0.0] * len(diffs))
        print(f"  {label:<19} {-d:+.3f}  95% CI [{-hi:+.3f}, {-lo:+.3f}]  "
              f"P(better)={pw:.3f}")

    print("\nCalibration (actual - projected) by projection bin:")
    print(f"{'bin':<8}{'shipped':>10}{name:>10}")
    edges = [0, 1, 2, 3, 4, 5, 6, 8, 99]
    for lo, hi in zip(edges, edges[1:]):
        cells = []
        for pred in (ship_all, ds_all):
            grp = [(p, a) for p, a in zip(pred, act_all) if lo <= p < hi]
            cells.append(f"{B.mean([a - p for p, a in grp]):>+8.2f}({len(grp)})"
                         if len(grp) >= 20 else f"{'-':>10}")
        print(f"{lo:>2}-{hi:<5}" + "".join(f"{c:>10}" for c in cells))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--season", action="append", default=None)
    ap.add_argument("--min-history", type=int, default=3)
    ap.add_argument("--no-replay", action="store_true",
                    help="skip the decision replay")
    ap.add_argument("--min-gain", type=float, default=R.DEFAULT_MIN_GAIN)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2),
                    help="processes for the ds_model replay")
    a = ap.parse_args()

    con = sqlite3.connect(DB)
    counts = dict(con.execute(
        "SELECT season, COUNT(DISTINCT gw) FROM player_gw_hist GROUP BY season"))
    seasons = a.season or sorted(s for s, n in counts.items()
                                 if n >= 30 and s in BH.XG_SEASONS)
    print(f"ds_model replay: {', '.join(seasons)}", flush=True)
    ds = replay_parallel(seasons, a.min_history, a.jobs)
    cases = BH.build_cases(con, seasons, min_history=a.min_history,
                           verbose=False, xg_weight=1.0)
    prices = R.load_prices(con, seasons) if not a.no_replay else None
    con.close()

    paired_report(cases, ds)

    if not a.no_replay:
        cases = [c for c in cases if (c["season"], c["gw"]) in ds]
        print(f"\ndecision replay ({len(cases)} gameweeks, threshold "
              f"+{a.min_gain:.1f}): shipped vs ds_model, same machinery",
              flush=True)
        ship = R.replay(cases, prices, seasons,
                        lambda c: BH.project(c, form_blend=F.FORM_BLEND), a.min_gain)
        dsr = R.replay(cases, prices, seasons,
                       lambda c: ds[(c["season"], c["gw"])], a.min_gain)
        oracle = R.oracle_and_field(cases)
        print("(the 'model' column is ds_model, the 'last-3' column is the "
              "shipped model)\n")
        R.report(R.summarise(seasons, dsr, ship, oracle,
                             BH.resolve_holdout("auto", seasons)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
