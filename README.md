# NBA Analytics — NBA + WNBA player projections and analytics

[![CI](https://github.com/lucifer0096/NBA-Analytics/actions/workflows/ci.yml/badge.svg)](https://github.com/lucifer0096/NBA-Analytics/actions/workflows/ci.yml)
![Python 3.14](https://img.shields.io/badge/Python-3.14-blue)
![Streamlit](https://img.shields.io/badge/Streamlit-dashboard-FF4B4B)

Portfolio project by Rahul Bhaskaran (Auckland, NZ): dual-league NBA + WNBA
player projections with a measured track record, built end-to-end (collector,
per-league LightGBM models, leak-free backtest, dashboard, daily snapshots).

**Dual-league basketball analytics, led by WNBA coverage**, built on
**ESPN's free public APIs** (no auth, no API key): one pipeline collects every
finalized game's box score for the **WNBA (2010 → present)** and the **NBA
(2010-11 → present)**, trains a **player-game projection model for each
league**, and publishes a measurable track record, daily machine-readable
projection snapshots, a lineup optimizer with a leak-free backtest, and an
optional Kelly-criterion calculator.

Every dashboard page switches between the two leagues with the same tabs, and
the two leagues share every loader, model pipeline, and fallback. The app runs
offline from committed fallback files; daily GitHub Actions keep the data
fresh; tests are deterministic and offline-first.

**What is inside**

1. **WNBA first-class coverage** — 2010 → 2026 from the same collector as the
   NBA (standings, schedules, awards ladders, all-time boards, GOAT rankings,
   player profiles, and player projections). See the WNBA spotlight below.
2. **Player-game projections for both leagues** — separate LightGBM models
   over leak-free rolling form, availability, rest, team-form and matchup
   features, with chronological validation/holdout splits and a naive
   rolling-5 baseline (`docs/MODELING.md`).
3. **Measured track record** — pre-game projections are snapshotted before
   tip-off, settled against real ESPN box scores after the game, and shown on
   a Projection Accuracy page (MAE/RMSE/bias by horizon and projection band,
   calibration, naive-baseline comparison, biggest misses, freshness). Horizon
   bias correction is fit out-of-sample (expanding window, per horizon bucket)
   and applied to projections, with corrected vs uncorrected MAE reported;
   80% conformal prediction intervals (by league/horizon, walk-forward coverage)
   are shown on today's projections.
4. **Daily projection snapshots + read-only MCP server** — committed JSON and
   CSV per day under `data/projections/`, with a documented schema, cadence
   and freshness timestamp, plus a tiny stdlib JSON-RPC/MCP wrapper.
5. **Lineup optimizer backtest** — PuLP MILP lineups built from pre-game-only
   projections, scored against actuals and compared with greedy and random
   baselines in both leagues.
6. **Optional Kelly calculator** — fractional-Kelly sizing with the formula shown,
   caps, and a plain responsible-use note (opt-in, not part of the core stats/projection dashboard).
7. **Dashboard** — Home (Schedule & Scores, Standings, Injuries, Awards
   Ladder, Court View) plus left-nav pages: Projection Accuracy, Optional Kelly
   Calculator, All-Time Stats, GOAT Rankings, Player Profile. Every page has
   `NBA | WNBA` tabs (`?league=wnba` opens the WNBA tab first).

## WNBA spotlight (committed 2026 data)

A real example of what the WNBA side shows — no claim beyond the committed
files:

| WNBA 2026 example | Value |
|---|---|
| Regular season | 15 teams, 2026 season complete in the committed collector data |
| Top seed (committed standings) | Atlanta Dream, 30-14, +6.8 point differential |
| MVP race leader / official MVP | A'ja Wilson (Las Vegas), 26.2 PPG · 9.4 RPG · 3.2 APG, 31-14 team record |
| Official 2026 WNBA awards (ESPN index) | MVP A'ja Wilson · DPOY Angel Reese · ROY Olivia Miles · MIP Jessica Shepard · Sixth Man Janelle Salaun |
| WNBA projection model (validation 2024) | 6.97 MAE vs 7.35 naive rolling-5 baseline; play-availability classifier AUC 0.90 |
| WNBA history in the dashboard | 2010 → present box scores, all-time boards, GOAT rankings (441 players), player profiles |

Run `streamlit run app/app.py` and open `?league=wnba` (or the WNBA tab on any
page) to see these views. The WNBA model is trained on WNBA box scores only —
the NBA model is never reused for WNBA rows.

**Why ESPN's APIs?** Researched against the alternatives first (see [docs/KNOWN-ISSUES.md](docs/KNOWN-ISSUES.md)): `stats.nba.com` is free and deep but blocks whole networks (verified unreachable here, including via proxy), basketball-reference blocks bots, balldontlie now requires a registered key, and NBA's own CDNs 403. ESPN's `site.api.espn.com` family needs nothing, reaches **1995-96** (verified on a real fixture), and its per-game summary endpoint returns full box scores: 30 schedule calls + one summary call per game covers a whole season.

## Quickstart

```bash
pip install -r requirements.txt -r requirements-dev.txt   # exact tested pins, Python 3.12+ (3.14 matches CI); dev file adds ruff/pytest-cov

streamlit run app/app.py          # dashboard; runs offline from committed data/dashboard_* fallbacks

python src/collector/snapshot.py --backfill          # one-off: 2010-11 → latest season, newest first
python src/collector/snapshot.py                     # daily: current season, incremental (resumable)
python src/collector/snapshot.py --backfill --league wnba   # same for the WNBA (2010 → current)
python src/collector/refresh_dashboard_fallbacks.py --league nba wnba  # dashboard fallbacks, both leagues

python src/model/load_historical.py                  # raw box scores → data/processed/historical_games.parquet
python src/model/features.py                         # → features.parquet (leak-free feature table)
python src/model/train.py                            # → models/proj_model.txt + metrics.json

pytest -q                         # deterministic tests + offline dashboard render tests (no network)
pytest -m live                    # live ESPN-API checks (needs network)
ruff check app src                # lint, the same rule set CI gates on
```

Dependency layout mirrors FPL-Analytics: `requirements.txt` = exact pins everything installs, `requirements.in` = ranges to re-resolve from, `requirements-dev.txt` = dev-only lint. R users: see [r/](r/) for the EDA scripts (Python owns the production pipeline; R explores it).

## Status

**Stage 1 (done): data collector.** A thin client for ESPN's public APIs (`teams`, `schedule`, `summary`, `standings`, `roster`, `scoreboard`) that snapshots each season's schedule and every finalized game's box score to `data/raw/`, idempotently (the filesystem is the state: an already-fetched game is never refetched), rate-limited, and resumable. Runs daily via GitHub Actions for **both leagues** -- the NBA and the WNBA share every collector code path through a per-league config module (`src/collector/leagues.py`) and land in `data/raw/` vs `data/raw_wnba/`; see [docs/COLLECTOR.md](docs/COLLECTOR.md).

**Stage 2 (done): projection model.** Player-game rows unified 2010-11 → present into one table (one schema the whole window: no cross-era reconciliation needed, unlike the FPL loader), leak-free rolling form/availability/rest/matchup features, chronological train/validation/holdout split (2024-25 validation, 2025-26 untouched), LightGBM single-stage + two-stage comparison against a naive rolling-5 baseline. See [docs/MODELING.md](docs/MODELING.md).

**Stage 3 (done): lineup optimizer.** PuLP MILP over a projected player pool: 2 G / 2 F / 1 C / 2 UTIL slots with structural position eligibility, provably optimal answers, honest infeasibility errors. Verified against synthetic pools with known optima. See [docs/MODELING.md](docs/MODELING.md#lineup-optimizer).

**Stage 4 (done): dashboard.** Four-page Streamlit app where **every page opens on two league tabs (NBA | WNBA)**: Home nests its five tabs (Schedule & Scores, Standings, Injuries, Awards Ladder, Court View) inside each league, and the left-nav pages (All-Time Stats, GOAT Rankings, Player Profile) switch league through the same tabs (`?league=wnba` renders the WNBA tab first). Live-first from ESPN with 60s cache, committed `data/dashboard_*` fallbacks (the WNBA's carry `_wnba`, e.g. `data/dashboard_wnba_teams.json`) for offline deploys, and freshness captions that always say which they're showing. The Awards Ladder follows that league's sidebar season selector across **every collected season (NBA 2010-11 → present, WNBA 2010 → present)**, ranking MVP/ROY/DPOY/6th-Man/MIP races and per-game stat leaders (3PM and +/- included, FG/3P shooting splits on every row) with transparent homegrown formulas (each printed verbatim on screen, explicitly not official NBA/WNBA voting), opening on the selected season's official MVP + Rookie of the Year + Finals MVP headline (ESPN's award index, an honest pending row until announced), a live **MVP progress tracker -- ESPN, live** for the season being played (ESPN's leaderboards pick the candidates, their season totals feed the same committed formula at a scaled in-season qualifier, live standings supply the win percentage -- past seasons skip it and use the committed race), a live **ROY progress tracker -- ESPN, live** under the same gate (each candidate's ESPN draft class defines a rookie -- drafted in the season's start year -- and only the confirmed rookies' own totals feed the committed ROY formula, with no standings call; undrafted first-year players are skipped and said, never guessed), a **Finals MVP calculator** (the season MVP formula re-applied to the selected season's Finals series from live ESPN box scores -- it tracks the series mid-Finals too -- beside the official winner in a ✓ agree / ✗ differs verdict row, with honest notes when the Finals isn't in the record yet), plus rank-movement arrows and MVP/ROY trend charts fed by the daily race snapshots, the official Finals MVP tracker (the selected season's row lives in the headline, so the tracker lists the seasons around it -- latest 10 -- with an honest "not awarded yet" pending row for the current season until ESPN announces a winner), and an official-vs-algorithm scorecard per race (the actual award winner from ESPN's index next to the race's homegrown #1, with a ✓ agree / ✗ differs verdict and an honest dash until the award is announced). The **Injuries** tab shows ESPN's current injury report (live-first, committed `data/dashboard_injuries.json` fallback) as one Out-first table, and says outright that the report covers the season being played only -- no per-season history exists. The Schedule tab reads its season's committed file under `data/schedules/` (`data/schedules_wnba/` in the WNBA pane; NBA: 17 seasons / 20,394 games, 19,194 already final; WNBA: 17 calendar years / 3,693): a finished season renders every completed game with its final score, a running season shows recent results plus next fixtures (team and venue filters scope the whole tab, and a CSV download takes the selected rows), and a season with no collected games (2026-27 pre-tip-off) shows an honest empty state instead of another year's data. Below it, a clearly-labeled **Postseason** section renders that season's playoff and play-in scores (own table, same team/venue filters, own CSV) from `data/postseason/` (`data/postseason_wnba/`) -- a separate tree every computed view ignores, so standings, leaders, GOAT and the model stay regular-season-only. All-Time Stats shows career totals with the full parameter set (+/-, FG/3P/FT splits, FG%/3P%/eFG%/TS%) over the collector's stated window, qualified at ≥41 career GP (the +/- board ranks only careers the collected box scores cover). GOAT Rankings composites **all-history** careers per league (1,809 NBA players, 441 WNBA): 35% production (a 50/50 blend of career totals and per-game rates vs the pool's best, stats a career never had dropped and rescaled, window-only +/- floored at zero for negative careers) + 30% official ESPN honours (20 NBA award types / the WNBA's 15, every weight printed) + 25% peak + 10% championships (title count vs the pool maximum, verified official-record counts where ESPN's index can't reach -- including the WNBA titles ESPN's Finals-MVP detail omits), qualified at ≥82 GP, with the exact formula on screen and an explicit "not an official NBA/WNBA ranking" disclaimer. Player Profile puts up to four careers at once (2K-style collectible cards -- centred portrait, position + number in the top-left corner, career teams top-right, the GOAT score as an OVR out of 100, a tale-of-the-tape spec panel (RANK/FIGHTS/MVPs/TITLES/PTS/+/-), REB/AST/honours footer; the full-width accolades pivot where every award row is visible; interactive per-season progression chart on a season or career-year axis), and the Court View slots stat leaders onto a CSS-drawn court. See [docs/DASHBOARD.md](docs/DASHBOARD.md).

**Stage 5 (in progress): live season.** The 2026-27 schedule (1,200 games) is captured; the daily workflow will collect its box scores as games finalize from late October. The historical backfill (2010-11 → 2025-26: 19,121 box scores collected) runs newest-first so training-ready seasons land first. The WNBA side is already live: 2010 → 2026 collected (3,682 regular-season games, same `seasontype=2` policy as the NBA) and refreshed by the same daily workflow. Postseason *schedules* are collected alongside both leagues' regular frames -- NBA 2010-11 → 2025-26 (1,384 games, every play-in since 2021 included even though ESPN files those under no seasontype at all) and WNBA 2010 → 2026 (307, the in-progress bracket included) -- into `data/postseason*/`, read only by the Schedule tab's labeled section. The Schedule tab also surfaces a rest & back-to-back edge section computed from the full schedule history (back-to-back = 0 days off).

## Projection snapshots, track record, and backtest

- **Daily snapshots (machine-readable):** `python src/collector/refresh_dashboard_fallbacks.py --league nba wnba` refreshes dashboard fallbacks and writes projection snapshots to `data/projections/{league}/YYYY-MM-DD.json` and `.csv` (UTC date, write-once per day; existing snapshot is not overwritten). Each JSON includes `schema_version`, `league`, `season`, `snapshot_date`, `generated_utc`, `freshness`, `model`, `weights`, and `projections` rows (`game_id`, `date`, `game_date`, `player_id`, `player_name`, `team_id`, `opponent_id`, `is_home`, `position`, `projected_points`, `naive_points`).
- **Track record:** the Projection Accuracy page shows settled ledger accuracy by horizon/band plus the backtest artifact. Backtest numbers are labelled as backtest (out-of-sample seasons, leak-free pre-game features) and are separate from live settled snapshot rows.
- **Backtest (reproducible):** `python src/model/backtest.py` (or `python src/model/backtest.py --league wnba`) writes `data/dashboard_backtest.json` with MAE/bias/RMSE vs naive, Brier/reliability for the P(plays) availability classifier, and optimizer-vs-greedy-vs-random lineup results.
- **MCP (read-only, stdio, no new deps):** `python src/model/projection_mcp_server.py` exposes `list_projection_snapshots` and `get_projection_snapshot` over JSON-RPC stdio.
- **Honesty notes:** no win-probability/moneyline model exists (Brier is for P(plays) availability only). CLV is unavailable because no legitimate closing-line source is integrated.

## Deploying to Streamlit Community Cloud

The app is designed to deploy as-is from a fresh clone. It runs entirely
from the committed `data/dashboard_*` fallbacks when it can't reach the
collector's raw data (Streamlit Cloud can't run the collector: `data/raw/`
is gitignored, and no view needs raw anyway -- standings, schedules,
postseason, races, leaderboards and profiles all read committed files):

1. This repo is already published at
   [github.com/lucifer0096/NBA-Analytics](https://github.com/lucifer0096/NBA-Analytics)
   — select it directly below. There is currently **no live Streamlit
   dashboard URL recorded in this repo**; run it locally (Quickstart above)
   or deploy with the steps below, then add the deployed URL here and as
   the GitHub repo homepage. (First-time publish commands for a fork:
   [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).)
2. On [share.streamlit.io](https://share.streamlit.io): **New app** →
   pick the repo → **Main file path** `app/app.py` → **Deploy**.
   Python version follows `requirements.txt` (3.14, same as CI).
3. The theme ships with the repo (`.streamlit/config.toml`), so there is
   no Cloud-side configuration needed.

What works on a deployed instance: Standings and Schedule (live ESPN first,
committed fallback second), the Awards Ladder and Court View (committed
award races computed from collected box scores), and All-Time Stats, GOAT
Rankings, and Player Profile (committed all-history payloads). What needs
a data machine: historical raw data and retraining. The daily GitHub
Actions workflow (`.github/workflows/collector.yml`) refreshes the
committed fallback files so the deployed app stays current without ever
seeing `data/raw/`.

## Project Structure

```text
NBA-Analytics/
├── src/
│   ├── collector/
│   │   ├── leagues.py                    # Per-league config (NBA/WNBA) + THE path rule named_path()
│   │   ├── espn_api.py                   # Thin client + season params (NBA = END year, WNBA = calendar year)
│   │   ├── parsing.py                    # Payload → flat rows (pure, fixture-pinned)
│   │   ├── snapshot.py                   # Idempotent/resumable season snapshots (--league/--backfill/--check-only)
│   │   ├── refresh_dashboard_fallbacks.py# Stable data/dashboard_* (+ _wnba) copies for offline deploys
│   │   ├── awards.py                      # Races + stat leaders per season, all-time boards, GOAT ladder (local box-score math)
│   │   ├── history.py                     # All-history career lines + official honours behind GOAT/Profile (both leagues)
│   │   ├── fixtures/                     # Real recorded payloads (incl. a 1995-96 game)
│   │   ├── test_espn_api.py              # Parsing pinned against fixtures + opt-in live tests
│   │   ├── test_snapshot.py              # State decisions: what's fetched, skipped, targeted
│   │   ├── test_leagues.py               # Per-league config + named_path + verified_champions pins
│   │   ├── test_awards.py                # Qualifiers, race math, aggregation edge cases
│   │   ├── test_data_invariants.py       # Cross-artifact sanity over the committed data files
│   │   ├── test_refresh.py               # Fallback refresh contracts (schedule split, stamps, artifacts)
│   │   └── test_history.py               # All-history build runs offline from the committed cache
│   └── model/
│       ├── scoring.py                    # Configurable scoring weights (the target's weighted sum lives here)
│       ├── load_historical.py            # data/raw/* → one training table (+ positions, team scores)
│       ├── features.py                   # Leak-free rolling form/rest/matchup/baseline features
│       ├── train.py                      # Chronological split, LightGBM, metrics.json
│       ├── predict.py                    # Score history rows + build upcoming-game projections
│       ├── optimizer.py                  # PuLP best-lineup (G/F/C/UTIL slots)
│       ├── guardrail.py                  # Retrain gate: refuse a validation-MAE regression
│       ├── test_model.py                 # Scoring, leakage guarantees, split, projections, optimizer
│       └── test_guardrail.py             # Guardrail's pass/fail cases
├── app/
│   ├── app.py                            # Home: NBA | WNBA tabs → Schedule & Scores, Standings, Injuries, Awards Ladder, Court View
│   ├── shared.py                         # Live-first loaders (league-aware) with committed fallbacks + age notes
│   ├── test_app_offline.py               # AppTest renders with EVERY ESPN call forced to fail
│   └── pages/
│       ├── 2_All-Time_Stats.py           # Career boards across the collected window (both leagues)
│       ├── 3_GOAT_Rankings.py            # All-history GOAT ladders (NBA + WNBA), formula printed verbatim
│       └── 4_Player_Profile.py           # Cards, accolades, per-season progression chart (both leagues)
├── r/                                    # EDA in R (arrow reads the same parquet)
├── docs/
│   ├── COLLECTOR.md                      # Endpoints, files written, scheduling, resumability
│   ├── MODELING.md                       # Data, features, training, optimizer internals
│   ├── DASHBOARD.md                      # Page-by-page docs and design rationale
│   ├── DEPLOYMENT.md                     # GitHub push + Streamlit Cloud, what works offline
│   ├── CHANGELOG.md                      # Dated log of user-visible changes + what's next
│   └── KNOWN-ISSUES.md                   # Dated investigation log (data-source selection, WAF, API quirks)
├── data/
│   ├── raw/ (+ raw_wnba/)                # Gitignored, regenerates from the collector
│   ├── schedules/ (+ _wnba/)             # Committed per-season schedule files (one JSON per season)
│   ├── postseason/ (+ _wnba/)            # Committed postseason files (playoffs + play-in; separate tree, display-only)
│   ├── races/ (+ _wnba/)                 # Committed daily award-race snapshots (arrows + MVP trend)
│   ├── processed/                        # Gitignored except the 2 leaderboards, 2 history caches, historical_games.parquet
│   └── dashboard_*.json                  # Committed offline fallbacks (regenerated daily by CI)
├── models/                               # Gitignored except proj_model.txt + metrics.json
├── requirements.in / .txt / -dev.txt     # Ranges / exact pins / lint-only
├── pytest.ini                            # Default run = no network (`-m "not live"`)
├── ruff.toml                             # Pinned lint rules CI gates on
└── .github/workflows/                    # CI + daily collector + weekly history refresh + monthly retrain + ESPN probe
```

## Data Sources

- **ESPN `site.api.espn.com`** (free, no auth): `teams`, per-team `schedule?season={end_year}&seasontype=2` (regular) and `&seasontype=3` (postseason rounds; play-in games answer on *no* seasontype and are collected from `scoreboard?dates=`'s gap window), per-game `summary` (full box score, verified back to 1995-96), `scoreboard?dates=`.
- **ESPN `site.web.api.espn.com`**: `v2 .../standings` (the `site.api` standings path only returns a link stub), `common/v3 .../roster` (player positions: **season param ignored**, always current roster; see KNOWN-ISSUES).
- **Season parameter gotcha**: for the NBA, ESPN's `season=2011` means *2010-11* (the year it ends); the WNBA's season label *is* its calendar year (`season=2026`). `espn_api.season_param()` / `season_label()` are the only place that arithmetic should ever live.
- **Window**: modeling focuses on 2010-11 → present. Pre-2010 data exists in the API (the repo's fixtures prove it) and `--from/--to` can reach it, but it is not backfilled by default (different era, diminishing returns for projection features).
- Regular-season-only **math** in both leagues: standings, per-game leaders and the model's training frame are all built on regular-season box scores (`seasontype=2`). Postseason *schedules* (playoffs + play-in scores) are collected into their own `data/postseason*/` tree and shown only in the Schedule tab's labeled Postseason section -- no computed view ever reads them, so playoff rows can never enter a frame that says "regular season".

## Running the Collector

`pip install -r requirements.txt`, then `python src/collector/snapshot.py --backfill` once, and `python src/collector/snapshot.py` for incremental refreshes (the WNBA: the same commands with `--league wnba`). Everything the collector writes, the rate-limit/retry behavior, and the daily automation: **[docs/COLLECTOR.md](docs/COLLECTOR.md)**.

## Projection Model

Leak-free feature engineering, the chronological split, single- vs two-stage architecture, and the naive baseline comparison: **[docs/MODELING.md](docs/MODELING.md)**.

## Lineup Optimizer

Slot structure, eligibility rules, infeasibility handling, and optimality tests: **[docs/MODELING.md](docs/MODELING.md#lineup-optimizer)**.

## Dashboard

**`streamlit run app/app.py`**: every page opens on the `NBA | WNBA` league
tabs -- Home's (Schedule & Scores, Standings, Injuries, Awards Ladder,
Court View)
inside each -- plus left-nav pages (All-Time Stats, GOAT Rankings, Player
Profile), live-first with offline fallbacks, freshness stated honestly on
every screen: **[docs/DASHBOARD.md](docs/DASHBOARD.md)** (change history:
**[docs/CHANGELOG.md](docs/CHANGELOG.md)**).

## Known Issues Found & Fixed

The investigation log (ESPN WAF blocking User-Agents, the standings link-stub, the roster endpoint ignoring `season`, box-score vs schedule score shape differences, and more), each with the evidence and the permanent guard left behind: **[docs/KNOWN-ISSUES.md](docs/KNOWN-ISSUES.md)**.

## Future Improvements

- Historical player positions: ESPN's roster endpoint is current-only (verified), so ~retired players' rows carry `position=UNK`. Options researched: per-athlete bio calls (~2k+ calls, one per unique historical player) or box-score lineup inference. Position is deliberately *not* a model feature (its missingness would encode row era); only the optimizer uses it, and only for current players.
- Per-category projections for 9-category leagues: score each stat separately (`scoring.py` already exposes the category list) and let the consumer weight categories, since category value depends on the rest of the lineup; an additive "9-cat points" target would be a modeling lie.
- Salary-cap optimizer variant: the MILP already separates objective from slot structure; adding a cost column and budget constraint is the natural extension once a cost source (an ADP proxy or a pricing feed) is chosen.
- Injury/outcome signal: same lesson as FPL-Analytics: the gap to naive baselines concentrates in did-not-play rows, where historical stats can't see a coach's game-time decision. A real availability feed is the lever, not more box-score history.
- Retrain once 2026-27 box scores accumulate (validation window deliberately fixed at 2024-25 so early-season re-runs stay comparable).
- Wire `predict.project_upcoming()` into a dashboard surface again (the Projections tab was replaced by the Awards Ladder; the daily refresh still calls `refresh_projections()`, which writes the rolling 21-day window once the schedule has games inside it), or surface it as another Home tab once 2026-27 games give it something current to project.

## Credits / Inspiration

Some roadmap items were inspired by projects shared on
[AI Lounge](https://ai.lounge.ai) (reviewed Dec 2026). Inspiration for
planned features only — no code was copied.

- Sports Probabilities MCP by Elio Govea — ELO win probabilities, backtest
  engine, Kelly sizing and Brier calibration, distributed via MCP/API. The
  calibration, optional Kelly calculator, API/MCP exposure and optimizer-backtest
  roadmap items came from that example.
- deepshot by Francesco — a well-starred open-source NBA prediction project;
  a reminder that distribution and a public track record matter.
