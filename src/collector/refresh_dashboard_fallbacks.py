"""Refresh the STABLE dashboard fallback files (committed to git).

Streamlit Cloud can't run the collector, and data/raw/ is gitignored -- so
the deployed app needs small, non-timestamped copies of exactly what its
tabs read, committed here (the same pattern as FPL-Analytics' refresh script):

    data/dashboard_teams.json        team list (ids/abbrevs/names)
    data/dashboard_standings.json    latest available season's standings
    data/dashboard_injuries.json     current injury report (ESPN's
                                     /injuries -- current-season only,
                                     no per-season history exists)
    data/dashboard_schedule.json     thin index: which per-season files exist
    data/schedules/{season}.json     one season's schedule + final scores
                                     (the app reads only the selected
                                     season's file, not a 4.5MB merged blob)
    data/races/{season}.json         daily race snapshots -> the Awards
                                     Ladder's movement arrows + trend
    data/dashboard_positions.json    current player -> position map
    data/dashboard_awards.json       every collected season's MVP/ROY/DPOY/6th-
                                     Man/MIP races + stat leaders, plus the
                                     all-NBA-history all-time boards, GOAT
                                     ladder (official honours) and the
                                     per-season games-collected inventory
    data/dashboard_hotform.json      who's-hot board: each player's last-N
                                     Game Score vs his own season mean (the
                                     app can't scan the raw box scores)
    data/dashboard_players.json      Player Profile index: career lines,
                                     per-season logs, official honours and
                                     GOAT ranks for every notable player
                                     (largest committed data file -- compact
                                     JSON, only regenerated when the
                                     all-history fetch succeeds)
    data/processed/dashboard_leaderboards.json
                                     last completed season's per-player totals
                                     + shooting splits + scoring target
    data/processed/history_cache.json
                                     ESPN career/honours cache (gitignore
                                     exception so the daily CI run refetches
                                     only what moved, not ~10k requests)

Each file carries its own {"_generated_utc": ..., "source": "espn"|"local"}
envelope so the dashboard can show data age honestly instead of implying
live freshness when it's serving the fallback.

Run: python src/collector/refresh_dashboard_fallbacks.py [--league nba|wnba ...]
(That's exactly what the daily GitHub Actions workflow does after
snapshot.py -- once per league -- then commits data/ back to main.)

Leagues: --league switches the whole run (one league per pass, default nba).
The NBA's committed files keep their historical names; the WNBA's get a
'_wnba' suffix (_in_dir/dashboard_path below are the only naming points):
dashboard_wnba_teams.json, schedules_wnba/, races_wnba/, etc. See leagues.py.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import espn_api
import leagues
import parsing

REPO_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
RAW_DIR = os.path.join(REPO_ROOT, "data", "raw")
DATA_DIR = os.path.join(REPO_ROOT, "data")
PROCESSED_DIR = os.path.join(DATA_DIR, "processed")
SCHEDULES_DIR = os.path.join(DATA_DIR, "schedules")
POSTSEASON_DIR = os.path.join(DATA_DIR, "postseason")
RACES_DIR = os.path.join(DATA_DIR, "races")
SEASON_DIR_RE = re.compile(r"^\d{4}-\d{2}$")

# Current league for this pass (set by set_league() from main()'s --league).
# One league per pass: every data path below is rebound together so the
# WNBA's files never mix with the NBA's.
LEAGUE = "nba"

# Race history bounds: one snapshot per UTC day per season, newest capped
# (a full NBA season is ~200 days of games; 90 keeps the trend chart's
# window wide while the file stays a few hundred KB at most).
RACE_HISTORY_CAP = 90
RACE_SNAPSHOT_TOP = 25  # players kept per race (ladders render far fewer)


def set_league(league: str) -> str:
    """Switch this pass to `league`: rebind LEAGUE plus every module path and
    season convention derived from it. Returns the league name."""
    global LEAGUE, RAW_DIR, SCHEDULES_DIR, POSTSEASON_DIR, RACES_DIR, SEASON_DIR_RE
    LEAGUE = leagues.validate(league)
    RAW_DIR = leagues.raw_dir(LEAGUE)
    SCHEDULES_DIR = leagues.schedules_dir(LEAGUE)
    POSTSEASON_DIR = leagues.postseason_dir(LEAGUE)
    RACES_DIR = leagues.races_dir(LEAGUE)
    SEASON_DIR_RE = leagues.season_dir_re(LEAGUE)
    return LEAGUE


def _in_dir(directory: str, name: str) -> str:
    """Path to `name` inside `directory` for the current league -- pure
    delegation to leagues.named_path, the single naming rule shared with
    leagues.dashboard_path and the app's loaders."""
    return leagues.named_path(directory, name, LEAGUE)


def _dash(name: str) -> str:
    """One of the committed dashboard files under data/ for this league."""
    return _in_dir(DATA_DIR, name)


def _available_raw_seasons() -> list:
    """Collected season directories, newest first (raw data is local-only)."""
    if not os.path.isdir(RAW_DIR):
        return []
    return sorted(
        (name for name in os.listdir(RAW_DIR)
         if SEASON_DIR_RE.fullmatch(name)
         and os.path.isdir(os.path.join(RAW_DIR, name))),
        reverse=True,
    )


def season_candidates() -> list:
    """Seasons worth refreshing, with the completed season first.

    During the July-September NBA offseason (November-January in the WNBA)
    the current/upcoming season's standings endpoint can return zero rows
    before tip-off. Preferring the latest completed season keeps the
    fallback truthful, while the current season is still tried as a
    fallback for in-progress tables.
    """
    current = espn_api.current_season_label(league=LEAGUE)
    today = datetime.now(timezone.utc).date()
    if LEAGUE == "wnba":
        # The WNBA season ends in October: Nov-Dec the year that just
        # finished is completed; Jan-Oct it is {y-1} (this year's season
        # is still running or has not tipped off yet).
        completed = str(today.year if today.month >= 11 else today.year - 1)
    else:
        completed = f"{today.year - 1}-{str(today.year)[2:]}"
    candidates = [completed, current]
    candidates.extend(_available_raw_seasons())
    # Stable de-duplication while preserving the deliberate priority order.
    return list(dict.fromkeys(candidates))


def standings_candidates() -> list:
    """Season try-order for STANDINGS: the current season first, then the
    shared completed-first order.

    Standings want the season the app defaults to (the newest with
    collected games): once the current season has real records its table
    is truthful AND current -- pre-tip-off, refresh_standings' has-results
    gate falls through to the completed season anyway. season_candidates()
    keeps completed-first for the consumers behind it (leaderboards want
    the last COMPLETE season's totals), which is why standings re-order
    instead of flipping the shared list."""
    current = espn_api.current_season_label(league=LEAGUE)
    return list(dict.fromkeys([current] + season_candidates()))


