# A visual dashboard for the FPL workspace: phased plan

**Goal:** `./weekly ui` opens a local web page where Sean can run every task, see what the model is doing, and click from an overview down to one player.

**How to use this:** nine phases, done in order, one agent per phase. Give the agent "Shared rules" plus its phase. Review and merge each phase before starting the next.

## Shared rules (every agent)
- **Stack:** Python 3.12, Streamlit 1.61.1, Plotly 6.9.0. No JavaScript front end. Localhost only.
- **Layout:** UI code lives in `ui/` (`app.py`, `views/`, `data.py`, `charts.py`, `jobs.py`). Do not name a folder `pages/`: Streamlit would open its files without `app.py`. Models stay in `research/`.
- **One source of numbers:** never copy model logic into `ui/` or parse printed text. Split a script into a function that returns data and a `main()` that prints it. Terminal output must stay identical.
- **Never write to `journal.db` from a page.** Open both databases with `mode=ro`. Do not call `journal.connect()` or `journal.entry_picks()` from a page, because both can write. Keep `record_advice` calls in each script's `main()`.
- **Never delete or rebuild `journal.db`.** It cannot be regenerated. Tests use temporary databases, never the real ones.
- **Never read, show or log `.fpl-session.json`.**
- **Caching:** `projection.get()` has no cache, so wrap API reads in a 5-minute Streamlit cache and clear it after a data job.
- **Missing data:** every page needs a clear message for no snapshot, no `fpl.db`, or an empty table.
- **Charts:** use shared helpers and colours from `ui/charts.py`, with labelled axes, hover details, and light and dark support.
- **Done means:** `./test` passes, new tests cover the phase without network access, and the page was checked in a real browser with no errors. Report anything skipped.
- **Git:** one branch per phase from up-to-date `main`. Do not push or open a pull request unless Sean asks.

## Phase 1: Foundations
- Copy this plan to `docs/ui-plan.md` so later agents have it in the repo.
- Pin Streamlit and Plotly in `requirements.txt`. Add `./weekly ui`, and extend the help text's line range to include it.
- Build the app shell with navigation, `ui/data.py` (read-only database and cached API access), and `ui/charts.py`.
- Split calculation from printing in `lineup.py`, `planner.py`, and the status parts of `refresh_state.py` and `week.py`.
- **Accept when:** the app opens with a basic status page, and those commands print the same output as before for the same inputs.

## Phase 2: Task runner
- Build `ui/jobs.py`: run a fixed list of `./weekly` commands in the background, never free-form shell text.
- Allow one job at a time across all processes, using a file lock. Save logs, status and history under `research/cache/ui/`, which git ignores.
- Build the **Tasks** page: a button per command, its main options, live output, cancel, and history.
- Include the snippet and Install button for refreshing the team by hand.
- `./weekly data` and `install` drop tables while rebuilding, so pages show "rebuilding" instead of reading during those jobs.
- Remove `FPL_JOURNAL` from the job environment; `week.py` sets it itself for real advice.
- **Accept when:** a job survives a page reload, a second job is refused while one runs, and a failed job shows its error.

## Phase 3: Overview and My team
- **Overview:** deadline countdown, bank, free transfers, chips, snapshot age, XI on a pitch, captain, and transfer verdict. Tiles link to detail pages.
- **My team:** your picks against the model's XI, swaps, bench order, projected gap, and a player-by-gameweek heatmap.
- The planner solve must not block the rest of the page; cache its result.
- **Accept when:** XI, captain and verdict match `./weekly lineup` and `./weekly plan`, and viewing adds no rows to `journal.db`.

## Phase 4: Chrome extension
- **Test first, with Sean:** a minimal extension in `extension/` reads `/api/my-team/` on the logged-in FPL site. If FPL blocks it, stop and report; the snippet stays.
- Add a receiver on `127.0.0.1`, started and stopped with `./weekly ui`. The extension's background worker sends the team to it.
- Require a random private key, stored in a git-ignored file and pasted once into the extension's options. Reject wrong keys, unexpected origins or hosts, and oversized requests.
- Validate with the existing `normalise` and `validate`. Install through the Phase 2 runner only if the team changed, ignoring the capture time; otherwise update "last checked".
- Limit permissions to the FPL site and the local receiver. Never read passwords or cookies, and never change anything on FPL.
- **Result of the test:** FPL refuses an ordinary content script (HTTP 403) but answers a script running inside its own page (`"world": "MAIN"`), so `page.js` runs there.
- **Accept when:** visiting FPL updates the dashboard, an unchanged team triggers no rebuild, and bad requests are refused in tests.

## Phase 5: Players and "Why this projection?"
- **Players:** filters, a price-against-projection scatter, and a detail view with points, xG against goals, minutes, and past seasons.
- Join past seasons on `elements.code`, not `id`. Price and projection history comes from `journal.db`, so it starts short.
- Add an optional trace to `projection.project_with` that records each step: base rate, expected minutes, fixture, form, availability, final. Results must not change.
- Show the trace as a waterfall chart, handling double gameweeks and blanks.
- **Accept when:** the steps add up to the stored projection, and existing projection tests pass unchanged.

## Phase 6: Fixtures and teams
- A team-by-gameweek grid, switchable between expected goals, clean-sheet chance, and FPL difficulty.
- Attack and defence ratings chart, and a team view with xG for and against over time. Link to that team's players.
- **Accept when:** double and blank gameweeks show correctly, and values match `team_fixture_proj`.

## Phase 7: Transfers and chips
- Split calculation from printing in `transfers.py`, `chip_calendar.py`, `wildcard.py` and `barry_upgrade.py`.
- Show the five-week plan against holding, alternative moves, chip timing, wildcard squad, and bench upgrades.
- Offer horizon and hits controls. Label the planner as the verdict and everything else as alternatives.
- **Accept when:** results match the commands for the same settings, and slow searches do not freeze the page.

## Phase 8: Model lab
- Split `backtest.py` into metrics and printing. Show predicted against actual, calibration, error by gameweek, position bias, captaincy, and baselines.
- Add an optional JSON output to `decision_replay.py`. Run replays as jobs and chart the saved results with confidence intervals.
- Put the `ds` model comparison here only, clearly marked as not the verdict.
- Show the known caveats: replays assume everyone is fit, and one season is noisy.
- **Accept when:** the metrics match `./weekly backtest`, and saved replays reopen without rerunning.

## Phase 9: Review and finish
- Split `journal.py`'s review into data and printing. Chart advice against you against actual for XI, captain and transfers, with a running total.
- Read saved picks only. A "Fetch results" button runs `./weekly review` as a job, because that command saves picks to `journal.db`.
- Handle the nearly empty start: advice is only recorded from GW17.
- Update `README.md`, then check every page and link end to end.
- **Accept when:** the figures match `./weekly review --all`, and a new reader can start the dashboard from the README alone.

## Assumptions to confirm
- Streamlit's standard look is fine, and phone access is not needed.
- The `ds` model appears only in the Model lab.
- Sean is available for Phase 4's first step, which needs a Chrome window logged in to FPL.
