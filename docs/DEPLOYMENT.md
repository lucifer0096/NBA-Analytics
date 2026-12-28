# Deployment

## 1. Repository — already published

This repo is published at
<https://github.com/lucifer0096/NBA-Analytics>; Streamlit Community Cloud
can deploy it as-is (step 2). There is currently no live dashboard URL
recorded in the repo — after deploying, add the URL to the README and as
the GitHub repo homepage.

Only if you are publishing your own fork/clone for the first time, from
the repo root:

```bash
# Create an empty repo named NBA-Analytics on github.com/new (no README:
# the local history already has one), then:
git remote add origin https://github.com/<your-user>/NBA-Analytics.git
git push -u origin main
```

If `git push` asks for credentials: GitHub no longer accepts account
passwords over HTTPS: use a Personal Access Token
(<https://github.com/settings/tokens>, `repo` scope) as the password, or an
SSH remote (`git@github.com:<your-user>/NBA-Analytics.git`).

## 2. Streamlit Community Cloud

1. <https://share.streamlit.io> → **New app** → select the repo.
2. **Main file path**: `app/app.py`
3. Deploy. Cloud installs `requirements.txt` (the exact tested pins; Python
   3.14, matching CI) and picks up `.streamlit/config.toml` for the theme,
   with nothing else to configure.

### What a deployed instance can and cannot do

| Works | Needs a data machine |
|---|---|
| Standings (live ESPN → committed fallback) | `data/raw*/` history (the NBA's `data/raw/` is gitignored, regenerate via `snapshot.py --backfill`; the WNBA's `data/raw_wnba/` ships with the repo) |
| Injuries (live ESPN `/injuries` → committed `data/dashboard_injuries.json`; current-season report only) | Nothing |
| Schedule & Scores (committed per-season `data/schedules*/*.json` + the labeled Postseason tables from `data/postseason*/*.json` + live scoreboard) | Retraining (`features.py` + `train.py`) |
| Awards Ladder + Court View, movement arrows + MVP/ROY trends (committed `dashboard_awards.json` for every collected season, plus the `data/races/*.json` snapshots) and the season-headline awards rows, the Finals MVP tracker and the official-vs-algorithm verdict block (the same committed `dashboard_players.json` + `dashboard_teams.json`) | Nothing |
| Finals MVP calculator (the committed `data/postseason*/*.json` files identify the season's Finals series; the formula ladder itself reads live ESPN series summaries, so offline renders the honest pending/unreachable note instead of a ranking) | Nothing |
| MVP progress tracker -- ESPN, live (season-being-played only: sports.core leaderboards + per-athlete season totals + live standings for the season being played; past seasons use the committed race, offline renders the honest unreachable note) | Nothing |
| All-Time Stats + GOAT Rankings (career sections of the same file) | Nothing |
| Player Profile (committed `dashboard_players.json`) | Nothing |

Every file above exists once per league: the WNBA's carry `_wnba`
(`dashboard_wnba_awards.json`, `data/races_wnba/*.json`, one naming rule
in `leagues.named_path`), so a deployed instance renders both league
tabs fully offline.

The collector workflow (`.github/workflows/collector.yml`) keeps every committed
fallback fresh **for both leagues in one pass** (schedules + the
postseason tables, standings, positions, leaderboards, award races
and their daily snapshots, and, once `models/proj_model.txt` exists, a
rolling 21-day projection window), running hourly through the US
game-night window (01:40-06:40 UTC) plus a 12:20 UTC daily safety net, so
the deployed app stays current without access to raw data.
