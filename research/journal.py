#!/usr/bin/env python3
"""Keep what each gameweek looked like before its deadline, then review it.

    python3 research/journal.py review          # latest finished gameweek
    python3 research/journal.py review 17
    python3 research/journal.py review --all    # every recorded gameweek
    python3 research/journal.py status

`fpl.db` is rebuilt from scratch and only knows today. Injury news, prices,
projections and the advice given are gone a week later, and no archive has them.
`journal.db` is append-only and nothing rebuilds it. Do not delete it: it is the
only file here that cannot be regenerated.

Written by `./weekly data` and `./weekly install` (players, projections, your
squad) and by `./weekly` (advice). Every row carries the time it was written.
The review reads the last record *before* the deadline, so nothing learned
afterwards can leak into it.

Your own team comes from FPL's public picks endpoint once the gameweek starts,
which is what you really fielded, chip and hits included.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
JOURNAL = os.path.join(ROOT, "journal.db")
sys.path.insert(0, HERE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    ts TEXT, gw INTEGER, element INTEGER, price INTEGER, status TEXT,
    chance INTEGER, news TEXT, selected REAL, form REAL,
    PRIMARY KEY (ts, element));
CREATE TABLE IF NOT EXISTS projections (
    ts TEXT, gw INTEGER, element INTEGER, event INTEGER, proj REAL,
    PRIMARY KEY (ts, element, event));
CREATE TABLE IF NOT EXISTS trial_projections (
    ts TEXT, gw INTEGER, model TEXT, element INTEGER, event INTEGER, proj REAL,
    PRIMARY KEY (ts, model, element, event));
CREATE TABLE IF NOT EXISTS squads (
    ts TEXT, gw INTEGER, snapshot TEXT, PRIMARY KEY (ts));
CREATE TABLE IF NOT EXISTS advice (
    ts TEXT, gw INTEGER, kind TEXT, body TEXT, PRIMARY KEY (ts, kind));
CREATE TABLE IF NOT EXISTS entry_picks (
    gw INTEGER PRIMARY KEY, body TEXT);
"""


def connect(path=None):
    con = sqlite3.connect(path or JOURNAL, timeout=30)
    con.executescript(SCHEMA)
    return con


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def next_gw(events):
    return next((e["id"] for e in events if e.get("is_next")), None)


# -------------------------------------------------------------------- writing
def record_state(con, boot, projections, snapshot=None, ts=None, trials=None):
    """One pre-deadline picture. ``projections`` is {event: {element: points}}, and
    ``trials`` {model: the same} for models that give no advice yet."""
    gw = next_gw(boot["events"])
    if gw is None:
        return None
    ts = ts or now()

    def real(v):
        return float(v) if v not in (None, "") else None
    with con:
        con.executemany("INSERT INTO players VALUES (?,?,?,?,?,?,?,?,?)", [
            (ts, gw, e["id"], e["now_cost"], e["status"],
             e.get("chance_of_playing_next_round"), e.get("news") or None,
             real(e.get("selected_by_percent")), real(e.get("form")))
            for e in boot["elements"]])
        con.executemany("INSERT INTO projections VALUES (?,?,?,?,?)", [
            (ts, gw, i, event, round(p, 4))
            for event, proj in projections.items() for i, p in proj.items() if p > 0])
        con.executemany("INSERT INTO trial_projections VALUES (?,?,?,?,?,?)", [
            (ts, gw, model, i, event, round(p, 4))
            for model, weeks in (trials or {}).items()
            for event, proj in weeks.items() for i, p in proj.items() if p > 0])
        if snapshot:
            con.execute("INSERT INTO squads VALUES (?,?,?)",
                        (ts, gw, json.dumps(snapshot)))
    return gw


def record_advice(kind, gw, body, con=None, ts=None):
    """Store one tool's advice. Only `./weekly` records (it sets FPL_JOURNAL),
    so trying other flags by hand does not overwrite what you were told."""
    if con is None and not os.environ.get("FPL_JOURNAL"):
        return
    own = con is None
    con = con or connect()
    with con:
        con.execute("INSERT INTO advice VALUES (?,?,?,?)",
                    (ts or now(), gw, kind, json.dumps(body)))
    if own:
        con.close()


