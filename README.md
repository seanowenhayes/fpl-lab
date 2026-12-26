# FPL Lab

[![tests](https://github.com/seanowenhayes/fpl-lab/actions/workflows/tests.yml/badge.svg)](https://github.com/seanowenhayes/fpl-lab/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
[![MIT licence](https://img.shields.io/badge/licence-MIT-green)](LICENSE)

Projects every Premier League player's points, then uses integer programming to
choose a line-up, captain and transfers for my
[Fantasy Premier League](https://fantasy.premierleague.com) team. The advice is
tested by replaying past seasons under the real rules of the game, and shown in a
local dashboard.

![Overview page: deadline, bank and chips, the model's best XI on a pitch, the transfer verdict and the captain](docs/images/overview.png)

## Does it work?

Two questions, tested separately, because a better forecast does not always mean a
better decision.

**Are the forecasts better than simple averages?** Yes. Over five seasons and 84,839
player-gameweeks, using only what was known before each deadline:

| | RMSE | MAE | rank correlation |
|---|---|---|---|
| **projection** | **2.49** | **1.50** | **0.571** |
| last-three-game average | 2.76 | 1.65 | 0.544 |
| points per game | 2.61 | 1.65 | 0.480 |

Its MAE beats the last-three average by 0.147, 95% CI [0.139, 0.156].

**Does it pick better teams?** The replay plays 105 past gameweeks with real budgets,
prices, transfer limits and automatic substitutions:

| points per gameweek | all three seasons | 2025-26, held out |
|---|---|---|
| last-three averages, one-week rule | 53.40 | 50.64 |
| projection, one-week rule | 56.32 | 54.51 |
| **projection, five-week planner** (in use) | **57.26** | **55.34** |

The planner's lead over the one-week rule is +0.94, 95% CI [-0.45, +2.37], so it is
not conclusive. Past injury news is not available, so every replay assumes players
were fit. Trust the differences, not the totals.

### What I learned

- **Better forecasts did not give provably better decisions.** Boosted trees and a
  neural network clearly beat my hybrid model on error, but not in the replay. They
  give no advice; the trees and the hybrid are on live trial instead.
- **The replay itself was wrong once.** It allowed illegal transfers. I fixed it,
  corrected the figures and
  [listed the claims I had to withdraw](research/FINDINGS.md#claims-withdrawn).
- **Betting odds were only slightly better than a simple ratings model** at predicting
  clean sheets, and fitting the ratings on expected goals closed the gap.

Every experiment, including the failures, is in
[research/FINDINGS.md](research/FINDINGS.md).

## How it works

```mermaid
flowchart LR
    API[FPL API] --> DB[(SQLite)]
    ODDS[Match results<br/>and odds] --> DB
    HIST[Past seasons] --> DB
    EXT[Chrome extension<br/>my squad] --> PLAN
    DB --> PROJ[Projection<br/>team ratings × player rates]
    PROJ --> PLAN[Planner<br/>integer program]
    PLAN --> UI[Dashboard and CLI]
    PLAN --> J[(Journal)]
    J --> REVIEW[Review<br/>advice vs actual]
    PROJ --> TEST[Backtest<br/>and replay]
    PLAN --> TEST
```

1. **Projection.** Team attack and defence ratings, fitted on expected goals, give each
   fixture a goal expectancy and clean-sheet chance. Player rates are shrunk towards the
   average for their position, then adjusted for minutes, fixture, form and availability.
2. **Planner.** A mixed-integer program (SciPy's HiGHS solver) plans five gameweeks at
   once within budget, squad and club limits. Only this week's move is advice.
3. **Journal.** An append-only record of the advice given before each deadline, so it can
   be scored later without hindsight.

[docs/methodology.md](docs/methodology.md) has the detail.

## The dashboard

| Fixtures by expected goals | Price against projection |
|---|---|
| ![Heatmap of expected goals for each club over eight gameweeks](docs/images/fixtures.png) | ![Scatter plot of player price against projected points](docs/images/players.png) |

The Model lab tests the projection on the current season:

![Model lab: error against simple baselines with confidence intervals, and a calibration chart](docs/images/model-lab.png)

## Try it

You need Python 3.12.

```bash
git clone https://github.com/seanowenhayes/fpl-lab.git
cd fpl-lab
pip install -r requirements.txt
./weekly data     # builds the database from public data
./weekly ui       # opens http://localhost:8501
```

This starts with my team. For yours, change `entry_id` in `.fpl.json` to the number in
the address of your FPL Points page. The Players, Fixtures and Model lab pages need no
login. Pages about your own squad need a snapshot from a logged-in browser, which the
[Chrome extension](docs/usage.md#refreshing-your-team-from-chrome) sends.

```bash
./weekly              # this week's full analysis in the terminal
./weekly backtest     # test the forecasts on this season
./sql "SELECT web_name, team, opponent, proj FROM v_captain_top LIMIT 10"
./test                # run the tests; they need no network
```

## Project layout

| | |
|---|---|
| `research/` | projection, planner, backtests, experiments and database build |
| `ui/` | Streamlit dashboard, background jobs and the extension's local receiver |
| `extension/` | Chrome extension that sends my squad to the dashboard |
| `tests/` | test suite, including checks that backtests never see the future |
| `.agents/skills/` | [FPL skills](docs/agent-skills.md) for AI coding agents |
| `docs/` | [usage](docs/usage.md), [methodology](docs/methodology.md) and the [dashboard plan](docs/ui-plan.md) |

Built with Python, NumPy, SciPy, pandas, SQLite, Streamlit and Plotly.

## Credits

- Past player data: [vaastav/Fantasy-Premier-League](https://github.com/vaastav/Fantasy-Premier-League)
- Match results and odds: [football-data.co.uk](https://www.football-data.co.uk)
- Related projects: [AIrsenal](https://github.com/alan-turing-institute/AIrsenal) and
  [open-fpl-solver](https://github.com/solioanalytics/open-fpl-solver)

The code is under the [MIT licence](LICENSE). The data belongs to its providers and is
not included. This project is not affiliated with the Premier League.
