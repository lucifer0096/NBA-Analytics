# NBA Analytics — agent instructions

NBA + WNBA analytics on ESPN's free public APIs (no auth): dual-league collector → leak-free features → LightGBM projection → PuLP lineup optimizer → Streamlit dashboard (standings, awards ladders, GOAT rankings, player profiles).

## Layout
- `src/collector/` — ESPN snapshots (`snapshot.py`, backfill/incremental, fixtures in `collector/fixtures/`)
- `src/model/` — pipeline: `load_historical.py` → `features.py` (leak-free, guarded by `guardrail.py`) → `train.py` → `predict.py`; target weights in `scoring.py`; `optimizer.py` (PuLP)
- `app/` — Streamlit dashboard (`app.py`, `pages/`); offline-first from committed `data/dashboard_*` fallbacks
- `docs/` — COLLECTOR.md, MODELING.md, DASHBOARD.md, DEPLOYMENT.md, KNOWN-ISSUES.md

## Commands
```bash
pip install -r requirements.txt
streamlit run app/app.py
python src/collector/snapshot.py                        # incremental (daily)
python src/collector/snapshot.py --backfill             # 2010-11 → latest, newest first
python src/collector/snapshot.py --backfill --league wnba
python src/model/load_historical.py && python src/model/features.py && python src/model/train.py
pytest -q                              # offline suite (default excludes live tests)
pytest -m live                         # live ESPN-API checks (network)
ruff check app src
```

## Rules
- ESPN (`site.api.espn.com`) is the only data source; alternatives were researched and rejected (see `docs/KNOWN-ISSUES.md`) — don't re-litigate without new evidence.
- Features must stay leak-free; respect `guardrail.py` tests.
- `scoring.py` weights define the projection target — changes are deliberate modeling decisions, call them out in summaries.
- `requirements.txt` pins are mirrored with FPL-Analytics — edit `requirements.in`, re-resolve, and mirror in the sibling repo.
- New dashboard fields need committed offline fallbacks (`refresh_dashboard_fallbacks.py --league nba wnba`).
- Verify with `pytest -q` + `ruff check app src` (or `/check`).

## OpenCode setup in this repo
- `.opencode/agents/sports-analyst.md` — NBA/WNBA specialist
- `.opencode/commands/check.md` — `/check` runs offline tests + lint
- Global agents also apply: `scout`, `reviewer`, `job-hunter`
