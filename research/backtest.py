#!/usr/bin/env python3
"""Walk-forward backtest of the player projection.

The team ratings model already has an honest backtest (research/FINDINGS.md,
research/odds_vs_fdr.py). The thing that actually decides your captain, your
transfers and your chips -- the *player* projection -- never did. This does it
the only way that counts: replay every finished gameweek using information that
existed before its deadline, and score the projection against what the players
actually scored.

    python3 research/backtest.py                # every replayable gameweek
    python3 research/backtest.py --from 4 --to 7
    python3 research/backtest.py --csv          # per-gameweek table as CSV

No leakage: for a target gameweek t the model sees

    player stats      player_gw   WHERE gw < t
    team ratings      fixtures    WHERE event < t AND finished = 1
    this week's games fixtures    WHERE event = t   (fixtures are known in advance)

It reuses the live projection formula (projection.project_with) rather
than re-implementing it, so the backtest measures the model you actually use.

Baselines: last-3-gameweek mean points, and season points-per-game. Both are
leak-free in the same way. If the projection cannot beat "he scored 6, 6, 5
lately", the fixture multiplier is not earning its keep.

Note: injury/availability is not reconstructable historically, so this replay
assumes everyone available. Treat the absolute numbers as an upper bound and
compare *ranking* skill (Spearman, top-N precision) between models.
"""
from __future__ import annotations

import argparse
import math
import os
import sqlite3
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.path.join(ROOT, "fpl.db")
sys.path.insert(0, HERE)

import projection as F  # noqa: E402
import squad as S  # noqa: E402
from odds_vs_fdr import Ratings  # noqa: E402


