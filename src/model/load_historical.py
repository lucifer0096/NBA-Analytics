"""Load this project's OWN collector output into one training table.

Unlike FPL-Analytics (which needs a third-party archive for finished
seasons), every season here comes from the same place: this repo's own
collector snapshots under data/raw/{season}/games/*.json -- one parsed
box-score file per finalized game, written by snapshot.py. That means:

- one schema for the whole 2010-11..present window (no per-era column
  reconciliation -- the single hardest part of the FPL loader simply
  doesn't exist here);
- player identity is ESPN's athlete id, which is stable across seasons
  (verified: box-score athlete.id is the same numeric id the roster
  endpoint uses), so rolling features can group by `player_id` directly
  -- no FPL-style "element id resets every season" trap;
- team scores/schedule context join from each season's schedule.csv,
  which the same collector wrote (giving every player row its game's
  final team scores -- the input to team/opponent form features).

POSITION: joined from data/raw/player_positions.json, the collector's
CURRENT-state position map (see snapshot_player_positions for why it's
current-only: ESPN's roster endpoint ignores its season param). Active
players get G/F/C; players who've since retired come back UNK. Position
is intentionally NOT a model feature (it would encode "how modern is
this row" via missingness) -- it exists for the lineup optimizer's slot
constraints, which only ever act on today's players anyway.
"""

import glob
import json
import os
import re
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "collector"))

import leagues  # noqa: E402
import scoring  # noqa: E402

REPO_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
RAW_DIR = os.path.join(REPO_ROOT, "data", "raw")
PROCESSED_DIR = os.path.join(REPO_ROOT, "data", "processed")

SEASON_DIR_RE = re.compile(r"^\d{4}-\d{2}$")


def _resolve_raw_dir(league: str = "nba", raw_dir: str = None) -> str:
    """Raw data root for `league`: NBA keeps the module-level RAW_DIR so
    existing tests can monkeypatch it, the WNBA resolves through leagues.py
    (data/raw_wnba) unless an explicit override is passed."""
    if raw_dir is not None:
        return raw_dir
    if leagues.validate(league) == "nba":
        return RAW_DIR
    return leagues.raw_dir(league)

# The deliberate modeling window: pre-2010 seasons exist in the API but are
# not part of the default table. The upper bound is deliberately dynamic --
# once the collector starts a new season, its collected games are included
# without a code change or a stale season-list update.
MIN_MODELING_SEASON = 2010


def default_seasons(league: str = "nba", raw_dir: str = None) -> list:
    """Collected seasons from the modeling window, oldest first.

    This is based on what is actually on disk rather than a hard-coded
    `2010-11..2026-27` list. That keeps the current/upcoming season in the
    training/projection input automatically while still excluding pre-2010
    history by default. Plain single-year labels (the WNBA) sort as
    years; the NBA's YYYY-YY labels sort by their start year.
    """
    try:
        seasons = available_seasons(league, raw_dir)
    except TypeError:
        # Backward-compatible with monkeypatches/tests that stub
        # available_seasons() with a zero-arg callable.
        seasons = available_seasons()
    return sorted(
        (season for season in seasons
         if int(str(season)[:4]) >= MIN_MODELING_SEASON),
        key=lambda s: int(str(s)[:4]),
    )


def available_seasons(league: str = "nba", raw_dir: str = None) -> list:
    """Season labels that actually have collected games on disk."""
    base = _resolve_raw_dir(league, raw_dir)
    if not os.path.isdir(base):
        return []
    pattern = leagues.season_dir_re(league)
    seasons = [
        name for name in os.listdir(base)
        if pattern.fullmatch(name)
        and os.path.isdir(os.path.join(base, name, "games"))
    ]
    return sorted(seasons, key=lambda s: int(str(s)[:4]))


def load_positions(league: str = "nba", raw_dir: str = None) -> pd.DataFrame:
    """Current player -> position (G/F/C) map; empty frame if never fetched."""
    path = os.path.join(_resolve_raw_dir(league, raw_dir), "player_positions.json")
    if not os.path.exists(path):
        return pd.DataFrame(columns=["player_id", "position", "team_id"])
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    rows = payload.get("players") if isinstance(payload, dict) else payload
    df = pd.DataFrame(rows or [])
    if df.empty:
        return pd.DataFrame(columns=["player_id", "position", "team_id"])
    # A player can appear on two current rosters' lists (rare trades between
    # the two fetches) -- keep the first; position is what matters here.
    return df.drop_duplicates(subset="player_id")[["player_id", "position", "team_id"]]


def load_schedule(season: str, league: str = "nba",
                  raw_dir: str = None) -> pd.DataFrame:
    """One season's schedule.csv (the same file the collector maintains)."""
    path = os.path.join(_resolve_raw_dir(league, raw_dir), season, "schedule.csv")
    if not os.path.exists(path):
        return pd.DataFrame()
    return pd.read_csv(path)