def _has_played_standings(rows: list) -> bool:
    """Whether a standings payload represents games already played."""
    for row in rows:
        for key in ("wins", "losses"):
            try:
                if float(row.get(key) or 0) > 0:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _read_json(path: str, default):
    """json.load with a checked default -- a corrupt or wrong-shaped
    committed file degrades to `default` (the caller keeps honest state)
    instead of raising inside the collector. `default=None` means "hand me
    whatever was there" (the caller type-checks the shape itself)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return default
    if default is None:
        return data
    return data if isinstance(data, type(default)) else default


# Freshness stamps: rewritten on every build and never content. The
# collector now runs several times a day (game-night crons, see
# collector.yml), so writes compare payloads with these keys stripped (at
# any depth) and keep the committed file -- with its honest last-updated
# stamp -- whenever nothing else moved. Churning stamps hourly would bury
# real data movement under timestamp-only commits.
STAMP_KEYS = ("_generated_utc", "last_run_utc", "updated_utc", "stamp")


def _content(value):
    """payload minus every stamp key, at any depth (freshness stamps live
    at the top level and inside the history meta)."""
    if isinstance(value, dict):
        return {k: _content(v) for k, v in value.items()
                if k not in STAMP_KEYS}
    if isinstance(value, list):
        return [_content(v) for v in value]
    return value


def _write(path: str, payload: dict, compact: bool = False) -> bool:
    """Write `payload` to `path` -- unless the file already carries the
    same CONTENT (stamps stripped): an unchanged refresh keeps the old
    file and its stamp untouched, so off-hour runs are git-silent.
    Answers whether a write happened."""
    try:
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
        if _content(old) == _content(payload):
            print(f"  unchanged {path}")
            return False
    except (OSError, ValueError):
        pass  # missing or corrupt on disk: this write heals it
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(payload, f, separators=(",", ":"))
        else:
            json.dump(payload, f, indent=1)
    print(f"  wrote {path}")
    return True


def _stamp(payload: dict, source: str) -> dict:
    payload["_generated_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    payload["source"] = source
    return payload


def refresh_teams() -> dict:
    """Team list from ESPN. A failed fetch keeps the committed
    dashboard_teams.json (the franchise list is stable; killing the whole
    refresh over one bad call would block standings/schedule/awards too) and
    only warns -- the snapshot CLI's load_team_ids remains the hard alarm
    for a genuinely dead teams endpoint."""
    path = _dash("dashboard_teams.json")
    try:
        rows = parsing.parse_teams(espn_api.get_teams(LEAGUE))
    except Exception as e:  # noqa: BLE001 -- tolerate, keep the committed list
        kept = _read_json(path, {})
        if kept.get("teams"):
            print(f"  WARNING: team fetch failed ({type(e).__name__}: {e}) "
                  "-- keeping the committed team list")
            return kept
        print(f"  WARNING: team fetch failed ({type(e).__name__}: {e}) and no "
              "committed team list exists -- retried next run")
        return {}
    _write(path, _stamp({"teams": rows}, "espn"))
    return {"teams": rows}


def refresh_standings(seasons_to_try: list) -> dict:
    """Standings for the first season in `seasons_to_try` that ESPN actually
    answers with entries for AND that has real results -- a not-yet-started
    season answers fine but with every win total 0 (seasontype=2 keeps
    preseason scores out of the record, verified live Oct 2026: the 2026-27
    table is all zeros until the regular season tips), which is
    technically-live but useless as a fallback. Only if NO candidate has a
    nonzero record do the zero rows get written at all (still better than
    shipping nothing)."""
    zero_rows = None
    zero_season = None
    for season in seasons_to_try:
        try:
            rows = parsing.parse_standings(
                espn_api.get_standings(
                    espn_api.season_param(season, LEAGUE), LEAGUE)
            )
        except Exception as e:  # noqa: BLE001 -- try the next candidate season
            print(f"  standings {season}: {e}")
            continue
        if not rows:
            continue
        has_results = _has_played_standings(rows)
        if has_results:
            path = _dash("dashboard_standings.json")
            _write(path, _stamp({"season": season, "standings": rows}, "espn"))
            return {"season": season, "standings": rows}
        if zero_rows is None:
            zero_rows, zero_season = rows, season
    if zero_rows is not None:
        print(f"  standings: only zero-record tables found -- "
              f"writing {zero_season} anyway")
        path = _dash("dashboard_standings.json")
        _write(path, _stamp({"season": zero_season, "standings": zero_rows}, "espn"))
        return {"season": zero_season, "standings": zero_rows}
    print("  WARNING: no standings fetched from any candidate season")
    return {}


def _write_season_file(label: str, rows: list, stamp: str = None,
                       directory: str = None) -> None:
    """One season's schedule file under data/schedules/ (compact JSON, own
    stamp) -- or under `directory` for the postseason tree, which has the
    same shape but no index. `stamp` lets the legacy migration keep the old
    envelope's timestamp instead of inventing a new one. The default
    directory resolves at CALL time (None) because set_league rebinds
    SCHEDULES_DIR per league pass."""
    payload = {"season": label, "games": rows,
               "_generated_utc": stamp or time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                        time.gmtime()),
               "source": "local"}
    target = directory or SCHEDULES_DIR
    os.makedirs(target, exist_ok=True)
    with open(os.path.join(target, f"{label}.json"), "w",
              encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"))


def refresh_injuries() -> dict:
    """The CURRENT injury report (data/dashboard[_wnba]_injuries.json)
    straight from ESPN's /injuries endpoint.

    A failed fetch keeps the committed report and only warns -- an outage
    must not blank the tab (the same keep-and-warn rule as the team list).
    ESPN answering with a structurally valid EMPTY list is the offseason
    answer ('nobody is hurt') and gets written as such, while a payload
    parse_injuries can't recognize RAISES, keeping the committed rows
    instead of silently writing an empty over them."""
    path = _dash("dashboard_injuries.json")
    try:
        rows = parsing.parse_injuries(espn_api.get_injuries(LEAGUE))
    except Exception as e:  # noqa: BLE001 -- tolerate, keep the report
        kept = _read_json(path, {})
        if kept.get("injuries"):
            print(f"  WARNING: injuries fetch failed ({type(e).__name__}: "
                  f"{e}) -- keeping the committed report")
            return kept
        print(f"  WARNING: injuries fetch failed ({type(e).__name__}: {e}) "
              "and no committed report exists -- retried next run")
        return {}
    _write(path, _stamp({"injuries": rows}, "espn"))
    return {"injuries": rows}


def refresh_schedule(season: str) -> dict:
    """Schedule data as ONE file per season under data/schedules/ plus a thin
    index at data/dashboard_schedule.json (the sidebar reads the index; the
    Schedule tab reads only the selected season's file -- the merged 4.5MB
    envelope used to be parsed for one season's worth of rows).

    Each per-season file carries its own _generated_utc, so the freshness
    caption is honest per season. A file is rewritten only when its rows
    actually CHANGED, so daily runs don't churn stamps (or git) for seasons
    nobody is playing; the index's stamp is the max child stamp for the same
    reason.

    Seasons present in the committed files but absent locally are PRESERVED
    (the CI checkout has raw/ for the current season only -- dropping them
    would wipe history on the first daily run), and the legacy merged
    envelope (top-level "seasons" of row lists) is read once as a migration
    source. Scores are normalised "94.0" -> "94" so the tab doesn't print
    floats."""
    import csv

    os.makedirs(SCHEDULES_DIR, exist_ok=True)
    seasons_rows: dict = {}
    stamps: dict = {}

    # 1. Committed per-season files (the normal path).
    for fname in sorted(os.listdir(SCHEDULES_DIR)):
        if not fname.endswith(".json"):
            continue
        payload = _read_json(os.path.join(SCHEDULES_DIR, fname), {})
        rows = payload.get("games")
        if isinstance(rows, list) and rows:
            label = payload.get("season") or fname[:-5]
            seasons_rows[label] = rows
            stamps[label] = payload.get("_generated_utc")

    # 2. Legacy merged envelope: any season that never got its own file is
    #    materialised now (one-time migration), keeping the old stamp so the
    #    file doesn't claim freshness it doesn't have.
    legacy = _read_json(_dash("dashboard_schedule.json"), {})
    for label, rows in (legacy.get("seasons") or {}).items():
        if not (isinstance(rows, list) and rows) or label in seasons_rows:
            continue
        seasons_rows[label] = rows
        stamps[label] = legacy.get("_generated_utc")
        _write_season_file(label, rows, stamps[label])

    # 3. Local raw csvs win -- but only rewrite seasons whose rows changed.
    changed = 0
    for name in _available_raw_seasons():
        csv_path = os.path.join(RAW_DIR, name, "schedule.csv")
        if not os.path.isfile(csv_path):
            continue
        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            continue  # header-only file must not erase a committed season
        for row in rows:
            row["home_score"] = _clean_score(row.get("home_score"))
            row["away_score"] = _clean_score(row.get("away_score"))
        if seasons_rows.get(name) == rows:
            continue  # unchanged: keep the file and its stamp as they are
        _write_season_file(name, rows)
        seasons_rows[name] = rows
        stamps[name] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        changed += 1

    if not seasons_rows:
        print("  no schedule.csv anywhere -- skipping schedule fallback")
        return {}

    current = season if season in seasons_rows else max(seasons_rows)
    index = {
        "season": current,
        "seasons": {label: {"games": len(rows)}
                    for label, rows in sorted(seasons_rows.items())},
        "_generated_utc": max(s for s in stamps.values() if s)
                          or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "local",
    }
    with open(_dash("dashboard_schedule.json"), "w",
              encoding="utf-8") as f:
        json.dump(index, f, indent=1)
    print(f"  wrote schedule index ({len(seasons_rows)} seasons, "
          f"{sum(len(g) for g in seasons_rows.values())} games, "
          f"{changed} season file(s) updated)")
    return index


def refresh_postseason_schedule() -> dict:
    """Postseason schedule (playoffs + play-in) as ONE file per season under
    data/postseason/ (data/postseason_wnba/ for the WNBA) -- a tree
    deliberately separate from schedules/, so every computed view reading
    schedules/ (standings, leaders, GOAT, training) keeps its regular-
    season-only frame while the Schedule tab shows playoff scores under
    their own label.

    Same contracts as refresh_schedule minus the index (the app reads the
    selected season's file directly and shows an honest empty when it is
    absent): committed seasons absent locally are PRESERVED (a CI checkout's
    raw/ holds the current season only), a file is rewritten only when its
    rows actually CHANGED so daily runs don't churn stamps or git, and
    scores are normalised "94.0" -> "94"."""
    import csv

    os.makedirs(POSTSEASON_DIR, exist_ok=True)
    seasons_rows: dict = {}

    # 1. Committed per-season files (the preservation path).
    for fname in sorted(os.listdir(POSTSEASON_DIR)):
        if not fname.endswith(".json"):
            continue
        payload = _read_json(os.path.join(POSTSEASON_DIR, fname), {})
        rows = payload.get("games")
        if isinstance(rows, list) and rows:
            seasons_rows[payload.get("season") or fname[:-5]] = rows

    # 2. Local raw postseason.csv files win -- but only rewrite seasons
    #    whose rows changed (identical content keeps its stamp).
    changed = 0
    for name in _available_raw_seasons():
        csv_path = os.path.join(RAW_DIR, name, "postseason.csv")
        if not os.path.isfile(csv_path):
            continue
        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            continue  # header-only file must not erase a committed season
        for row in rows:
            row["home_score"] = _clean_score(row.get("home_score"))
            row["away_score"] = _clean_score(row.get("away_score"))
        if seasons_rows.get(name) == rows:
            continue
        _write_season_file(name, rows, directory=POSTSEASON_DIR)
        seasons_rows[name] = rows
        changed += 1

    if not seasons_rows:
        print("  no postseason.csv anywhere -- skipping postseason fallback")
        return {}
    print(f"  wrote postseason files ({len(seasons_rows)} seasons, "
          f"{sum(len(g) for g in seasons_rows.values())} games, "
          f"{changed} season file(s) updated)")
    return {label: len(rows) for label, rows in sorted(seasons_rows.items())}


def _clean_score(value) -> str:
    """Schedule CSVs store floats ('94.0'); the tab prints '94'. Empty
    (scheduled games) stays empty."""
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        return str(int(float(raw)))
    except ValueError:
        return raw


def refresh_positions() -> dict:
    """Copy the collector's current position map (or fetch it if missing).

    Never kills the run: a corrupt raw map is refetched, a failing roster
    call is tolerated per team (the same fault isolation snapshot.py has),
    and when NOTHING could be fetched the committed dashboard_positions.json
    is kept instead of being overwritten with an empty map."""
    path = _dash("dashboard_positions.json")
    path_in = os.path.join(RAW_DIR, "player_positions.json")
    players: list = []
    source = "local"
    raw_payload = _read_json(path_in, None)
    if isinstance(raw_payload, dict) and isinstance(raw_payload.get("players"),
                                                     list):
        players = raw_payload["players"]
    else:
        if raw_payload is not None:
            print("  WARNING: raw player_positions.json unreadable -- refetching")
        source = "espn"
        failures = []
        try:
            team_ids = [t["team_id"]
                        for t in parsing.parse_teams(
                            espn_api.get_teams(LEAGUE))]
        except Exception as e:  # noqa: BLE001 -- tolerate, fall through below
            print(f"  WARNING: team fetch failed for positions ({type(e).__name__}: {e})")
            team_ids = []
        for team_id in team_ids:
            try:
                players.extend(parsing.parse_roster(
                    espn_api.get_roster(
                        team_id,
                        espn_api.season_param(
                            espn_api.current_season_label(league=LEAGUE),
                            LEAGUE),
                        LEAGUE), team_id=team_id))
            except Exception as e:  # noqa: BLE001 -- tolerated per team
                failures.append(team_id)
                print(f"  WARNING: roster fetch failed for team {team_id} "
                      f"({type(e).__name__}: {e})")
        if failures:
            print(f"  WARNING: {len(failures)}/{len(team_ids)} roster calls "
                  "failed -- writing the rows that arrived")
    if not players:
        kept = _read_json(path, {})
        if kept.get("players"):
            print("  WARNING: no position rows fetched -- keeping the "
                  "committed dashboard_positions.json")
            return kept
        print("  WARNING: no position rows fetched and no committed file -- "
              "the app shows an honest empty state until the next run")
        return {}
    _write(path, _stamp({"players": players}, source))
    return {"players": players}


def refresh_leaderboards(seasons_to_try: list) -> dict:
    """Per-player season totals (incl. shooting splits + scoring target under
    default scoring) for the first season with collected games, written as a
    200KB JSON so nobody has to scan 20k raw files with pandas on Streamlit
    Cloud (it could, but the JSON is cheaper). No page reads it since Season
    Leaders was removed; it stays as a committed data artifact."""
    import glob

    import awards

    rows_by_player: dict = {}
    chosen = None
    for season in seasons_to_try:
        files = glob.glob(os.path.join(RAW_DIR, season, "games", "*.json"))
        if not files:
            continue
        chosen = season
        skipped = 0
        for path in files:
            try:
                with open(path, encoding="utf-8") as f:
                    payload = json.load(f)
                rows = payload.get("players") or []
                if not isinstance(rows, list):
                    raise ValueError("players field is not a list")
                for row in rows:
                    if row.get("did_not_play"):
                        continue
                    entry = rows_by_player.setdefault(row["player_id"], {
                        "player_id": row["player_id"],
                        "player_name": row["player_name"],
                        "team_abbrev": row.get("team_abbrev"),
                        "games": 0, "minutes": 0, "fantasy_points": 0.0,
                    })
                    entry["games"] += 1
                    entry["minutes"] += row.get("min") or 0
                    for stat in awards.CAREER_SUM_STATS:
                        entry[stat] = (entry.get(stat) or 0) + (row.get(stat) or 0)
            except (OSError, ValueError, TypeError, KeyError, AttributeError,
                    json.JSONDecodeError):
                skipped += 1  # corrupt/partial file: healed by the next run
                continue
        if skipped:
            print(f"  WARNING [{season}]: skipped {skipped} unreadable box "
                  "score file(s) -- re-fetched by the next snapshot run")
        break  # ONE season only (the newest available in the try-order)
    if chosen is None:
        print("  no collected games for any candidate season -- skipping leaderboards")
        return {}
    if not rows_by_player:
        print("  no READABLE box scores in the collected season -- keeping "
              "the committed leaderboards")
        return {}

    # Score the target column (same default weights the model trains under).
    sys.path.insert(0, os.path.join(REPO_ROOT, "src", "model"))
    import scoring

    leaders = []
    for v in rows_by_player.values():
        row = {**v, "fantasy_points": scoring.score_row(v)}
        row.update(awards.efficiency(row))
        leaders.append(row)
    leaders.sort(key=lambda r: r["fantasy_points"], reverse=True)
    path = _in_dir(PROCESSED_DIR, "dashboard_leaderboards.json")
    _write(path, _stamp({"season": chosen, "leaders": leaders}, "local"))
    return {"season": chosen, "leaders": leaders}


def _games_by_season() -> dict:
    """Collected box-score counts for EVERY season directory -- the sidebar's
    per-season inventory ("games collected number for every season"). A
    season dir that exists but has no games yet (the upcoming one) counts 0
    instead of being silently absent."""
    import glob

    counts = {name: len(glob.glob(os.path.join(RAW_DIR, name, "games",
                                                "*.json")))
              for name in _available_raw_seasons()}
    counts.setdefault(espn_api.current_season_label(league=LEAGUE), 0)
    return counts


def _write_players(career: dict, history: dict) -> None:
    """data/dashboard_players.json -- the Player Profile index.

    Every all-history pool player with >=41 career GP or at least one
    official honour, carrying his career line, per-season log (the
    progression graph), official honours + points, championships and -- when
    he made the ladder -- GOAT rank/score, plus the per-season Finals MVP
    winners map and the five races' official winners map (the Awards
    Ladder's headline rows and official-vs-algorithm verdicts). Written only
    after a successful history build so a failed fetch never degrades a
    committed file."""
    import awards

    ladder = {row["player_id"]: row
              for row in (career.get("goat") or {}).get("rows") or []}
    honours_map = history.get("honours") or {}
    players = {}
    for source in history.get("players") or []:
        pid = int(source["player_id"])
        player_honours = honours_map.get(pid) or {}
        if ((source.get("gp") or 0) < awards.ALLTIME_MIN_GP
                and not player_honours):
            continue
        row = dict(source)
        row["honours"] = player_honours
        honour_table = awards.honours_weights(LEAGUE)
        row["honour_points"] = round(sum(
            honour_table.get(name, 0.0) * count
            for name, count in player_honours.items()), 1)
        placed = ladder.get(pid)
        row["goat_rank"] = placed.get("rank") if placed else None
        row["goat_score"] = placed.get("score") if placed else None
        players[str(pid)] = row
    path = _dash("dashboard_players.json")
    payload = _stamp({"players": players,
                      "meta": history.get("meta") or {},
                      "finals_mvp": history.get("finals_mvp") or {},
                      "official_winners": history.get("official_winners")
                      or {}}, "local")
    _write(path, payload, compact=True)
    print(f"  players: {len(players)}")


def _record_race_history(payloads: list) -> None:
    """Append today's race state to data/races/{season}.json -- the Awards
    Ladder's movement arrows and trend chart read these snapshots.

    Rules that keep it honest and small: one snapshot per UTC day, written
    only when the race content actually MOVED (a finished season freezes
    after its first snapshot or two instead of growing forever), the same
    day's snapshot replaced rather than duplicated when late box scores
    change it, and only the newest RACE_HISTORY_CAP snapshots kept."""
    if not payloads:
        return
    os.makedirs(RACES_DIR, exist_ok=True)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    for payload in payloads:
        races = payload.get("races") or {}
        label = payload.get("season")
        if not races or not label:
            continue
        projection = {
            key: [{field: row.get(field)
                   for field in ("player_id", "player_name", "rank", "score")}
                  for row in (rows or [])[:RACE_SNAPSHOT_TOP]]
            for key, rows in races.items()
        }
        path = os.path.join(RACES_DIR, f"{label}.json")
        doc = _read_json(path, None)
        if not isinstance(doc, dict) or not isinstance(doc.get("snapshots"),
                                                       list):
            doc = {"season": label, "snapshots": []}
        snapshots = doc["snapshots"]
        last = snapshots[-1] if snapshots else None
        if last is None:
            snapshots.append({"date": today, "races": projection})
            del snapshots[:-RACE_HISTORY_CAP]
        elif last.get("races") == projection:
            continue  # nothing moved (a finished season stops here forever)
        elif last.get("date") == today:
            last["races"] = projection  # same day, late box scores moved it
        else:
            snapshots.append({"date": today, "races": projection})
            del snapshots[:-RACE_HISTORY_CAP]
        doc.update({"season": label, "snapshots": snapshots})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1)
        print(f"  race history: {label} -> {path} "
              f"({len(snapshots)} snapshot(s))")


def refresh_awards(seasons_to_try: list) -> dict:
    """Award races + stat leaders for EVERY collected season, plus the
    all-league-history all-time boards, GOAT ladder (official honours) and
    the per-season games inventory.

    Season payloads/games counts are pure-local apart from the ROY race's
    rookie identities (ESPN debut years: the committed index and the
    all-history build for settled seasons, plus a direct profile fetch
    for the season being played, whose newcomers both of their 41-GP
    gates skip); the all-history half runs
    through history.py (ESPN + its cache, already switched to LEAGUE by
    set_league). When THAT fails the previous career sections and the
    dashboard_players file are kept, and the freshly computed season races
    still land -- a window-only ladder sneaking in on a bad network day
    would mislead far more than a stale-but-labelled one. With no debut
    records anywhere the four box-score races still build and the ROY race
    joins on the next successful profile fetch (never guessed from first
    appearance in the collected window: that would crown 2010 call-ups).

    CI SURVIVAL (why merged state exists): every CI checkout has data/raw/
    for the CURRENT season only, so rebuilding `seasons` from scratch would
    erase the historical payloads on the first successful run, collapse the
    games inventory to one entry, and feed history.build() a one-season
    window pool (shrinking the GOAT ladder and the player index). So:
    local seasons are rebuilt, every other committed season/inventory count
    is preserved, and when raw coverage is incomplete the window pool comes
    from the committed dashboard_players file projection instead of the
    local box scan. Envelope shape: {"seasons": {label: payload}, "window",
    "games_by_season", "alltime", "goat", "career_note",
    "season_aggregates"} -- the last one is the two-season MIP baseline
    (current + prior player sums) that keeps the race alive in a checkout
    holding only the current season's box scores."""
    import glob

    import awards
    import history as history_mod

    prior = _read_json(_dash("dashboard_awards.json"), {})
    prior_seasons = dict(prior.get("seasons") or {})
    labels = [s for s in dict.fromkeys(seasons_to_try)
              if glob.glob(os.path.join(RAW_DIR, s, "games", "*.json"))]
    if not labels:
        print("  no collected games for any candidate season -- skipping awards")
        return {}

    # Window pool + the all-history build FIRST: the ROY race needs each
    # season's rookies (ESPN debut years), which only the all-history build
    # or the committed index from a previous one can supply -- box scores
    # can't tell a rookie from a ten-year vet.
    players_payload = _read_json(_dash("dashboard_players.json"), {})
    if prior_seasons and not set(prior_seasons) <= set(labels):
        # Partial local raw (every CI run): reuse the committed player
        # projection as the window pool -- it already carries career lines,
        # seasons, peak and team for everyone the box scan would find.
        window_players = list((players_payload.get("players") or {}).values())
        print(f"  window pool: {len(window_players)} committed players "
              "(raw covers one season only)")
    else:
        window_players = awards.alltime_players(league=LEAGUE)
    if not window_players:
        print("  no window players to build careers from -- keeping the "
              "previous career sections")
        window_players = None

    hist = None
    if window_players:
        try:
            history_mod.set_league(LEAGUE)
            hist = history_mod.build(window_players)
        except Exception as exc:  # noqa: BLE001 -- collector must stay resumable
            print(f"  all-history fetch failed ({type(exc).__name__}: {exc}) -- "
                  "keeping the previous career sections/players file")

    # {player_id: debut year} for the rookies: the committed index's
    # records first (stable facts, still the fallback when history just
    # failed), then hist's fresh entries win. Both sources draw from a
    # pool gated at 41 career GP, so a season still being played has its
    # newcomers in NEITHER -- the current-season fetch below reaches them.
    debut_of: dict = {}
    for pid, row in (players_payload.get("players") or {}).items():
        if row.get("debut"):
            debut_of[int(row.get("player_id") or pid)] = int(row["debut"])
    for row in (hist or {}).get("players") or []:
        if row.get("debut"):
            debut_of[int(row["player_id"])] = int(row["debut"])

    # The in-season ROY roster: whoever has actually appeared in the
    # current season's collected box scores and still has no debut record
    # -- exactly the players both 41-GP gates above skip. ensure_debuts
    # fetches their athlete profiles (ESPN's full-history rows carry the
    # TRUE debut, so a veteran who merely first appears in the collected
    # window never reads as a rookie) and returns only what it could
    # confirm; a failed fetch leaves the race honestly empty instead of
    # guessing a first-appearance year (that would crown 2010 call-ups).
    current = espn_api.current_season_label(league=LEAGUE)
    if current in labels:
        box_ids = {int(p["player_id"]) for p in awards.aggregate_players(
            current, raw_dir=RAW_DIR, league=LEAGUE)}
        history_mod.set_league(LEAGUE)
        try:
            fresh_debuts = history_mod.ensure_debuts(box_ids - set(debut_of))
        except Exception as exc:  # noqa: BLE001 -- the races must still land
            print(f"  WARNING: in-season debut fetch failed "
                  f"({type(exc).__name__}: {exc}) -- the ROY race keeps "
                  "its previous identities")
            fresh_debuts = {}
        debut_of.update(fresh_debuts)
        if fresh_debuts:
            print(f"  debut records: +{len(fresh_debuts)} fetched for "
                  f"{current}'s box-score players")
    if not debut_of:
        print("  no debut records anywhere -- this pass builds the four "
              "box-score races; the ROY race joins on the next successful "
              "profile fetch")

    season_payloads = []
    aggregates = dict(prior.get("season_aggregates") or {})
    for season in labels:
        rookies = ({pid for pid, debut in debut_of.items()
                    if debut == awards.season_start_year(season)}
                   if debut_of else None)
        try:
            payload = awards.build_payload(season, league=LEAGUE,
                                           rookies=rookies,
                                           season_aggregates=aggregates)
        except Exception as exc:  # noqa: BLE001 -- one bad season must not kill the build
            print(f"  WARNING [{season}]: awards build failed "
                  f"({type(exc).__name__}: {exc}) -- keeping its previous payload")
            continue
        if payload:
            season_payloads.append(payload)
    rebuilt = {p["season"]: p for p in season_payloads}
    merged_seasons = {**{label: rows for label, rows in prior_seasons.items()
                         if label not in rebuilt}, **rebuilt}
    if not merged_seasons:
        return {}
    if season_payloads:
        _record_race_history(season_payloads)

    # Career half: freshly built when history succeeded, else whatever the
    # committed envelope already carries (its window/alltime/goat/career_note).
    envelope = {key: value for key, value in prior.items()
                if key not in ("seasons", "games_by_season",
                               "_generated_utc", "source")}
    if hist and window_players:
        career = None
        try:
            career = awards.build_career(list(merged_seasons.values()),
                                         players=window_players,
                                         history=hist, league=LEAGUE)
        except Exception as exc:  # noqa: BLE001 -- keep the previous career half
            print(f"  WARNING: career build failed ({type(exc).__name__}: "
                  f"{exc}) -- keeping the previous career sections")
        if career:
            envelope.update(career)
        else:
            print("  career build empty -- keeping previous career sections")
    envelope["seasons"] = merged_seasons
    envelope["games_by_season"] = {
        **(prior.get("games_by_season") or {}), **_games_by_season()}
    # MIP's prior-season baseline: only the current season (which becomes
    # NEXT season's prior at the flip) and its predecessor are ever read
    # back, so prune to those two instead of accumulating every rebuilt
    # season's player sums in the envelope forever.
    keep = {current, awards.previous_season(current, LEAGUE)}
    envelope["season_aggregates"] = {
        label: snap for label, snap in aggregates.items() if label in keep}
    path = _dash("dashboard_awards.json")
    _write(path, _stamp(envelope, "local"))
    if hist:
        _write_players(envelope, hist)
    return envelope


def _as_date(value) -> date | None:
    """Parse the ISO timestamps ESPN puts in schedule rows."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


PROJECTIONS_SCHEMA_VERSION = "1.0"


def _model_file_for_league() -> str:
    """Committed single-stage model for the current league."""
    name = "proj_model.txt" if LEAGUE == "nba" else "proj_model_wnba.txt"
    return os.path.join(REPO_ROOT, "models", name)


def _model_version(model_path: str) -> str:
    """Short content hash so a snapshot names the exact model artifact."""
    import hashlib

    try:
        with open(model_path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()[:12]
        return f"sha256:{digest}"
    except OSError:
        return "unknown"


def _projection_row_record(row: dict) -> dict:
    """Normalise one projection row for the published snapshot schema."""
    date_value = row.get("date")
    game_date = str(date_value)[:10] if date_value else ""
    return {
        "game_id": str(row.get("game_id")),
        "date": row.get("date"),
        "game_date": game_date,
        "season": row.get("season"),
        "player_id": row.get("player_id"),
        "player_name": row.get("player_name"),
        "team_id": row.get("team_id"),
        "opponent_id": row.get("opponent_id"),
        "is_home": row.get("is_home"),
        "position": row.get("position"),
        "projected_points": float(row.get("projected_points") or 0),
        "naive_points": (
            float(row["naive_points"])
            if row.get("naive_points") is not None else None
        ),
    }


def write_projection_snapshot(payload: dict, league: str = None) -> dict:
    """Write the day's IMMUTABLE projection snapshot (JSON + CSV) under
    data/projections/{league}/{snapshot_date}.{json,csv}.

    The first run of each UTC day is frozen: later intraday runs refresh the
    live dashboard fallback + accuracy ledger, but never rewrite a snapshot
    that already exists -- no retro-fitting a projection after tip-off.
    Returns the snapshot envelope, or {} when nothing was written (no
    projections / file already present).
    """
    import csv

    if not payload or not payload.get("projections"):
        return {}
    league_slug = leagues.validate(league or LEAGUE)
    stamp = payload.get("_generated_utc") or time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    snapshot_date = str(stamp)[:10]
    out_dir = os.path.join(DATA_DIR, "projections", league_slug)
    json_path = os.path.join(out_dir, f"{snapshot_date}.json")
    csv_path = os.path.join(out_dir, f"{snapshot_date}.csv")
    if os.path.exists(json_path):
        return {}

    rows = [_projection_row_record(r) for r in payload.get("projections") or []]
    rows.sort(key=lambda r: (
        str(r.get("game_date") or ""), str(r.get("game_id") or ""),
        -float(r.get("projected_points") or 0)))
    games = sorted({r["game_id"] for r in rows})
    tips = sorted(str(r["date"]) for r in rows if r.get("date"))
    weights = payload.get("weights") or {}
    model_file = payload.get("model") or (
        "proj_model.txt" if league_slug == "nba" else "proj_model_wnba.txt")
    envelope = {
        "schema_version": PROJECTIONS_SCHEMA_VERSION,
        "league": league_slug,
        "league_display": leagues.display(league_slug),
        "season": payload.get("season"),
        "snapshot_date": snapshot_date,
        "generated_utc": stamp,
        "_generated_utc": stamp,
        "source": payload.get("source") or "local",
        "freshness": {
            "generated_utc": stamp,
            "window_days": payload.get("window_days"),
            "game_count": len(games),
            "projection_count": len(rows),
            "latest_tipoff_utc": tips[-1] if tips else None,
        },
        "model": {"file": model_file,
                  "version": payload.get("model_version") or "unknown"},
        "weights": weights,
        "games": len(games),
        "projections": rows,
    }
    os.makedirs(out_dir, exist_ok=True)
    # Atomic-ish write: a crash mid-write must not leave a partial committed
    # snapshot; write the CSV first, JSON last (existence = snapshot exists).
    fieldnames = [
        "schema_version", "league", "season", "snapshot_date",
        "generated_utc", "model_version", "game_id", "game_date", "date",
        "player_id", "player_name", "team_id", "opponent_id", "is_home",
        "position", "projected_points", "naive_points",
    ]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                "schema_version": PROJECTIONS_SCHEMA_VERSION,
                "league": league_slug,
                "season": envelope["season"],
                "snapshot_date": snapshot_date,
                "generated_utc": stamp,
                "model_version": envelope["model"]["version"],
                **{key: row.get(key) for key in fieldnames
                   if key in row},
            })
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(envelope, f, separators=(",", ":"))
    print(f"  projection snapshot: wrote {len(rows)} rows to "
          f"data/projections/{league_slug}/{snapshot_date}.json/.csv")
    return envelope


def refresh_projections(season: str, horizon_days: int = 21) -> dict:
    """Build the rolling near-term projection fallback when a model exists.

    Both leagues carry their own model (models/proj_model.txt for the NBA,
    models/proj_model_wnba.txt for the WNBA) trained on that league's box
    scores only. The deployed Streamlit app cannot rebuild the historical
    feature table from thousands of raw game files, so the collector
    publishes projections for a rolling near-term window here.

    Also writes the day's immutable machine-readable snapshot under
    data/projections/{league}/ (JSON + CSV) for the public track record and
    the read-only API/MCP layer. Missing model/training data is a normal
    bootstrap state and must not break the daily collector: the previous
    fallback (if any) is deliberately left untouched.
    """
    import pandas as pd

    schedule_path = os.path.join(RAW_DIR, season, "schedule.csv")
    model_path = _model_file_for_league()
    positions_path = os.path.join(RAW_DIR, "player_positions.json")
    if not os.path.exists(schedule_path):
        print("  no current schedule -- skipping projections")
        return {}
    if not os.path.exists(model_path):
        print("  no trained model -- skipping projections (train.py first)")
        return {}
    if not os.path.exists(positions_path):
        print("  no current positions -- skipping projections")
        return {}

    try:
        sys.path.insert(0, os.path.join(REPO_ROOT, "src", "model"))
        import load_historical
        import predict
        import scoring

        with open(schedule_path, newline="", encoding="utf-8") as f:
            schedule = pd.read_csv(f)
        schedule["game_id"] = schedule["game_id"].astype(str)
        today = datetime.now(timezone.utc).date()
        dates = schedule["date"].map(_as_date)
        window_end = today + timedelta(days=horizon_days)
        selected = schedule[
            (dates >= today) & (dates <= window_end)
            & (schedule["status"] != "STATUS_FINAL")
        ]
        if selected.empty:
            print(f"  no {LEAGUE.upper()} {season} games in the next "
                  f"{horizon_days} days -- keeping existing projections")
            return {}

        history = load_historical.load_all_seasons(league=LEAGUE)
        positions = load_historical.load_positions(league=LEAGUE)
        model = predict.load_model(model_path)
        projections = predict.project_upcoming(
            history, schedule, positions,
            game_ids=selected["game_id"].tolist(), model=model,
            league=LEAGUE,
        )
        if projections.empty:
            print("  projection model produced no rows -- keeping existing file")
            return {}

        # Muse #21: apply expanding-window horizon bias correction (out-of-sample).
        # Correction per bucket = mean(actual-projected) of prior settled rows in
        # that bucket; applied to future projections only (no row uses its own outcome).
        bias_meta = {"applied": False, "method": "expanding_window_mean_bias", "min_prior": 50}
        try:
            sys.path.insert(0, os.path.join(REPO_ROOT, "src", "model"))
            import bias_correction as _bc
            settled = _bc.load_settled(season, league=LEAGUE)
            bc_block = _bc.expanding_window_bias(settled, min_prior=_bc.MIN_PRIOR_DEFAULT)
            latest_corr = bc_block.get("latest_correction") or {}
            bias_meta.update({
                "applied": True,
                "n_settled": int(len(settled)),
                "latest_correction": latest_corr,
                "overall": bc_block.get("overall"),
            })
        except Exception as bc_err:  # noqa: BLE001
            print(f"  WARNING: bias correction unavailable: {type(bc_err).__name__}: {bc_err}")
            latest_corr = {}

        records = json.loads(projections.to_json(orient="records"))
        for row in records:
            game_date = _as_date(row.get("date"))
            bucket = _projection_bucket((game_date - today).days) if game_date is not None else None
            raw = float(row.get("projected_points") or 0.0)
            corr = float(latest_corr.get(bucket) or 0.0) if bucket else 0.0
            row["projected_points_raw"] = round(raw, 4)
            row["bias_correction"] = round(corr, 4)
            row["horizon_bucket"] = bucket
            row["projected_points"] = round(max(0.0, raw + corr), 4)

        model_file = os.path.basename(model_path)
        payload = _stamp({
            "schema_version": PROJECTIONS_SCHEMA_VERSION,
            "league": LEAGUE,
            "season": season,
            "window_days": horizon_days,
            "games": int(projections["game_id"].nunique()),
            "model": model_file,
            "model_version": _model_version(model_path),
            "weights": scoring.DEFAULT_POINTS_WEIGHTS,
            "bias_correction": bias_meta,
            "projections": records,
        }, "local")
        payload["generated_utc"] = payload.get("_generated_utc")
        path = _dash("dashboard_projections.json")
        _write(path, payload)
        write_projection_snapshot(payload, LEAGUE)
        return payload
    except Exception as e:  # noqa: BLE001 -- collector must remain resumable
        print(f"  WARNING: projection refresh skipped: {type(e).__name__}: {e}")
        return {}


# --- projection accuracy ledger -------------------------------------------
# dashboard_projections.json is overwritten every run, so nothing could ever
# say how good a projection was. The ledger keeps the LAST projection per
# (game, player, horizon bucket) for games not yet settled; once a game's box
# score exists, each stored projection moves to the accuracy trail with its
# real final. The dashboard then shows error BY HORIZON (same day vs three
# weeks out) from measured finals instead of asking anyone to trust the model.
# Both leagues run the same ledger with their own model and raw tree; the
# WNBA trees carry a _wnba suffix so season labels never share a folder.

PROJECTION_BUCKETS = (
    ("Same day", 0, 0),
    ("1-2 days out", 1, 2),
    ("3-7 days out", 3, 7),
    ("8-14 days out", 8, 14),
    ("15-21 days out", 15, 21),
)


def _projection_bucket(days_before: int):
    """Horizon label for a projection made `days_before` the game, or None
    outside the published window (which is simply not recorded)."""
    for label, lo, hi in PROJECTION_BUCKETS:
        if lo <= days_before <= hi:
            return label
    return None


def _proj_paths(season: str) -> tuple:
    """(pending ledger CSV, settled accuracy trail CSV) for one season and
    the current league. The NBA keeps the original un-suffixed directories;
    the WNBA uses projection_ledger_wnba / projection_accuracy_wnba."""
    suffix = "" if LEAGUE == "nba" else "_wnba"
    return (os.path.join(DATA_DIR, f"projection_ledger{suffix}",
                         f"{season}.csv"),
            os.path.join(DATA_DIR, f"projection_accuracy{suffix}",
                         f"{season}.csv"))


def _actual_points(season: str) -> tuple:
    """({(game_id, player_id): {"fp", "played", "name"}}, {settled game
    ids}) from this season's raw box scores, priced with scoring.score_row
    -- the exact target the projection model was trained on, so projected
    and actual are never in different units. A box-score row flagged
    did_not_play is a real 0 (that is what a points league scores it); a
    game whose file exists counts as settled even for players with no row
    in it (see the caller: those are recorded, not scored as 0). An
    unreadable file is skipped with a warning, never fatal -- the next
    snapshot run re-fetches it."""
    import glob

    sys.path.insert(0, os.path.join(REPO_ROOT, "src", "model"))
    import scoring

    actuals: dict = {}
    games: set = set()
    skipped = 0
    for path in sorted(glob.glob(
            os.path.join(RAW_DIR, season, "games", "*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
            rows = payload.get("players") or []
            if not isinstance(rows, list):
                raise ValueError("players field is not a list")
            # The file is named by game id, so the game is settled even if
            # no player row in it parses.
            games.add(os.path.splitext(os.path.basename(path))[0])
            for row in rows:
                if row.get("game_id") is None or row.get("player_id") is None:
                    continue
                key = (str(row["game_id"]), str(row["player_id"]))
                dnp = bool(row.get("did_not_play"))
                actuals[key] = {
                    "fp": 0.0 if dnp else scoring.score_row(row),
                    "played": not dnp,
                    "name": row.get("player_name") or "",
                }
        except (OSError, ValueError, TypeError, KeyError, AttributeError,
                json.JSONDecodeError):
            skipped += 1
            continue
    if skipped:
        print(f"  WARNING [{season}]: skipped {skipped} unreadable box "
              "score file(s) while settling projections -- kept pending")
    return actuals, games


def _settled_summary(scored, all_rows) -> dict:
    """Aggregate one season's scored trail rows into the dashboard shape:
    horizon buckets, projection-band calibration, naive-baseline comparison,
    residual time series and settlement counts."""
    import pandas as pd

    sys.path.insert(0, os.path.join(REPO_ROOT, "src", "model"))
    import calibration

    buckets = []
    for label, _, _ in PROJECTION_BUCKETS:
        b = scored[scored["bucket"] == label]
        if b.empty:
            continue
        err = b["actual"] - b["projected"]
        entry = {
            "bucket": label,
            "n": int(len(b)),
            "mae": round(float(err.abs().mean()), 2),
            "bias": round(float(err.mean()), 2),
            "rmse": round(float((err ** 2).mean() ** 0.5), 2),
        }
        if "naive_points" in b.columns:
            naive = pd.to_numeric(b["naive_points"], errors="coerce")
            mask = naive.notna()
            if mask.any():
                naive_err = (b.loc[mask, "actual"] - naive[mask]).abs()
                entry["naive_mae"] = round(float(naive_err.mean()), 2)
                entry["n_naive"] = int(mask.sum())
        buckets.append(entry)

    overall = calibration.error_metrics(
        scored["projected"].tolist(), scored["actual"].tolist())
    bands = calibration.projection_bands(
        scored["projected"].tolist(), scored["actual"].tolist())

    naive_block = {"n": 0, "mae": None, "model_mae": None, "delta": None, "bias": None}
    if "naive_points" in scored.columns:
        naive_all = pd.to_numeric(scored["naive_points"], errors="coerce")
        mask = naive_all.notna()
        if mask.any():
            model_mae = float(
                (scored.loc[mask, "actual"]
                 - scored.loc[mask, "projected"]).abs().mean())
            naive_mae = float(
                (scored.loc[mask, "actual"] - naive_all[mask]).abs().mean())
            naive_block = {
                "n": int(mask.sum()),
                "mae": round(naive_mae, 2),
                "model_mae": round(model_mae, 2),
                "delta": round(model_mae - naive_mae, 2),
                # Same-row bias (actual - projected) on the naive subset, so
                # the proof strip can disclose live bias next to the paired
                # MAE comparison (#20) instead of borrowing the overall bias.
                "bias": round(float(
                    (scored.loc[mask, "actual"]
                     - scored.loc[mask, "projected"]).mean()), 2),
            }

    series = []
    if "date" in scored.columns:
        records = scored[["date", "projected", "actual"]].to_dict("records")
        series = calibration.error_series_by_date(records)

    return {
        "buckets": buckets,
        "bands": bands,
        "overall": {
            "n": overall["n"],
            "mae": round(overall["mae"], 2) if overall["mae"] is not None else None,
            "bias": round(overall["bias"], 2) if overall["bias"] is not None else None,
            "rmse": round(overall["rmse"], 2) if overall["rmse"] is not None else None,
        },
        "naive": naive_block,
        "series": series,
        "scored": int(len(scored)),
        "no_player_row": int(
            pd.to_numeric(all_rows["actual"], errors="coerce").isna().sum()),
        "dnp_zero": int(
            (pd.to_numeric(all_rows["played"], errors="coerce") == 0).sum()),
        "pending": 0,
    }


def refresh_projection_accuracy(season: str, payload: dict = None) -> dict:
    """Advance the projection ledger and rebuild the accuracy fallback.

    1. Upsert this run's fresh projections (only when `payload` was just
       written -- re-upserting an old file would file stale numbers under
       today's horizon bucket) keyed by (game, player, bucket), so the file
       stays bounded: at most one row per horizon per projected player.
    2. Move every ledger row whose game now has a box score to the settled
       accuracy trail with its real final, and drop it from the ledger.
    3. Rebuild data/dashboard[_wnba]_projection_accuracy.json from ALL
       settled trails for this league, per season and per horizon bucket,
       with projection-band calibration, naive-baseline MAE and a residual
       time series.

    Honest by construction: players projected but absent from a settled
    game's box score are recorded with an EMPTY actual (counted in the
    note, excluded from the error math) rather than scored as 0 -- nobody
    can tell "didn't play" from "left the team" after the fact, and
    inventing a 0 would overstate the model's error in a way the data
    can't back. Did-not-play rows ARE in the box score and score their
    real 0. A season with no ledger at all is an honest empty, never a
    fabricated table. Both leagues run this path with their own model/raw
    tree.
    """
    import pandas as pd

    ledger_path, accuracy_path = _proj_paths(season)
    today = datetime.now(timezone.utc).date()
    key_cols = ["game_id", "player_id", "bucket"]
    ledger_cols = key_cols + ["date", "team_id", "position",
                              "projected_points", "naive_points",
                              "snapshot_date"]
    trail_cols = key_cols + ["date", "player_name", "position", "projected",
                             "naive_points", "actual", "played"]

    def _read(path, cols):
        if not os.path.exists(path):
            return pd.DataFrame(columns=cols)
        try:
            df = pd.read_csv(path, dtype=str)
        except (OSError, ValueError):
            print(f"  WARNING: {path} unreadable -- starting a fresh one")
            return pd.DataFrame(columns=cols)
        # Old files lack newer columns (date/naive_points): add them blank
        # rather than dropping the file's real settled history.
        for col in cols:
            if col not in df.columns:
                df[col] = pd.NA
        return df.reindex(columns=cols)

    ledger = _read(ledger_path, ledger_cols)
    trail = _read(accuracy_path, trail_cols)

    # 1. Upsert this run's projections by (game, player, bucket).
    if payload and str(payload.get("season")) == str(season):
        fresh = []
        for row in payload.get("projections") or []:
            game_date = _as_date(row.get("date"))
            if game_date is None or row.get("player_id") is None:
                continue
            bucket = _projection_bucket((game_date - today).days)
            if bucket is None:
                continue  # outside the published window: not recorded
            naive_value = row.get("naive_points")
            fresh.append({
                "game_id": str(row.get("game_id")),
                "player_id": str(row.get("player_id")),
                "bucket": bucket,
                "date": row.get("date"),
                "team_id": str(row.get("team_id")),
                "position": row.get("position"),
                "projected_points": float(row.get("projected_points") or 0),
                "naive_points": naive_value,
                "snapshot_date": today.isoformat(),
            })
        if fresh:
            ledger = pd.concat([ledger, pd.DataFrame(fresh)],
                               ignore_index=True)
            # keep="last": the newest run's value wins inside a bucket.
            ledger = ledger.drop_duplicates(key_cols, keep="last")

    # 2. Settle rows whose game has a box score.
    actuals, settled_games = _actual_points(season)
    if not ledger.empty:
        is_settled = ledger["game_id"].isin(settled_games)
        settled = ledger[is_settled]
        if not settled.empty:
            settled_rows = []
            for _, r in settled.iterrows():
                hit = actuals.get((r["game_id"], r["player_id"]))
                naive_value = r.get("naive_points")
                if pd.isna(naive_value):
                    naive_value = ""
                settled_rows.append({
                    "game_id": r["game_id"],
                    "player_id": r["player_id"],
                    "bucket": r["bucket"],
                    "date": r.get("date") or "",
                    "player_name": hit["name"] if hit else "",
                    "position": r.get("position") or "",
                    "projected": float(r["projected_points"] or 0),
                    # Empty (not 0) when the player has no box-score row:
                    # the note counts those, the error math skips them.
                    "actual": float(hit["fp"]) if hit else "",
                    "played": int(hit["played"]) if hit else "",
                    "naive_points": naive_value,
                })
            trail = pd.concat([trail, pd.DataFrame(settled_rows)],
                              ignore_index=True)
            trail = trail.drop_duplicates(key_cols, keep="last")
            ledger = ledger[~is_settled]

    # 3. Rebuild the dashboard aggregate from EVERY settled trail, so a
    #    finished season keeps its record and the selector can show it.
    #    The trail is persisted FIRST so this run's settled rows are part
    #    of this run's aggregate, not tomorrow's.
    trail_dir = os.path.dirname(accuracy_path)
    if not trail.empty:
        os.makedirs(trail_dir, exist_ok=True)
        trail.sort_values(key_cols + ["position"]).to_csv(
            accuracy_path, index=False)
    seasons_payload = {}
    if os.path.isdir(trail_dir):
        for name in sorted(os.listdir(trail_dir)):
            if not name.endswith(".csv"):
                continue
            df = _read(os.path.join(trail_dir, name), trail_cols)
            if df.empty:
                continue
            actual = pd.to_numeric(df["actual"], errors="coerce")
            projected = pd.to_numeric(df["projected"], errors="coerce")
            scored = df[actual.notna() & projected.notna()].copy()
            scored["actual"] = actual[scored.index]
            scored["projected"] = projected[scored.index]
            seasons_payload[name[:-4]] = _settled_summary(scored, df)
    # The season being refreshed carries the live pending count.
    entry = seasons_payload.setdefault(season, {
        "buckets": [], "bands": [], "series": [],
        "overall": {"n": 0, "mae": None, "bias": None, "rmse": None},
        "naive": {"n": 0, "mae": None, "model_mae": None, "delta": None},
        "scored": 0, "no_player_row": 0, "dnp_zero": 0, "pending": 0})
    entry["pending"] = int(len(ledger))

    sys.path.insert(0, os.path.join(REPO_ROOT, "src", "model"))
    import scoring
    import nba_issue16
    out = _stamp({
        "schema_version": PROJECTIONS_SCHEMA_VERSION,
        "league": LEAGUE,
        "bucket_order": [b[0] for b in PROJECTION_BUCKETS],
        "weights": scoring.DEFAULT_POINTS_WEIGHTS,
        "seasons": seasons_payload,
    }, "local")
    # Muse #16: horizon calibration + error decomposition blocks.
    # NBA-only: build_blocks() reads NBA settled trail paths; do not copy
    # NBA calibration/decomposition into WNBA payloads (would be wrong).
    if LEAGUE == "nba":
        for key, value in nba_issue16.build_blocks().items():
            out.setdefault(key, value)
    out["generated_utc"] = out.get("_generated_utc")
    _write(_dash("dashboard_projection_accuracy.json"), out)

    # Persist the pending ledger: it shrinks as games settle. An empty
    # ledger is deleted rather than left as a header-only file.
    if ledger.empty:
        if os.path.exists(ledger_path):
            os.remove(ledger_path)
    else:
        os.makedirs(os.path.dirname(ledger_path), exist_ok=True)
        ledger.sort_values(["date", "game_id", "player_id", "bucket"]).to_csv(
            ledger_path, index=False)
    print(f"  projection ledger [{LEAGUE.upper()}]: {len(ledger)} pending, "
          f"{len(trail)} settled row(s) on the trail")
    return out


def refresh_hotform(season: str) -> dict:
    """Who's-hot board: each player's last-window Game Score vs his own
    season mean, from the CURRENT season's collected box scores.

    The deployed app cannot scan ~2,000 raw game files, so the rolling
    window is computed here and committed (same reason as the awards
    races). An EMPTY result is written as an empty board carrying the
    season rather than leaving the previous file in place: a stale hot
    list from another season shown as "now" would mislead, whereas an
    empty board lets the dashboard say honestly that nobody has met the
    sample floor yet (never an invented ranking).
    """
    import awards

    rows = awards.hot_form(season, league=LEAGUE)
    payload = _stamp({
        "season": season,
        "window": awards.HOTFORM_WINDOW,
        "min_gp": awards.HOTFORM_MIN_GP,
        "min_window": awards.HOTFORM_MIN_WINDOW,
        "top": awards.HOTFORM_TOP,
        "formula": awards.gmsc_formula_text(),
        "players": rows,
    }, "local")
    path = _dash("dashboard_hotform.json")
    _write(path, payload)
    return payload


def main(argv=None) -> None:
    """Refresh one league per pass (default NBA); pass --league nba wnba to
    do both in one process, which is what the daily workflow runs."""
    parser = argparse.ArgumentParser(
        description="refresh the committed dashboard fallback files")
    parser.add_argument("--league", nargs="+", default=["nba"],
                        choices=list(leagues.LEAGUES),
                        help="league(s) to refresh (default: nba)")
    args = parser.parse_args(argv)

    for league in args.league:
        set_league(league)
        current = espn_api.current_season_label(league=LEAGUE)
        candidates = season_candidates()

        print(f"Refreshing dashboard fallbacks ({leagues.display(LEAGUE)})...")
        refresh_teams()
        refresh_standings(standings_candidates())
        refresh_injuries()
        refresh_schedule(current)
        refresh_postseason_schedule()
        refresh_positions()
        refresh_leaderboards(candidates)
        refresh_awards(candidates)
        # Who's-hot board off the current season's box scores (rolling
        # Game Score window); written even when empty so a stale hot list
        # can never masquerade as this season's.
        refresh_hotform(current)
        # Near-term projections for the deployed app -- one model per
        # league (models/proj_model[_wnba].txt); silently skipped until
        # that league's model exists (bootstrap state). The payload also
        # writes the day's immutable snapshot and feeds the accuracy ledger
        # below, which settles stored projections against finals and
        # rebuilds the accuracy fallback even when today's projection run
        # was skipped.
        payload = refresh_projections(current)
        refresh_projection_accuracy(current, payload)
    print("Done.")


if __name__ == "__main__":
    main()
