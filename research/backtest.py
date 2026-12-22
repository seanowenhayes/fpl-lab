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
    import random
    rng = random.Random(seed)
    d = [a - b for a, b in zip(err_a, err_b)]
    n = len(d)
    if n < 30:
        return mean(d), float("nan"), float("nan"), float("nan")
    boots = sorted(mean([d[rng.randrange(n)] for _ in range(n)]) for _ in range(iters))
    return mean(d), boots[int(0.025 * iters)], boots[int(0.975 * iters)], \
        sum(1 for b in boots if b < 0) / iters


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
    out = {}
    for eid, pts in con.execute(
            "SELECT element_id, total_points FROM player_gw p WHERE gw < ? "
            "AND (SELECT COUNT(*) FROM player_gw q WHERE q.element_id = p.element_id "
            "     AND q.gw < ? AND q.gw >= p.gw) <= 3", (gw, gw)):
        out.setdefault(eid, []).append(pts)
    return {eid: mean(v) for eid, v in out.items()}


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


# ------------------------------------------------------------------- reporting
def evaluate(all_rows, per_gw):
    print(f"\n{'GW':>3}{'n':>5}{'RMSE':>7}{'MAE':>7}{'rho':>7}{'rho(11)':>8}"
          f"{'top10proj':>11}{'field':>7}{'cap':>7}{'cap%ile':>9}")
    for gw, rows in per_gw.items():
        proj = [r["proj"] for r in rows]
        act = [r["actual"] for r in rows]
        playing = [r for r in rows if r["played"]]
        n = len(rows)
        top = sorted(rows, key=lambda r: -r["proj"])[:10]
        cap = max(rows, key=lambda r: r["proj"])
        below = sum(1 for r in rows if r["actual"] < cap["actual"])
        pct = 100.0 * below / max(len(rows) - 1, 1)
        print(f"{gw:>3}{n:>5}{rmse(proj, act):>7.2f}{mae(proj, act):>7.2f}"
              f"{spearman(proj, act):>7.3f}"
              f"{spearman([r['proj'] for r in playing], [r['actual'] for r in playing]):>8.3f}"
              f"{mean([r['actual'] for r in top]):>11.2f}{mean(act):>7.2f}"
              f"{cap['actual']:>7.0f}{pct:>9.0f}")

    proj = [r["proj"] for r in all_rows]
    act = [r["actual"] for r in all_rows]
    last3 = [r["last3"] for r in all_rows]
    ppg = [r["ppg"] for r in all_rows]
    playing = [r for r in all_rows if r["played"]]

    print("\n=== Pooled over every replayed gameweek "
          f"({len(all_rows)} player-gameweeks) ===")
    print(f"{'model':<10}{'RMSE':>7}{'MAE':>7}{'rho':>7}{'rho(played)':>13}")
    for name, key in (("projection", "proj"), ("last-3 avg", "last3"), ("pts/game", "ppg")):
        pred = [r[key] for r in all_rows]
        pred_played = [r[key] for r in playing]
        print(f"{name:<10}{rmse(pred, act):>7.2f}{mae(pred, act):>7.2f}"
              f"{spearman(pred, act):>7.3f}"
              f"{spearman(pred_played, [r['actual'] for r in playing]):>13.3f}")

    # does the projection beat the baselines per player, not just in total?
    err_proj = [abs(p - a) for p, a in zip(proj, act)]
    for name, pred in (("last-3 avg", last3), ("pts/game", ppg)):
        err_b = [abs(p - a) for p, a in zip(pred, act)]
        d, lo, hi, pwin = bootstrap_diff(err_proj, err_b)
        verdict = "better" if d < 0 else "worse"
        print(f"  vs {name:<10} MAE diff {d:+.4f}  95% CI [{lo:+.4f}, {hi:+.4f}]"
              f"  P(model better)={pwin:.3f}  -> {verdict}")

    print("\n=== Calibration: does a projection of 2 mean 2 points? ===")
    print(f"{'bin':<12}{'n':>7}{'pred':>8}{'actual':>8}{'bias':>8}")
    edges = [0, 1, 2, 3, 4, 5, 6, 8, 99]
    for lo, hi in zip(edges, edges[1:]):
        grp = [r for r in all_rows if lo <= r["proj"] < hi]
        if len(grp) < 20:
            continue
        p, a = mean([r["proj"] for r in grp]), mean([r["actual"] for r in grp])
        print(f"{lo:>2}-{hi:<9}{len(grp):>7}{p:>8.2f}{a:>8.2f}{a - p:>+8.2f}")

    print("\n=== Bias by position (actual - projected) ===")
    for pos in (S.GK, S.DEF, S.MID, S.FWD):
        grp = [r for r in all_rows if r["pos"] == pos]
        if not grp:
            continue
        p = mean([r["proj"] for r in grp])
        a = mean([r["actual"] for r in grp])
        print(f"  {S.POS_NAME[pos]:<4} n={len(grp):>5}  proj {p:>5.2f}  "
              f"actual {a:>5.2f}  bias {a - p:>+5.2f}")

    # captaincy, the decision the whole model exists to get right
    caps = []
    for gw, rows in per_gw.items():
        cap = max(rows, key=lambda r: r["proj"])
        below = sum(1 for r in rows if r["actual"] < cap["actual"])
        caps.append((cap["actual"], mean([r["actual"] for r in rows]),
                     100.0 * below / max(len(rows) - 1, 1)))
    if caps:
        print("\n=== Captaincy (top-projection player each week) ===")
        print(f"  mean captain points      {mean([c[0] for c in caps]):.2f}")
        print(f"  mean field points        {mean([c[1] for c in caps]):.2f}")
        print(f"  captain uplift           {mean([c[0] - c[1] for c in caps]):+.2f} pts/wk")
        print(f"  mean captain percentile  {mean([c[2] for c in caps]):.0f}% of the field")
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
    fixtures = load_fixtures(con)
    short = short_names(con)
    gws = [g for (g,) in con.execute("SELECT DISTINCT gw FROM player_gw ORDER BY gw")]

    start = a.start if a.start is not None else min(gws) + a.min_history
    end = a.end if a.end is not None else max(gws)
    targets = [g for g in gws if start <= g <= end]

    all_rows, per_gw = [], {}
    xg = F.team_xg_by_fixture(con) if F.USE_XG else {}
    if xg:
        print(f"ratings fitted on xG for {len(xg)} finished fixtures")
    for gw in targets:
        rows = replay(con, fixtures, short, gw, xg=xg)
        if rows is None:
            print(f"  GW{gw}: not enough history, skipped", file=sys.stderr)
            continue
        per_gw[gw] = rows
        all_rows.extend(rows)
    con.close()

    if not all_rows:
        print("nothing to replay -- run ./weekly data first", file=sys.stderr)
        return 1

    print(f"replaying GW{min(per_gw)}-{max(per_gw)}: projections built only from "
          f"data before each deadline")
    evaluate(all_rows, per_gw)
    print("\nCaveat: availability (injury/news) cannot be reconstructed from the "
          "archive, so\nthis replay assumes everyone is fit. Ranking skill is the "
          "meaningful comparison.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