# -------------------------------------------------------------------- reading
def instant(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def advice_before(con, kind, gw, deadline):
    """The last advice of ``kind`` for ``gw`` written before its deadline."""
    rows = [(instant(ts), body) for ts, body in con.execute(
        "SELECT ts, body FROM advice WHERE kind = ? AND gw = ?", (kind, gw))]
    rows = [r for r in rows if r[0] < instant(deadline)]
    return json.loads(max(rows)[1]) if rows else None


def trial_scores(con, db, model="hybrid"):
    """A trial model against the shipped one, on what both really forecast.

    One dict per finished gameweek, from the last record before its deadline that
    holds both: {gw, n, shipped, trial}, each model's RMSE, the mean points of its
    ten highest projections (``top10``) and of its highest (``best``)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'trial_projections'"
                       ).fetchone():
        return []                        # written before trials were recorded
    out = []
    for gw, deadline in deadlines(db).items():
        times = [ts for (ts,) in con.execute(
            "SELECT DISTINCT ts FROM trial_projections WHERE model = ? AND gw = ? "
            "AND event = ?", (model, gw, gw)) if instant(ts) < instant(deadline)]
        if not times:
            continue
        ts = max(times, key=instant)
        sides = {
            "shipped": dict(con.execute("SELECT element, proj FROM projections "
                                        "WHERE ts = ? AND event = ?", (ts, gw))),
            "trial": dict(con.execute(
                "SELECT element, proj FROM trial_projections "
                "WHERE ts = ? AND event = ? AND model = ?", (ts, gw, model)))}
        actual = dict(db.execute(
            "SELECT element_id, total_points FROM player_gw WHERE gw = ?", (gw,)))
        ids = sorted(set(sides["shipped"]) | set(sides["trial"]))
        if not sides["shipped"] or not actual:
            continue
        row = {"gw": gw, "n": len(ids)}
        for side, proj in sides.items():
            top = [actual.get(i, 0) for i in sorted(proj, key=lambda i: -proj[i])[:10]]
            row[side] = {
                "rmse": (sum((proj.get(i, 0.0) - actual.get(i, 0)) ** 2 for i in ids)
                         / len(ids)) ** 0.5,
                "top10": sum(top) / len(top), "best": top[0]}
        out.append(row)
    return out


def score_advised(lineup, actual, pos_of):
    """(points without the armband, captain's extra) for an advised lineup."""
    import decision_replay as R

    def row(i):
        return {"id": i, "pos": pos_of[i]}
    xi, bench = [row(i) for i in lineup["xi"]], [row(i) for i in lineup["bench"]]
    total, _ = R.score_xi(xi, bench, lineup["captain"], lineup.get("vice"), actual)
    base = sum(actual.get(p["id"], (0, 0))[0]
               for p in R.apply_autosubs(xi, bench, actual))
    return base, total - base


def score_yours(picks, actual):
    """The same split from FPL's own multipliers (0 bench, 2 captain, 3 TC)."""
    base = extra = 0
    for p in picks["picks"]:
        pts = actual.get(p["element"], (0, 0))[0]
        base += pts if p["multiplier"] else 0
        extra += pts * max(p["multiplier"] - 1, 0)
    return base, extra


def score_moves(ins, outs, cost, actual):
    def pts(ids):
        return sum(actual.get(i, (0, 0))[0] for i in ids)
    return pts(ins) - pts(outs) - cost


def review(con, gw, deadline, actual, pos_of, picks, transfers):
    """Advice against what you did, for one finished gameweek."""
    out = {"gw": gw, "chip": picks.get("active_chip")}
    out["your_xi"], out["your_captain"] = score_yours(picks, actual)
    mine = [t for t in transfers if t["event"] == gw]
    # a Wildcard or Free Hit rebuild is not a transfer decision to grade
    if out["chip"] not in ("wildcard", "freehit"):
        out["your_moves"] = score_moves(
            [t["element_in"] for t in mine], [t["element_out"] for t in mine],
            picks["entry_history"]["event_transfers_cost"], actual)
    lineup = advice_before(con, "lineup", gw, deadline)
    if lineup:
        out["xi"], out["captain"] = score_advised(lineup, actual, pos_of)
        out["captain_id"] = lineup["captain"]
    moves = advice_before(con, "transfers", gw, deadline)
    if moves is not None:
        out["moves"] = score_moves(moves["in"], moves["out"], 4 * moves["hits"], actual)
    return out


def entry_picks(con, entry, gw):
    row = con.execute("SELECT body FROM entry_picks WHERE gw = ?", (gw,)).fetchone()
    if row:
        return json.loads(row[0])
    from projection import get
    body = get(f"/entry/{entry}/event/{gw}/picks/")
    with con:
        con.execute("INSERT INTO entry_picks VALUES (?,?)", (gw, json.dumps(body)))
    return body


DECISIONS = ("xi", "captain", "moves")          # each has a `your_` twin in a review


def deadlines(db, finished=True):
    """{gameweek: deadline} from `fpl.db`, finished ones only by default."""
    return dict(db.execute("SELECT id, deadline_time FROM events "
                           "WHERE finished = 1 OR ? ORDER BY id", (not finished,)))


def advised(con):
    """The gameweeks that have recorded advice, in order."""
    return [g for (g,) in con.execute("SELECT DISTINCT gw FROM advice ORDER BY gw")]


def reviews(con, db, gws, picks_of, transfers):
    """`review()` for each of these finished gameweeks. ``picks_of(gw)`` gives
    your public picks. Reads both databases and writes to neither."""
    finished = deadlines(db)
    pos_of = dict(db.execute("SELECT id, element_type FROM elements"))
    rows = []
    for g in gws:
        actual = {i: (p, m) for i, p, m in db.execute(
            "SELECT element_id, total_points, minutes FROM player_gw WHERE gw = ?", (g,))}
        rows.append(review(con, g, finished[g], actual, pos_of, picks_of(g), transfers))
    return rows


def totals(rows):
    """{decision: (advice, you, gameweeks)}, over the gameweeks that have both."""
    out = {}
    for r in rows:
        for k in DECISIONS:
            a, b = r.get(k), r.get(f"your_{k}")
            if a is not None and b is not None:
                x, y, n = out.get(k, (0, 0, 0))
                out[k] = (x + a, y + b, n + 1)
    return out


def cmd_review(gw, everything):
    from projection import get
    with open(os.path.join(ROOT, ".fpl.json")) as fh:
        entry = json.load(fh)["entry_id"]
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con = connect()
    finished = deadlines(db)
    if not finished:
        print("no finished gameweek yet")
        return 1
    if everything:
        gws = [g for g in advised(con) if g in finished]
    else:
        gws = [gw or max(finished)]
        if gws[0] not in finished:
            print(f"GW{gws[0]} is not finished in fpl.db -- run ./weekly data after "
                  f"the last match", file=sys.stderr)
            return 1
    if not gws:
        print("no finished gameweek has recorded advice yet: ./weekly records it "
              "each time you run it")
        return 0

    name = dict(db.execute("SELECT id, web_name FROM elements"))
    rows = reviews(con, db, gws, lambda g: entry_picks(con, entry, g),
                   get(f"/entry/{entry}/transfers/"))

    def cell(v):
        return f"{v:>7}" if v is not None else f"{'-':>7}"
    print(f"{'':<6}{'XI':>14}{'captain bonus':>16}{'transfers net':>16}")
    print(f"{'GW':<6}" + f"{'advice':>8}{'you':>6}" * 3 + "  notes")
    for r in rows:
        line = f"{r['gw']:<6}"
        for k in DECISIONS:
            line += f" {cell(r.get(k))}{cell(r.get(f'your_{k}'))[1:]}"
        notes = [r["chip"]] if r["chip"] else []
        if "xi" not in r:
            notes.append("no lineup advice recorded")
        elif r["captain_id"] in name:
            notes.append(f"advised (C) {name[r['captain_id']]}")
        print(line + "  " + ", ".join(notes))
    total = totals(rows)
    if total:
        print("\nadvice minus you: " + ", ".join(
            f"{k} {a - b:+d}" for k, (a, b, _) in total.items()))
    print("Lineup advice is for the squad you held when it was given, before any "
          "transfer.\nOne gameweek is mostly luck; read the running total "
          "(--all) after ten or more.")
    return 0


def cmd_status():
    con = connect()
    for t in ("players", "projections", "trial_projections", "squads", "advice"):
        n, weeks, last = con.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT gw), MAX(ts) FROM {t}").fetchone()
        print(f"{t:<18}{n:>8} rows  {weeks:>2} gameweek(s)  last {last or '-'}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review", help="advice vs your picks vs actual points")
    r.add_argument("gw", type=int, nargs="?")
    r.add_argument("--all", action="store_true")
    sub.add_parser("status")
    a = ap.parse_args()
    return cmd_status() if a.cmd == "status" else cmd_review(a.gw, a.all)


if __name__ == "__main__":
    sys.exit(main())