# ------------------------------------------------------------------ statistics
def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def ranks(xs):
    """Average ranks, ties shared (needed for Spearman on lots of 0-point rows)."""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            out[order[k]] = avg
        i = j + 1
    return out


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return float("nan")
    mx, my = mean(xs), mean(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return cov / (sx * sy) if sx and sy else float("nan")


def spearman(xs, ys):
    return pearson(ranks(xs), ranks(ys))


def rmse(pred, actual):
    return math.sqrt(mean([(p - a) ** 2 for p, a in zip(pred, actual)]))


def mae(pred, actual):
    return mean([abs(p - a) for p, a in zip(pred, actual)])


def bootstrap_diff(err_a, err_b, iters=2000, seed=7):
    """95% CI for mean(err_a) - mean(err_b). Negative => a is better."""
    d = np.asarray(err_a, dtype=float) - np.asarray(err_b, dtype=float)
    n = len(d)
    if n < 30:
        return mean(list(d)), float("nan"), float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    boots = np.sort([d[rng.integers(0, n, n)].mean() for _ in range(iters)])
    return float(d.mean()), float(boots[int(0.025 * iters)]), \
        float(boots[int(0.975 * iters)]), float((boots < 0).mean())


# ------------------------------------------------------------------------ data
def load_fixtures(con):
    return [
        {"event": e, "team_h": h, "team_a": a, "team_h_score": hs,
         "team_a_score": as_, "finished": bool(f)}
        for e, h, a, hs, as_, f in con.execute(
            "SELECT event, team_h, team_a, team_h_score, team_a_score, finished "
            "FROM fixtures ORDER BY event, id")
    ]


def short_names(con):
    return dict(con.execute("SELECT id, short_name FROM teams"))


def snapshot_before(con, gw):
    """Season-to-date player totals from gameweeks strictly before ``gw``.

    This is the leak-free equivalent of the bootstrap ``elements`` payload the
    live projection reads. A player with no rows yet gets 0 minutes and is
    projected to 0 rather than guessed from nothing. ``form`` is the last five
    gameweeks, matching what the live bootstrap publishes.
    """
    hist = {}
    for eid, pts in con.execute(
            "SELECT element_id, total_points FROM player_gw WHERE gw < ? "
            "ORDER BY element_id, gw", (gw,)):
        hist.setdefault(eid, []).append(pts)
    form = {eid: mean(v[-5:]) for eid, v in hist.items()}

    club = F.gw_club(con)
    rows = con.execute(
        # the club at the time (latest gameweek before t), not today's
        f"SELECT p.element_id, COALESCE((SELECT {club} FROM player_gw p "
        "  WHERE p.element_id = e.id AND p.gw < ? ORDER BY p.gw DESC LIMIT 1), "
        "  e.team_id), e.element_type, "
        "       COALESCE(SUM(p.total_points), 0), COALESCE(SUM(p.minutes), 0) "
        "FROM player_gw p JOIN elements e ON e.id = p.element_id "
        "WHERE p.gw < ? GROUP BY p.element_id", (gw, gw)).fetchall()
    return [{"id": i, "team": t, "element_type": pos, "total_points": pts,
             "minutes": mins, "status": "a", "chance_of_playing_next_round": None,
             "form": form.get(i, 0.0)}
            for i, t, pos, pts, mins in rows]


def team_games_before(con, gw):
    out = {}
    for h, a in con.execute(
            "SELECT team_h, team_a FROM fixtures WHERE finished = 1 AND event < ?", (gw,)):
        out[h] = out.get(h, 0) + 1
        out[a] = out.get(a, 0) + 1
    return out


def actuals(con, gw):
    return {i: (pts, mins) for i, pts, mins in con.execute(
        "SELECT element_id, total_points, minutes FROM player_gw WHERE gw = ?", (gw,))}


def last3_before(con, gw):
    """Mean points over the player's last up-to-3 gameweeks before ``gw``."""
    hist = {}
    for eid, pts in con.execute(
            "SELECT element_id, total_points FROM player_gw WHERE gw < ? "
            "ORDER BY element_id, gw", (gw,)):
        hist.setdefault(eid, []).append(pts)
    return {eid: mean(v[-3:]) for eid, v in hist.items()}


def ratings_before(con, short, gw, xg=None, half_life=None):
    """Maher-style ratings fitted on finished matches before ``gw`` only.

    Fitted on expected goals when the database has them, so this backtest
    grades the same model the live path runs. ``xg`` maps fixture id to
    (xg_home, xg_away); fixtures without an entry fall back to goals.

    ``half_life`` expires older matches within the season (see
    ``odds_vs_fdr.Ratings``); ``None`` uses the shipped default and ``0``
    disables decay for comparison.
    """
    rat = Ratings() if half_life is None else Ratings(half_life=half_life)
    if xg is None:
        xg = F.team_xg_by_fixture(con) if F.USE_XG else {}
    for fid, h, a, hs, as_ in con.execute(
            "SELECT id, team_h, team_a, team_h_score, team_a_score FROM fixtures "
            "WHERE finished = 1 AND event < ? ORDER BY event, id", (gw,)):
        if h not in short or a not in short:
            continue
        gh, ga = float(hs), float(as_)
        pair = xg.get(fid) if xg else None
        if pair is not None:
            gh, ga = pair
        rat.update(short[h], short[a], gh, ga)
    return rat


# ------------------------------------------------------------------- one replay
def replay(con, fixtures, short, gw, xg=None):
    elements = snapshot_before(con, gw)
    games = team_games_before(con, gw)
    if sum(1 for e in elements if e["minutes"] > 0) < 50:
        return None

    rat = ratings_before(con, short, gw, xg=xg)
    proj, *_ = F.project_with(rat, short, elements, fixtures, gw, team_games=games)

    act = actuals(con, gw)
    if len(act) < 50:
        return None

    last3 = last3_before(con, gw)
    played = {eid: pts for eid, (pts, mins) in act.items() if mins > 0}

    # positional mean of the last-3 baseline, so players with no history are
    # treated fairly rather than scored as a zero.
    by_pos = {}
    for e in elements:
        if e["id"] in last3:
            by_pos.setdefault(e["element_type"], []).append(last3[e["id"]])
    pos_last3 = {p: mean(v) for p, v in by_pos.items()}

    rows = []
    for e in elements:
        eid = e["id"]
        if e["minutes"] <= 0:
            continue
        rows.append({
            "id": eid,
            "pos": e["element_type"],
            "proj": proj.get(eid, 0.0),
            "last3": last3.get(eid, pos_last3.get(e["element_type"], 0.0)),
            "ppg": e["total_points"] / max(games.get(e["team"], 1), 1),
            "actual": act.get(eid, (0, 0))[0],
            "played": eid in played,
        })
    return rows if len(rows) >= 50 else None


def walk_forward(con, start=None, end=None, min_history=3):
    """Replay every target gameweek.

    Returns ``rows`` ({gameweek: `replay` rows}), ``skipped`` (gameweeks without
    enough history) and ``xg`` (how many fixtures the ratings had xG for)."""
    fixtures, short = load_fixtures(con), short_names(con)
    gws = [g for (g,) in con.execute("SELECT DISTINCT gw FROM player_gw ORDER BY gw")]
    xg = F.team_xg_by_fixture(con) if F.USE_XG else {}
    out = {"rows": {}, "skipped": [], "xg": len(xg)}
    if not gws:
        return out
    start = min(gws) + min_history if start is None else start
    end = max(gws) if end is None else end
    for gw in (g for g in gws if start <= g <= end):
        rows = replay(con, fixtures, short, gw, xg=xg)
        if rows is None:
            out["skipped"].append(gw)
        else:
            out["rows"][gw] = rows
    return out


# --------------------------------------------------------------------- metrics
MODELS = {"projection": "proj", "last-3 avg": "last3", "pts/game": "ppg"}
BINS = [0, 1, 2, 3, 4, 5, 6, 8, 99]              # projected points
SCORES = [-99, 1, 3, 6, 10, 999]                 # actual points, for `spread`
MIN_BIN = 20                                     # player-gameweeks


def flat(per_gw):
    return [r for rows in per_gw.values() for r in rows]


def score(rows, key="proj"):
    """Error and rank correlation of one prediction over ``rows``."""
    pred, act = [r[key] for r in rows], [r["actual"] for r in rows]
    playing = [r for r in rows if r["played"]]
    return {"rmse": rmse(pred, act), "mae": mae(pred, act), "rho": spearman(pred, act),
            "rho_played": spearman([r[key] for r in playing],
                                   [r["actual"] for r in playing])}


def paired(err_a, err_b):
    d, lo, hi, p = bootstrap_diff(err_a, err_b)
    return {"diff": d, "lo": lo, "hi": hi, "p": p}


def errors(rows, key="proj"):
    return [abs(r[key] - r["actual"]) for r in rows]


def by_bin(rows):
    """[(low, high, rows)] by projected points, leaving out bins that are too small."""
    bins = [(lo, hi, [r for r in rows if lo <= r["proj"] < hi])
            for lo, hi in zip(BINS, BINS[1:])]
    return [b for b in bins if len(b[2]) >= MIN_BIN]


def metrics(per_gw):
    """Everything `evaluate` prints, and what the dashboard charts."""
    rows, weeks = flat(per_gw), []
    for gw, week in per_gw.items():
        cap = max(week, key=lambda r: r["proj"])
        below = sum(1 for r in week if r["actual"] < cap["actual"])
        top = sorted(week, key=lambda r: -r["proj"])[:10]
        weeks.append({"gw": gw, "n": len(week),
                      "models": {name: score(week, key) for name, key in MODELS.items()},
                      "top10": mean([r["actual"] for r in top]),
                      "field": mean([r["actual"] for r in week]),
                      "captain": cap["id"], "cap": cap["actual"],
                      "cap_pct": 100.0 * below / max(len(week) - 1, 1)})
    err = errors(rows)
    positions = []
    for pos in (S.GK, S.DEF, S.MID, S.FWD):
        grp = [r for r in rows if r["pos"] == pos]
        if grp:
            positions.append({"pos": pos, "n": len(grp),
                              "proj": mean([r["proj"] for r in grp]),
                              "actual": mean([r["actual"] for r in grp])})
    return {
        "n": len(rows), "weeks": weeks,
        "models": {name: score(rows, key) for name, key in MODELS.items()},
        # does the projection beat the baselines per player, not just in total?
        "versus": {name: paired(err, errors(rows, key))
                   for name, key in MODELS.items() if key != "proj"},
        "calibration": [{"lo": lo, "hi": hi, "n": len(grp),
                         "proj": mean([r["proj"] for r in grp]),
                         "actual": mean([r["actual"] for r in grp]),
                         # how many scored within each band of SCORES
                         "spread": [sum(a <= r["actual"] < b for r in grp)
                                    for a, b in zip(SCORES, SCORES[1:])]}
                        for lo, hi, grp in by_bin(rows)],
        "positions": positions,
        # captaincy, the decision the whole model exists to get right
        "captaincy": {"points": mean([w["cap"] for w in weeks]),
                      "field": mean([w["field"] for w in weeks]),
                      "uplift": mean([w["cap"] - w["field"] for w in weeks]),
                      "percentile": mean([w["cap_pct"] for w in weeks])}}


def compare(per_gw, other):
    """The absolute error of ``per_gw`` less that of ``other``, on the player-gameweeks
    both projected. Negative means ``per_gw`` is better."""
    a, b = ({(gw, r["id"]): r for gw, rows in side.items() for r in rows}
            for side in (per_gw, other))
    shared = [k for k in a if k in b]
    return {"n": len(shared), **paired(errors([a[k] for k in shared]),
                                       errors([b[k] for k in shared]))}


# ------------------------------------------------------------------- reporting
def evaluate(per_gw):
    got = metrics(per_gw)
    print(f"\n{'GW':>3}{'n':>5}{'RMSE':>7}{'MAE':>7}{'rho':>7}{'rho(11)':>8}"
          f"{'top10proj':>11}{'field':>7}{'cap':>7}{'cap%ile':>9}")
    for w in got["weeks"]:
        m = w["models"]["projection"]
        print(f"{w['gw']:>3}{w['n']:>5}{m['rmse']:>7.2f}{m['mae']:>7.2f}"
              f"{m['rho']:>7.3f}{m['rho_played']:>8.3f}"
              f"{w['top10']:>11.2f}{w['field']:>7.2f}"
              f"{w['cap']:>7.0f}{w['cap_pct']:>9.0f}")

    print("\n=== Pooled over every replayed gameweek "
          f"({got['n']} player-gameweeks) ===")
    print(f"{'model':<10}{'RMSE':>7}{'MAE':>7}{'rho':>7}{'rho(played)':>13}")
    for name, m in got["models"].items():
        print(f"{name:<10}{m['rmse']:>7.2f}{m['mae']:>7.2f}"
              f"{m['rho']:>7.3f}{m['rho_played']:>13.3f}")
    for name, v in got["versus"].items():
        verdict = "better" if v["diff"] < 0 else "worse"
        print(f"  vs {name:<10} MAE diff {v['diff']:+.4f}  "
              f"95% CI [{v['lo']:+.4f}, {v['hi']:+.4f}]"
              f"  P(model better)={v['p']:.3f}  -> {verdict}")

    print("\n=== Calibration: does a projection of 2 mean 2 points? ===")
    print(f"{'bin':<12}{'n':>7}{'pred':>8}{'actual':>8}{'bias':>8}")
    for b in got["calibration"]:
        print(f"{b['lo']:>2}-{b['hi']:<9}{b['n']:>7}{b['proj']:>8.2f}{b['actual']:>8.2f}"
              f"{b['actual'] - b['proj']:>+8.2f}")

    print("\n=== Bias by position (actual - projected) ===")
    for p in got["positions"]:
        print(f"  {S.POS_NAME[p['pos']]:<4} n={p['n']:>5}  proj {p['proj']:>5.2f}  "
              f"actual {p['actual']:>5.2f}  bias {p['actual'] - p['proj']:>+5.2f}")

    if got["weeks"]:
        c = got["captaincy"]
        print("\n=== Captaincy (top-projection player each week) ===")
        print(f"  mean captain points      {c['points']:.2f}")
        print(f"  mean field points        {c['field']:.2f}")
        print(f"  captain uplift           {c['uplift']:+.2f} pts/wk")
        print(f"  mean captain percentile  {c['percentile']:.0f}% of the field")
        print("  (a real captain choice also weighs ownership and ceiling, not just mean)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", type=int, default=None)
    ap.add_argument("--to", dest="end", type=int, default=None)
    ap.add_argument("--min-history", type=int, default=3,
                    help="skip gameweeks with fewer prior gameweeks than this")
    a = ap.parse_args()

    if not os.path.exists(DB):
        print(f"no {DB} -- run python3 research/build_db.py", file=sys.stderr)
        return 1
    con = sqlite3.connect(DB)
    got = walk_forward(con, a.start, a.end, a.min_history)
    con.close()
    if got["xg"]:
        print(f"ratings fitted on xG for {got['xg']} finished fixtures")
    for gw in got["skipped"]:
        print(f"  GW{gw}: not enough history, skipped", file=sys.stderr)
    per_gw = got["rows"]
    if not per_gw:
        print("nothing to replay -- run ./weekly data first", file=sys.stderr)
        return 1

    print(f"replaying GW{min(per_gw)}-{max(per_gw)}: projections built only from "
          f"data before each deadline")
    evaluate(per_gw)
    print("\nCaveat: availability (injury/news) cannot be reconstructed from the "
          "archive, so\nthis replay assumes everyone is fit. Ranking skill is the "
          "meaningful comparison.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