def load_season_games(season: str, league: str = "nba",
                      raw_dir: str = None) -> pd.DataFrame:
    """All parsed box scores for one season -> one player-game DataFrame,
    with the game's final team scores and schedule context joined in."""
    games_dir = os.path.join(_resolve_raw_dir(league, raw_dir), season, "games")
    files = sorted(glob.glob(os.path.join(games_dir, "*.json")))
    if not files:
        return pd.DataFrame()

    player_rows = []
    for path in files:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        players = payload.get("players") or []
        player_rows.extend(players)
    df = pd.DataFrame(player_rows)
    df["season"] = season

    # Join team-level game context (final scores, home assignment as the
    # SCHEDULE sees it) from schedule.csv -- used by team/opponent form.
    sched = load_schedule(season, league=league, raw_dir=raw_dir)
    if not sched.empty:
        sched = sched[["game_id", "home_score", "away_score", "home_id", "away_id"]].copy()
        merged = df.merge(sched, on="game_id", how="left")
        # Cross-check: box-score and schedule home/away assignment must agree
        # for rows where both exist (they're written by two different ESPN
        # endpoints -- a mismatch would silently corrupt team form). Player
        # rows carry no `home_id` of their own: the box score's home team is
        # reconstructed from the row's is_home/team_id/opponent_id.
        box_home = merged["team_id"].where(merged["is_home"], merged["opponent_id"])
        both = merged["home_id"].notna()
        disagrees = both & (box_home != merged["home_id"])
        if disagrees.any():
            print(f"  WARNING [{season}]: {int(disagrees.sum())} rows where box-score "
                  f"and schedule disagree on home team -- schedule context dropped "
                  f"for those rows")
        merged.loc[disagrees, ["home_score", "away_score"]] = pd.NA
        df = merged.drop(columns=["home_id", "away_id"])
        df["team_score"] = df["home_score"].where(df["is_home"], df["away_score"])
        df["opp_score"] = df["away_score"].where(df["is_home"], df["home_score"])
        df = df.drop(columns=["home_score", "away_score"])
    else:
        df["team_score"] = pd.NA
        df["opp_score"] = pd.NA

    return df


def load_all_seasons(seasons: list = None, league: str = "nba",
                     raw_dir: str = None) -> pd.DataFrame:
    """The full training table: every collected season in the default
    2010-onward modeling window (including the current/upcoming season once
    it has games), positions joined, fantasy_points scored under the default
    weights. Works for both leagues through `league` (WNBA labels are plain
    calendar years and its raw tree is data/raw_wnba)."""
    if seasons is None:
        seasons = default_seasons(league, raw_dir)

    frames = []
    for season in seasons:
        df = load_season_games(season, league=league, raw_dir=raw_dir)
        if df.empty:
            print(f"  [{season}] no collected games yet -- skipped")
            continue
        print(f"  [{season}] {len(df):,} player-game rows "
              f"({df['game_id'].nunique():,} games)")
        frames.append(df)

    if not frames:
        raise FileNotFoundError(
            "No collected games under data/raw/*/games/ -- run "
            "`python src/collector/snapshot.py --backfill` first."
        )

    combined = pd.concat(frames, ignore_index=True)

    positions = load_positions(league, raw_dir)
    if positions.empty:
        print("  WARNING: no player_positions.json -- position column is all UNK")
        combined["position"] = "UNK"
        combined["current_team_id"] = pd.NA
    else:
        combined = combined.merge(
            positions[["player_id", "position", "team_id"]].rename(
                columns={"team_id": "current_team_id"}
            ),
            on="player_id", how="left",
        )
        combined["position"] = combined["position"].fillna("UNK")

    # Scoring target (fantasy_points) under the configured weights.
    combined = scoring.score_dataframe(combined)
    combined["played"] = (combined["min"].fillna(0) > 0).astype(int)

    print(f"Total: {len(combined):,} player-game rows across "
          f"{len(frames)} seasons, {combined['game_id'].nunique():,} games "
          f"({combined['played'].mean():.0%} played).")
    return combined


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="build the historical game table")
    parser.add_argument("--league", default="nba", choices=["nba", "wnba"])
    args = parser.parse_args()
    df = load_all_seasons(league=args.league)
    os.makedirs(PROCESSED_DIR, exist_ok=True)
    suffix = "_wnba" if args.league == "wnba" else ""
    out_path = os.path.join(PROCESSED_DIR, f"historical_games{suffix}.parquet")
    df.to_parquet(out_path, index=False)
    print(f"Saved to {out_path}")
    print(df["season"].value_counts().sort_index().to_string())
