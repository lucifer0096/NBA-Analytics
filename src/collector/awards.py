"""Award-race + stat-leader computation from this repo's own collected data.

Pure stdlib (csv + json, no pandas) so the daily collector workflow stays
light. Reads data/raw/{season}/games/*.json (one parsed box score per final
game) and data/raw/{season}/schedule.csv (final scores -> team records).

HONEST FRAMING: these are homegrown, transparently-weighted metrics (each
formula is a one-liner documented on its function and repeated verbatim in
the dashboard caption) -- NOT official NBA voting, awards, or any vendor's
proprietary rating. The point is that a reader can check the math.

Races:
    MVP      Game Score per game x team-success multiplier
    ROY      Game Score per game, rookies only (no team-record scaling)
    DPOY     stocks (STL+BLK) per game x team defensive multiplier
    6th Man  bench scoring/playmaking (players who mostly did NOT start)
    MIP      year-over-year Game Score per 36 minutes (needs the prior
             season) -- a rotation bump alone must not read as improvement

Plus per-game stat leaders (PTS/REB/AST/STL/BLK/3PM) behind a games-played
qualifier, the same way rate titles work, with shooting splits (FG/3P/FT
counts + FG%/3P%/eFG%/TS%) attached to every row.

Cross-season sections (built from ALL collected seasons at once):
    all-time  career totals over the merged pool: full-career ESPN lines for
              every history/award/window player history.py fetches (see its
              module docstring), counting-stat boards + efficiency boards
              behind attempt floors -- i.e. NBA history, not just the window;
              with no history input it degrades to window-only (legacy shape)
    GOAT      a transparent composite of career production (35%, a 50/50
              blend of career totals and per-game rates vs the best career
              among qualified players), official NBA honours (30%, ESPN's
              20 award types -- GOAT_HONOURS_WEIGHTS prints every per-win
              weight), peak season (25%) and championships (10%, official
              counts); computed from the same merged pool, with an
              unavailable component or untracked stat dropped per player
              and the remaining weights rescaled (the row says so in
              data_gaps). Homegrown, explicitly NOT an official NBA
              ranking.
    profile   build_career's `history` input also carries per-season logs and
              honours that refresh_dashboard_fallbacks.py publishes as
              data/dashboard_players.json (Player Profile page).

Season convention follows espn_api: a season label's END year is the calendar
year it finishes in (2025-26 games live under data/raw/2025-26/); the WNBA's
labels are single calendar years ('2026' under data/raw_wnba/2026/).

Leagues: every entry point takes `league` (default 'nba') for the season
math, the raw-tree default and -- for the GOAT ladder -- that league's
honours table and formula text (goat_formula(league); GOAT_FORMULA remains
the NBA string for existing callers). See leagues.py for the per-league
config.
"""

import csv
import glob
import json
import os
import re
from collections import Counter

import leagues

REPO_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
RAW_DIR = os.path.join(REPO_ROOT, "data", "raw")
SEASON_DIR_RE = re.compile(r"^\d{4}-\d{2}$")

# The legacy impact/pg reading (PTS + 0.75*REB + 1.0*AST)/gp: the GOAT
# ladder's peak term only (see _impact -- GOAT's caption describes it in
# prose). The MVP-family races (MVP/ROY/MIP/Finals) price the WHOLE box
# score through Game Score instead: GMSC_WEIGHTS below is their impact
# definition, and their captions are rendered from it.
IMPACT_RPG_WEIGHT = 0.75
IMPACT_APG_WEIGHT = 1.00

# A rotation player is a "bench" player for the 6th-Man race when he started
# at most this fraction of the games he played in.
SIXTH_MAN_MAX_START_PCT = 0.40

# Team-success / team-defense multipliers are bounded so a great player on a
# mediocre team is discounted (0.6x) but never erased, while a great player on
# the league's best team tops out at 1.0x.
MULTIPLIER_FLOOR = 0.60

# Season stat-leader boards: counting rates only. Efficiency boards live in
# ALLTIME_CATEGORIES -- a percentage crown needs an attempts floor, which only
# makes sense over a whole career, not a partial season. plus_minus is a
# counting total like the rest (per-game rate behind the same GP floor); its
# values come from this repo's collected box scores alone.
STAT_CATEGORIES = ("pts", "reb", "ast", "stl", "blk", "fg3m", "plus_minus")
EFFICIENCY_CATEGORIES = ("fgp", "fg3p", "ftp", "efg", "ts")
ALLTIME_CATEGORIES = STAT_CATEGORIES + EFFICIENCY_CATEGORIES
LEADERS_PER_CATEGORY = 25
RACE_SIZE = 10

# All-time boards: career totals over the collected window. Qualified at a
# half-season of career games; percentage boards additionally demand a per-game
# attempts floor so a 1-1 shooter can't top FG% (see ALLTIME_ATTEMPT_FLOORS).
ALLTIME_PER_CATEGORY = 25
ALLTIME_MIN_GP = 41
ALLTIME_ATTEMPT_FLOORS = {"fgp": ("fga", 5.0), "fg3p": ("fg3a", 2.0),
                          "ftp": ("fta", 1.0), "efg": ("fga", 5.0),
                          "ts": ("fga", 5.0)}

# GOAT ladder: four components, each normalized 0-100 against the best
# qualified player in the merged pool, then mixed with these weights (they
# MUST match GOAT_FORMULA's text -- test_goat_* asserts the pair stays in
# sync). Production spans careers over ALL of NBA history when history.py's
# lines are merged in; honours are the OFFICIAL NBA awards ESPN carries;
# championships come from champion-team rows plus history.OFFICIAL_
# CHAMPIONSHIPS (display data, now scored at a bounded 10%).
GOAT_SIZE = 25
GOAT_MIN_CAREER_GP = 82
GOAT_WEIGHTS = {"production": 0.35, "honours": 0.30, "peak": 0.25,
                "championships": 0.10}
# Production is a per-stat 50/50 blend of career total and per-game rate,
# so longevity (more games) and dominance (better rates) both earn credit.
GOAT_PRODUCTION_BLEND = 0.5
# +/- joins at 10%, paid for by PTS .40->.35 and 3PM .10->.05: scoring
# volume and made threes already overlap +/- signal, while the on-court
# impact split deserves its own audited share. Weights always sum to 1.0.
GOAT_PRODUCTION_WEIGHTS = {"pts": 0.35, "reb": 0.15, "ast": 0.15,
                           "stl": 0.10, "blk": 0.10, "fg3m": 0.05,
                           "plus_minus": 0.10}
GOAT_PROD_LABELS = {"pts": "PTS", "reb": "REB", "ast": "AST",
                    "stl": "STL", "blk": "BLK", "fg3m": "3PM",
                    "plus_minus": "+/-"}
# Official honours -> points per win, keyed by ESPN's EXACT award names.
# The tables live in leagues.py (per league: the NBA's 20 award types, the
# WNBA's 15) so the collector and the dashboard share one definition; these
# module aliases keep the original import paths working.
GOAT_HONOURS_WEIGHTS = leagues.GOAT_HONOURS_WEIGHTS
GOAT_HONOUR_LABELS = leagues.GOAT_HONOUR_LABELS


def honours_weights(league: str = "nba") -> dict:
    """Points per official award win for `league` (ESPN's exact names)."""
    return leagues.cfg(league)["honours_weights"]


def honour_labels(league: str = "nba") -> dict:
    """Short display names for `league`'s honours table."""
    return leagues.cfg(league)["honours_labels"]

# Display metadata shared with the dashboard (shared.py imports these so the
# formula text shown in a caption is the SAME string that defines the math --
# no drift between what's computed and what's claimed on screen).
STAT_LABELS = {"pts": "Points", "reb": "Rebounds", "ast": "Assists",
               "stl": "Steals", "blk": "Blocks", "fg3m": "Three-pointers",
               "plus_minus": "Plus/minus",
               "fgp": "Field-goal %", "fg3p": "Three-point %",
               "ftp": "Free-throw %", "efg": "Effective FG%",
               "ts": "True shooting%"}
STAT_ABBR = {"pts": "PPG", "reb": "RPG", "ast": "APG", "stl": "SPG",
             "blk": "BPG", "fg3m": "3PM", "plus_minus": "+/-", "fgp": "FG%",
             "fg3p": "3P%", "ftp": "FT%", "efg": "eFG%", "ts": "TS%"}
# The races below are the FIVE collected races (the collector writes all
# five into every payload); "finals_mvp" is display-only -- the Finals
# calculator reuses the race-row look but the collector never writes a
# "finals_mvp" race.
RACE_LABELS = {"mvp": "MVP race", "dpoy": "DPOY race",
               "sixth_man": "6th Man race", "mip": "MIP race",
               "roy": "ROY race", "finals_mvp": "Finals MVP"}
RACE_EMOJI = {"mvp": "🏆", "dpoy": "🛡️", "sixth_man": "🪑", "mip": "📈",
              "roy": "🌟", "finals_mvp": "🏆"}
# Hollinger Game Score -- the MVP-family impact term (MVP, ROY, Finals MVP;
# MIP runs the same score on a per-36-minutes basis). The published
# weights: PTS + 0.4*FGM - 0.7*FGA - 0.4*(FTM - FTA) + 0.7*OREB +
# 0.3*DREB + STL + 0.7*BLK + 0.7*AST - 0.4*PF - TOV. One dict, kept in
# display order, because the on-screen caption is RENDERED from it (the
# goat_formula rule: what's printed IS what's computed) -- so empty volume
# can't win a race without the caption saying so first.
GMSC_WEIGHTS = {"pts": 1.0, "fgm": 0.4, "fga": -0.7, "ftm": -0.4,
                "fta": 0.4, "oreb": 0.7, "dreb": 0.3, "stl": 1.0,
                "blk": 0.7, "ast": 0.7, "pf": -0.4, "to": -1.0}


def gmsc_formula_text(per_36: bool = False) -> str:
    """'Game Score per game (pts + 0.4·fgm - ...)' rendered from
    GMSC_WEIGHTS so the race captions can never drift from the math."""
    unit = "per 36 minutes" if per_36 else "per game"
    terms = []
    for stat, weight in GMSC_WEIGHTS.items():
        if weight == 1:
            terms.append(f"+ {stat}")
        elif weight == -1:
            terms.append(f"− {stat}")
        elif weight > 0:
            terms.append(f"+ {weight:g}·{stat}")
        else:
            terms.append(f"− {abs(weight):g}·{stat}")
    body = " ".join(terms).lstrip("+ ")
    return f"Game Score {unit} ({body})"


RACE_FORMULAS = {
    "mvp": (f"{gmsc_formula_text()} scaled by the team's win percentage, "
            f"{MULTIPLIER_FLOOR:.1f}× floor to 1.0× at a perfect record."),
    "dpoy": ("Stocks per game (STL + BLK) scaled by the team's rank in "
             "points allowed, 0.6× floor to 1.0× for the best defense."),
    "sixth_man": ("Bench production per game (PTS + 0.5·AST + 0.25·REB), "
                  "players who started at most 40% of their games."),
    "mip": (f"Year-over-year change in {gmsc_formula_text(per_36=True)} "
            "vs the previous season; both seasons must clear the "
            "games-played qualifier."),
    "roy": (f"{gmsc_formula_text()}, no team-record scaling -- the award "
            "goes to the best rookie, not the best team's."),
}

# The Finals MVP formula is the season MVP formula applied to a playoff
# series -- assembled from the very constants the math runs with, so the
# caption can never drift from the computation (the goat_formula rule).
FINALS_MVP_FORMULA = (
    f"The MVP race formula, on the series: {gmsc_formula_text()} scaled "
    "by the team's Finals series win percentage, "
    f"{MULTIPLIER_FLOOR:.1f}× floor to 1.0× for a sweep; qualifiers: "
    "appeared in at least half the series' games.")

# The GOAT formula is assembled from the very constants the math runs with,
# so the caption can never drift from the computation. Every one of that
# league's official-honour weights is printed verbatim (test_goat_* asserts
# each fragment), because a resume component you can't audit is marketing.
def goat_formula(league: str = "nba") -> str:
    """The on-screen GOAT formula text for `league`, built from
    GOAT_WEIGHTS, GOAT_PRODUCTION_* and that league's honours table so the
    caption and the computation cannot drift. The NBA's text is identical to
    the original GOAT_FORMULA constant (kept below as the default alias)."""
    cfg = leagues.cfg(league)
    weights = cfg["honours_weights"]
    labels = cfg["honours_labels"]
    era_drops = (
        # NBA-era facts; the GOAT code's untracked-stat rule reads the
        # same way for both leagues (impossible zero / never attempted).
        "impossible-zero totals, "
        "pre-1974 STL/BLK, pre-1980 3PM, no collected-box-score game for +/-"
        if league == "nba" else
        "impossible-zero totals, a stat the career never attempted, "
        "no collected-box-score game for +/-"
    )
    titles_source = (
        "champion-season rows plus verified official-record counts"
        if league == "nba" else
        "champion-season rows (Finals-MVP team refs cover every season "
        "since 1997)"
    )
    return (
        "GOAT score = "
        f"{GOAT_WEIGHTS['production']:.0%} career production ("
        + ", ".join(f"{GOAT_PROD_LABELS[s]} {w:.0%}"
                    for s, w in GOAT_PRODUCTION_WEIGHTS.items())
        + f" of the component; each stat is a "
        f"{GOAT_PRODUCTION_BLEND:.0%}/{1 - GOAT_PRODUCTION_BLEND:.0%} blend of "
        "career total and per-game rate vs the best career among qualified "
        "players, and a stat the career never had "
        f"({era_drops}) "
        "is dropped from his blend with the rest rescaled; +/- comes only from "
        "this repo's collected box scores because ESPN's career statistics "
        f"carry none, so it starts with the {leagues.first_season(league)} "
        "window and a negative "
        "career +/- scores zero instead of negative credit) + "
        f"{GOAT_WEIGHTS['honours']:.0%} official {cfg['display']} honours "
        "(points per win: "
        + ", ".join(f"{labels[name]} ×{weight:g}"
                    for name, weight in weights.items())
        + f") + {GOAT_WEIGHTS['peak']:.0%} peak (best season's per-game impact)"
        f" + {GOAT_WEIGHTS['championships']:.0%} championships (title count vs "
        f"the most among qualified players: {titles_source}), "
        "each component 0-100 vs the best qualified "
        "player; a component with no data for a player (impossible-zero career "
        "total, untrusted peak, unknown title count, no honours input) is "
        "dropped for him and the remaining weights "
        f"rescaled; requires ≥{GOAT_MIN_CAREER_GP} career games."
    )


GOAT_FORMULA = goat_formula("nba")


def previous_season(season: str, league: str = "nba") -> str:
    """'2025-26' -> '2024-25' (MIP needs the year before); the WNBA's
    single-year '2026' -> '2025'."""
    if league == "wnba":
        return str(int(season) - 1)
    start = int(season[:4])
    prev_start = start - 1
    return f"{prev_start}-{(prev_start + 1) % 100:02d}"


def season_start_year(season: str) -> int:
    """The year a season STARTS: '2025-26' -> 2025, '2010-11' -> 2010 (the
    NBA's split labels), '2026' -> 2026 (the WNBA's single-year labels).

    The rookie identity keys off it for BOTH labels: ESPN's debut year and
    draft class are start-year values (a debut in 2025 is the 2025-26
    season; the WNBA's 2026 draft plays the 2026 season)."""
    return int(str(season).split("-", 1)[0])


def min_games_for(max_team_games: int) -> int:
    """Rate-title qualifier: half the games any team played (so the bar grows
    naturally as the season progresses).

    While the season is still tipping off (the busiest team under 16
    games) the bar tracks its own progress at half, rounded up -- the SAME
    rule the live tracker uses (in_season_min_gp) -- because a rigid 8-game
    floor hid exactly the early-season leaders people came to see: in
    early Nov 2026 Luka Doncic (7 GP, 38.5 PPG) was absent from the tile
    while Tyrese Maxey (8 GP) topped it, and the whole tab stayed empty
    until Nov 3. From 16 team games on the formula is the original one, so
    every completed season keeps its byte-identical bar (82 -> 41,
    66 -> 33)."""
    return max(1, min(8, in_season_min_gp(max_team_games)),
               int(0.5 * max_team_games))


def in_season_min_gp(max_team_games: int) -> int:
    """Half the busiest team's games, rounded UP, floored at 1 -- opening
    night still ranks whoever played instead of printing an empty race
    (the verbatim note always states the bar, so a 1-game race never reads
    as a full one). This is the live tracker's qualifier all season, and
    min_games_for's own bar for the season's first 16 team games (its old
    rigid 8-game floor used to lock October shut)."""
    return max(1, -(-int(max_team_games) // 2))


def aggregate_players(season: str, raw_dir: str = None,
                      league: str = "nba") -> list:
    """Per-player season aggregates from every stored box score.

    Games where the player was flagged did_not_play don't count toward games
    or starts (same semantics as refresh_dashboard_fallbacks' `games`). A
    traded player's team is the one he appeared for in the most games; ties
    go to whichever comes first in sorted game-id order (deterministic).

    A corrupt/partial box-score file is SKIPPED with a warning instead of
    raising (one bad file must not kill the awards build forever):
    pending_box_scores treats unreadable files as pending, so the next
    snapshot run re-fetches and heals it.
    """
    raw = raw_dir or leagues.raw_dir(league)
    files = sorted(glob.glob(os.path.join(raw, season, "games", "*.json")))
    if not files:
        return []

    players: dict = {}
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
                entry = players.get(row["player_id"])
                if entry is None:
                    entry = players[row["player_id"]] = {
                        "player_id": row["player_id"],
                        "player_name": row.get("player_name"),
                        "team_abbrev": None,
                        "_team_counts": Counter(),
                        "gp": 0, "starts": 0, "minutes": 0,
                    }
                    for stat in RACE_SUM_STATS:
                        entry[stat] = 0
                entry["gp"] += 1
                if row.get("starter"):
                    entry["starts"] += 1
                entry["minutes"] += row.get("min") or 0
                for stat in RACE_SUM_STATS:
                    entry[stat] += row.get(stat) or 0
                if row.get("team_abbrev"):
                    entry["_team_counts"][row["team_abbrev"]] += 1
        except (OSError, ValueError, TypeError, KeyError, AttributeError,
                json.JSONDecodeError):
            skipped += 1
            continue

    if skipped:
        print(f"  WARNING [{season}]: skipped {skipped} unreadable box "
              "score file(s) -- re-fetched by the next snapshot run")

    out = []
    for entry in players.values():
        counts = entry.pop("_team_counts")
        entry["team_abbrev"] = counts.most_common(1)[0][0] if counts else None
        out.append(entry)
    return out


# Hot-form board ("who's hot"): a player's RECENT Game Score against his
# own season average. The window is deliberately small and the sample
# floor deliberately visible -- a 2-game burst must not top the board.
HOTFORM_WINDOW = 10      # most recent games in the rolling window
HOTFORM_MIN_GP = 5       # season games played to qualify at all
HOTFORM_MIN_WINDOW = 3   # games inside the window a row must carry
HOTFORM_TOP = 25         # rows published (sorted by window Game Score)


def hot_form(season: str, raw_dir: str = None, league: str = "nba") -> list:
    """Mean Hollinger Game Score over each player's last HOTFORM_WINDOW
    games vs his season mean, sorted by the rolling mean (hottest first).

    Honest by construction, and the dashboard's caption repeats each of
    these: the window is "up to the N most recent games PLAYED" (fewer
    when he has played fewer, and the row says how many), a row needs
    HOTFORM_MIN_GP season games AND at least HOTFORM_MIN_WINDOW games
    inside the window, and the baseline is the season mean over those
    same box scores -- so the delta is "hot lately vs his own norm",
    never a league-wide comparison. Did-not-play games don't count
    (aggregate_players' semantics). Game Score itself is GMSC_WEIGHTS,
    the same weights the award races price the box score with, and the
    rendered formula comes from gmsc_formula_text() so caption and math
    cannot drift. A corrupt box-score file is skipped with a warning,
    never fatal.
    """
    raw = raw_dir or leagues.raw_dir(league)
    files = sorted(glob.glob(os.path.join(raw, season, "games", "*.json")))
    if not files:
        return []

    players: dict = {}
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
                pid = row["player_id"]
                entry = players.get(pid)
                if entry is None:
                    entry = players[pid] = {
                        "player_id": pid,
                        "player_name": row.get("player_name"),
                        "_teams": Counter(),
                        "_lines": [],
                    }
                if row.get("team_abbrev"):
                    entry["_teams"][row["team_abbrev"]] += 1
                entry["_lines"].append((str(row.get("date") or ""),
                                        _gmsc_total(row)))
        except (OSError, ValueError, TypeError, KeyError, AttributeError,
                json.JSONDecodeError):
            skipped += 1
            continue

    if skipped:
        print(f"  WARNING [{season}]: skipped {skipped} unreadable box "
              "score file(s) -- re-fetched by the next snapshot run")

    out = []
    for entry in players.values():
        # Chronological order, then the newest HOTFORM_WINDOW games form
        # the window (a player who has played fewer keeps them all).
        lines = sorted(entry.pop("_lines"), key=lambda pair: pair[0])
        season_gp = len(lines)
        if season_gp < HOTFORM_MIN_GP:
            continue
        window = lines[-HOTFORM_WINDOW:]
        if len(window) < HOTFORM_MIN_WINDOW:
            continue
        season_gmsc = sum(v for _, v in lines) / season_gp
        window_gmsc = sum(v for _, v in window) / len(window)
        counts = entry.pop("_teams")
        out.append({
            "player_id": entry["player_id"],
            "player_name": entry["player_name"],
            "team_abbrev": counts.most_common(1)[0][0] if counts else None,
            "gp": season_gp,
            "window": len(window),
            "window_gmsc": round(window_gmsc, 2),
            "season_gmsc": round(season_gmsc, 2),
            "delta": round(window_gmsc - season_gmsc, 2),
        })

    out.sort(key=lambda r: (-r["window_gmsc"], -r["delta"],
                            r["player_name"] or ""))
    return out[:HOTFORM_TOP]


def team_records(season: str, raw_dir: str = None,
                 league: str = "nba") -> dict:
    """Team W-L and points allowed per game from the season's final games.

    Returns {abbrev: {"wins", "losses", "win_pct", "opp_pg", "games"}} and
    also lets callers derive max_team_games for the qualifier. Non-final or
    scoreless schedule rows (the normal pre-tip-off state) are skipped.
    """
    raw = raw_dir or leagues.raw_dir(league)
    path = os.path.join(raw, season, "schedule.csv")
    stats: dict = {}
    if not os.path.exists(path):
        return stats

    def side(abbrev):
        return stats.setdefault(abbrev, {
            "wins": 0, "losses": 0, "points_for": 0, "points_allowed": 0,
            "games": 0,
        })

    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("status") != "STATUS_FINAL":
                continue
            try:
                # schedule.csv scores can arrive as '125' or '125.0'
                # (column dtype rounding when the file was written).
                home_score = int(float(row["home_score"]))
                away_score = int(float(row["away_score"]))
            except (KeyError, TypeError, ValueError):
                continue
            home, away = side(row["home_abbrev"]), side(row["away_abbrev"])
            for team, scored, allowed in ((home, home_score, away_score),
                                           (away, away_score, home_score)):
                team["games"] += 1
                team["points_for"] += scored
                team["points_allowed"] += allowed
            if home_score > away_score:
                home["wins"] += 1
                away["losses"] += 1
            else:
                away["wins"] += 1
                home["losses"] += 1

    return {
        abbrev: {
            "wins": t["wins"],
            "losses": t["losses"],
            "win_pct": round(t["wins"] / t["games"], 3) if t["games"] else 0.0,
            "opp_pg": round(t["points_allowed"] / t["games"], 1) if t["games"] else None,
            "games": t["games"],
        }
        for abbrev, t in stats.items()
    }


def max_games_played(records: dict) -> int:
    return max((r["games"] for r in records.values()), default=0)


CAREER_SUM_STATS = ("pts", "reb", "oreb", "dreb", "ast", "stl", "blk", "to",
                    "fgm", "fga", "fg3m", "fg3a", "ftm", "fta",
                    # Window-only: summed from this repo's collected box
                    # scores, because ESPN's career statistics carry no +/-
                    # at all (verified Sep 2026). history.py's career-line
                    # keys therefore EXCLUDE it (see _LINE_KEYS), and a
                    # career with no collected game keeps None, not 0.
                    "plus_minus")

# Race aggregates also sum personal fouls: Game Score carries a -0.4*fouls
# term, but fouls are not a display board -- and history's career lines
# are derived from CAREER_SUM_STATS, so they must not gain a key nothing
# shows. Season and Finals-series race aggregates sum this list instead.
RACE_SUM_STATS = CAREER_SUM_STATS + ("pf",)


def _per_game(entry: dict, stat: str) -> float:
    return round((entry.get(stat) or 0) / entry["gp"], 1) if entry["gp"] else 0.0


def _pct(made, attempts):
    """Shooting percentage on a 0-100 scale, 1dp; None when there was no
    attempt at all (never an invented 0.0% or 100.0%)."""
    if not attempts:
        return None
    return round(100.0 * (made or 0) / attempts, 1)


def efficiency(entry: dict) -> dict:
    """FG% / 3P% / FT% / eFG% / TS% from season- or career-total box-score
    counts: eFG% = (FGM + 0.5·3PM) / FGA, TS% = PTS / (2·(FGA + 0.44·FTA))."""
    fga = entry.get("fga") or 0
    return {
        "fgp": _pct(entry.get("fgm"), fga),
        "fg3p": _pct(entry.get("fg3m"), entry.get("fg3a")),
        "ftp": _pct(entry.get("ftm"), entry.get("fta")),
        "efg": _pct((entry.get("fgm") or 0)
                    + 0.5 * (entry.get("fg3m") or 0), fga),
        "ts": _pct(entry.get("pts"), 2 * (fga + 0.44 * (entry.get("fta") or 0))),
    }


def _impact(entry: dict) -> float:
    """(PTS + IMPACT_RPG_WEIGHT*REB + IMPACT_APG_WEIGHT*AST)/gp -- the GOAT
    ladder's peak term only (GOAT's caption describes it in prose). The
    MVP-family races price the whole box score through _gmsc instead."""
    return (entry["pts"]
            + IMPACT_RPG_WEIGHT * entry["reb"]
            + IMPACT_APG_WEIGHT * entry["ast"]) / entry["gp"] if entry["gp"] else 0.0


def _gmsc_total(entry: dict) -> float:
    """Hollinger Game Score summed over the entry's games: every term of
    GMSC_WEIGHTS, so shooting efficiency, the rebound split, stocks,
    turnovers and fouls all move the number."""
    return sum(weight * (entry.get(stat) or 0)
               for stat, weight in GMSC_WEIGHTS.items())


def _gmsc(entry: dict) -> float:
    """Game Score per game -- the MVP/ROY/Finals impact term."""
    return _gmsc_total(entry) / entry["gp"] if entry.get("gp") else 0.0


def _gmsc_per36(entry: dict) -> float:
    """Game Score per 36 minutes -- MIP's term, so a rotation bump alone
    can't read as improvement. 0 when minutes were never recorded (the
    MIP loop skips those rather than comparing at an invented rate)."""
    minutes = entry.get("minutes") or 0
    return _gmsc_total(entry) * 36.0 / minutes if minutes else 0.0


def mvp_rows(players: list, records: dict, min_gp: int) -> list:
    """MVP ladder: Game Score per game x (0.6 + 0.4 * team win%).

    Game Score (Hollinger, GMSC_WEIGHTS -- its caption is rendered from
    those weights) prices the WHOLE box score: shooting efficiency, the
    rebound split, stocks, turnovers and fouls, so empty volume can't win
    it. A player's team win percentage scales his production between 0.6x
    (winless) and 1.0x (.500+ teams; the multiplier tops out at 1.0 for a
    perfect team). Neutral 0.5 win% is used when the player's team can't
    be matched to a record (traded to a team with no final games yet,
    abbreviation quirks)."""
    rows = []
    for p in players:
        if p["gp"] < min_gp:
            continue
        record = records.get(p["team_abbrev"] or "")
        win_pct = record["win_pct"] if record else 0.5
        score = _gmsc(p) * (MULTIPLIER_FLOOR + (1 - MULTIPLIER_FLOOR) * win_pct)
        rows.append({
            "player_id": p["player_id"],
            "player_name": p["player_name"],
            "team_abbrev": p["team_abbrev"],
            "gp": p["gp"],
            "ppg": _per_game(p, "pts"),
            "rpg": _per_game(p, "reb"),
            "apg": _per_game(p, "ast"),
            "wins": record["wins"] if record else None,
            "losses": record["losses"] if record else None,
            "win_pct": round(win_pct, 3),
            "fgp": _pct(p.get("fgm"), p.get("fga")),
            "score": round(score, 2),
        })
    rows.sort(key=lambda r: (-r["score"], -r["ppg"], r["player_name"] or ""))
    return _ranked(rows)


def roy_rows(players: list, rookies: set, min_gp: int) -> list:
    """ROY ladder: Game Score per game -- NO team-record scaling.

    The award goes to the best rookie, not the best team's, so unlike the
    MVP formula there is no win-percentage multiplier here. `rookies` is
    the set of player ids whose first season in the league IS this season
    (the committed race takes ESPN debut records off the all-history
    index; the live tracker substitutes ESPN's draft class) -- anyone
    outside it never ranks, and an empty/None set honestly yields an empty
    race rather than ranking veterans."""
    rows = []
    if not rookies:
        return rows
    for p in players:
        if p["player_id"] not in rookies or p["gp"] < min_gp:
            continue
        rows.append({
            "player_id": p["player_id"],
            "player_name": p["player_name"],
            "team_abbrev": p["team_abbrev"],
            "gp": p["gp"],
            "ppg": _per_game(p, "pts"),
            "rpg": _per_game(p, "reb"),
            "apg": _per_game(p, "ast"),
            "fgp": _pct(p.get("fgm"), p.get("fga")),
            "score": round(_gmsc(p), 2),
        })
    rows.sort(key=lambda r: (-r["score"], -r["ppg"], r["player_name"] or ""))
    return _ranked(rows)


# ---------------------------------------------------------------------------
# Finals MVP: the season formula, applied to a playoff series
# ---------------------------------------------------------------------------

def finals_min_gp(series_games: int) -> int:
    """Finals qualifier: appeared in at least half the series' games (ceil).
    The season rule's half-the-season gate on a <=7-game series, floored at
    1 so even a curtailed series ranks its players."""
    return max(1, -(-int(series_games) // 2))


def series_results(game_metas: list) -> dict:
    """{team_abbrev: {wins, losses, win_pct, games}} -- a playoff series'
    standings from its played games' metas (parse_summary's home/away
    abbrevs + final scores). A game missing a side's abbrev or a score is
    skipped: never a fabricated result, and unplayed games in the series
    list count for nothing."""
    out: dict = {}
    for meta in game_metas or []:
        home = meta.get("home_abbrev")
        away = meta.get("away_abbrev")
        home_score = meta.get("home_score")
        away_score = meta.get("away_score")
        if not home or not away or not home_score or not away_score:
            continue
        for team, won in ((home, int(home_score) > int(away_score)),
                          (away, int(away_score) > int(home_score))):
            rec = out.setdefault(team, {"wins": 0, "losses": 0})
            if won:
                rec["wins"] += 1
            else:
                rec["losses"] += 1
    for rec in out.values():
        rec["games"] = rec["wins"] + rec["losses"]
        rec["win_pct"] = (round(rec["wins"] / rec["games"], 3)
                          if rec["games"] else 0.0)
    return out


def aggregate_series_games(rows: list) -> list:
    """Season-race-shaped per-player series aggregates from already-parsed
    player-game rows (parse_summary output across the series' games): the
    aggregate_players output shape -- RACE_SUM_STATS totals + gp/starts/
    minutes + the identity fields mvp_rows reads -- so the series formula
    IS the season formula, run on a different game list. Did-not-play rows
    don't count (the season rule); a player's team is the one he appeared
    for in the series (no traded ambiguity inside a playoff series)."""
    agg: dict = {}
    for row in rows or []:
        if row.get("did_not_play"):
            continue
        pid = row.get("player_id")
        if pid is None:
            continue
        entry = agg.get(pid)
        if entry is None:
            entry = agg[pid] = {
                "player_id": pid,
                "player_name": row.get("player_name"),
                "team_abbrev": row.get("team_abbrev"),
                "team_id": row.get("team_id"),
                "gp": 0,
                "starts": 0,
                "minutes": 0,
            }
            for stat in RACE_SUM_STATS:
                entry[stat] = 0
        entry["gp"] += 1
        entry["starts"] += 1 if row.get("starter") else 0
        entry["minutes"] += int(row.get("min") or 0)
        for stat in RACE_SUM_STATS:
            entry[stat] += int(row.get(stat) or 0)
    return list(agg.values())


def finals_mvp_rows(rows: list, game_metas: list) -> tuple:
    """((ranked rows, min_gp)) -- mvp_rows over series aggregates and the
    series' own standings (win percentage over the series, not the
    season), with the qualifier scaled to a <=7-game series. Row shape is
    mvp_rows' (rank, player, score, ppg/rpg/apg, wins/losses/win_pct,
    fgp)."""
    played = [m for m in (game_metas or [])
              if m.get("home_score") and m.get("away_score")]
    min_gp = finals_min_gp(len(played))
    return (mvp_rows(aggregate_series_games(rows), series_results(played),
                     min_gp), min_gp)


def dpoy_rows(players: list, records: dict, min_gp: int) -> list:
    """DPOY ladder: (stl + blk)/gp x (0.6 + 0.4 * team defense percentile).

    The team factor is each team's rank in points allowed per game mapped to
    (n - rank0) / n: best defense -> 1.0, worst -> ~0.03. Unknown teams get
    the neutral 0.5. Stock totals are the per-game headline; the team factor
    prevents a shot-happy roamer on a sieve defense from leading outright."""
    ranked_teams = sorted(
        (a for a, r in records.items() if r["opp_pg"] is not None),
        key=lambda a: records[a]["opp_pg"],
    )
    n_teams = len(ranked_teams)
    defense_pct = {
        a: (n_teams - i) / n_teams for i, a in enumerate(ranked_teams)
    }

    rows = []
    for p in players:
        if p["gp"] < min_gp:
            continue
        stocks = (p["stl"] + p["blk"]) / p["gp"] if p["gp"] else 0.0
        team_pct = defense_pct.get(p["team_abbrev"] or "", 0.5)
        score = stocks * (MULTIPLIER_FLOOR + (1 - MULTIPLIER_FLOOR) * team_pct)
        rows.append({
            "player_id": p["player_id"],
            "player_name": p["player_name"],
            "team_abbrev": p["team_abbrev"],
            "gp": p["gp"],
            "spg": round(p["stl"] / p["gp"], 1) if p["gp"] else 0.0,
            "bpg": round(p["blk"] / p["gp"], 1) if p["gp"] else 0.0,
            "stocks_pg": round(stocks, 1),
            "opp_pg": (records.get(p["team_abbrev"] or "") or {}).get("opp_pg"),
            "score": round(score, 2),
        })
    rows.sort(key=lambda r: (-r["score"], -r["stocks_pg"], r["player_name"] or ""))
    return _ranked(rows)


def sixth_man_rows(players: list, records: dict, min_gp: int) -> list:
    """6th-Man ladder: ppg + 0.5*apg + 0.25*rpg, bench players only.

    Eligible when the player started at most 40% of the games he played in --
    the classic "comes off the bench but carries the second unit" profile.
    Pure production, no team multiplier: bench minutes don't inherit a
    starter's team context, and the roster's bench quality IS the point."""
    rows = []
    for p in players:
        if p["gp"] < min_gp:
            continue
        start_pct = p["starts"] / p["gp"] if p["gp"] else 1.0
        if start_pct > SIXTH_MAN_MAX_START_PCT:
            continue
        score = (p["pts"]
                 + 0.5 * p["ast"]
                 + 0.25 * p["reb"]) / p["gp"] if p["gp"] else 0.0
        rows.append({
            "player_id": p["player_id"],
            "player_name": p["player_name"],
            "team_abbrev": p["team_abbrev"],
            "gp": p["gp"],
            "starts": p["starts"],
            "start_pct": round(start_pct, 3),
            "ppg": _per_game(p, "pts"),
            "rpg": _per_game(p, "reb"),
            "apg": _per_game(p, "ast"),
            "score": round(score, 2),
        })
    rows.sort(key=lambda r: (-r["score"], -r["ppg"], r["player_name"] or ""))
    return _ranked(rows)


def mip_rows(players: list, prev_players: list, min_gp: int,
             min_gp_prev: int) -> list:
    """MIP ladder: this season's Game Score per 36 MINUTES minus last
    season's.

    Per-36 rather than per-game: a rotation bump alone must not read as
    improvement -- only better per-minute production does (the row still
    shows the per-game before/after for context). Both seasons must clear
    their own games-played qualifier (a 12-game flash in either year is
    noise), and a season with no recorded minutes is skipped rather than
    compared at an invented rate. Empty list when the prior season has no
    collected games -- a normal state, the dashboard says so instead of
    inventing a winner."""
    if not prev_players:
        return []
    prev_by_id = {p["player_id"]: p for p in prev_players if p["gp"] >= min_gp_prev}
    rows = []
    for p in players:
        if p["gp"] < min_gp or not p.get("minutes"):
            continue
        prev = prev_by_id.get(p["player_id"])
        if prev is None or not prev.get("minutes"):
            continue
        delta = _gmsc_per36(p) - _gmsc_per36(prev)
        rows.append({
            "player_id": p["player_id"],
            "player_name": p["player_name"],
            "team_abbrev": p["team_abbrev"],
            "gp": p["gp"],
            "gp_prev": prev["gp"],
            "ppg": _per_game(p, "pts"),
            "rpg": _per_game(p, "reb"),
            "apg": _per_game(p, "ast"),
            "ppg_prev": _per_game(prev, "pts"),
            "rpg_prev": _per_game(prev, "reb"),
            "apg_prev": _per_game(prev, "ast"),
            "delta_ppg": round(_per_game(p, "pts") - _per_game(prev, "pts"), 1),
            "score": round(delta, 2),
        })
    rows.sort(key=lambda r: (-r["score"], -r["delta_ppg"], r["player_name"] or ""))
    return _ranked(rows)


def leader_rows(players: list, min_gp: int) -> dict:
    """Per-game stat leaders behind the same games-played qualifier.

    Returns {category: [top-N rows]} -- per-game rate (the fair cross-team,
    cross-pace comparison) with the season total alongside for context, plus
    the shooting splits and efficiencies behind FG%/3P%/eFG%/TS% so the
    dashboard can show 3PM/3PA/FGM/FGA without a second data source."""
    out = {}
    for stat in STAT_CATEGORIES:
        rows = []
        for p in players:
            if p["gp"] < min_gp:
                continue
            row = {
                "player_id": p["player_id"],
                "player_name": p["player_name"],
                "team_abbrev": p["team_abbrev"],
                "gp": p["gp"],
                "total": p.get(stat) or 0,
                "per_game": _per_game(p, stat),
                # Full per-game line so the dashboard's hover tooltip can show a
                # player's whole stat line, not just this category.
                "mpg": _per_game(p, "minutes"),
                "ppg": _per_game(p, "pts"),
                "rpg": _per_game(p, "reb"),
                "apg": _per_game(p, "ast"),
                "spg": _per_game(p, "stl"),
                "bpg": _per_game(p, "blk"),
                # Shooting splits (counts + rates) for the tooltip/meta lines.
                "fgm": p.get("fgm") or 0,
                "fga": p.get("fga") or 0,
                "fg3m": p.get("fg3m") or 0,
                "fg3a": p.get("fg3a") or 0,
            }
            row.update(efficiency(p))
            rows.append(row)
        rows.sort(key=lambda r: (-r["per_game"], -r["total"], r["player_name"] or ""))
        out[stat] = _ranked(rows[:LEADERS_PER_CATEGORY])
    return out


def _ranked(rows: list, size: int = RACE_SIZE) -> list:
    for i, row in enumerate(rows[:size], start=1):
        row["rank"] = i
    return rows[:size]


def build_payload(season: str, raw_dir: str = None,
                  league: str = "nba", rookies: set = None,
                  season_aggregates: dict = None) -> dict:
    """Everything data/dashboard_awards.json carries, or {} when the season
    has no collected games (caller keeps the previous file untouched).

    `rookies` -- player ids whose first season in the league IS this one
    (the refresh passes ESPN debut years off the all-history build) --
    adds the ROY race to the payload. Without it (None) the payload keeps
    its four races: box scores alone can't tell a rookie from a ten-year
    vet, and guessing from first appearance in the collected window would
    crown 2010 call-ups as rookies. An empty set is a real answer too --
    the race lands, empty, and the dashboard says so.

    `season_aggregates` -- {season_label: {"min_games", "players"}} of
    seasons already summed from collected box scores, read AND written
    in place. Read: the daily CI checkout collects the CURRENT season
    only, so the prior season's box scores are unreadable there -- the
    committed snapshot of that (completed) season feeds MIP instead of
    leaving the race empty all year. A finished season's aggregates are
    frozen facts, so the baseline never goes stale. Written: this
    season's own aggregates, so the next season's flip finds a prior
    baseline even in a checkout that can't read box scores back."""
    raw = raw_dir or leagues.raw_dir(league)
    players = aggregate_players(season, raw_dir=raw, league=league)
    if not players:
        return {}

    records = team_records(season, raw_dir=raw, league=league)
    min_gp = min_games_for(max_games_played(records))

    prev_label = previous_season(season, league)
    season_re = leagues.season_dir_re(league)
    prev_ok = bool(season_re.fullmatch(prev_label))
    prev_players = (aggregate_players(prev_label, raw_dir=raw, league=league)
                    if prev_ok else [])
    prev_from_raw = bool(prev_players)
    if prev_from_raw:
        prev_records = team_records(prev_label, raw_dir=raw, league=league)
        min_gp_prev = min_games_for(max_games_played(prev_records))
    else:
        # Prior season's box scores unreadable in this checkout (the daily
        # CI run collects the current season only): the committed
        # aggregates of that completed season are the same sums over the
        # same box scores, so MIP still computes instead of sitting empty
        # all year. No matching snapshot -> the honest empty state below.
        snapshot = (season_aggregates or {}).get(prev_label) \
            if prev_ok else None
        prev_players = (snapshot or {}).get("players") or []
        min_gp_prev = int((snapshot or {}).get("min_games") or 0)

    races = {
        "mvp": mvp_rows(players, records, min_gp),
        "dpoy": dpoy_rows(players, records, min_gp),
        "sixth_man": sixth_man_rows(players, records, min_gp),
        "mip": mip_rows(players, prev_players, min_gp, min_gp_prev),
    }
    if rookies is not None:
        races["roy"] = roy_rows(players, rookies, min_gp)
    if season_aggregates is not None:
        # Publish this season's own sums (and a freshly summed prior
        # season) for the runs that can't read those box scores back --
        # the refresh prunes the map to the two seasons MIP needs.
        if prev_from_raw:
            season_aggregates[prev_label] = {"min_games": min_gp_prev,
                                             "players": prev_players}
        season_aggregates[season] = {"min_games": min_gp,
                                     "players": players}
    return {
        "season": season,
        "prev_season": prev_label if prev_players else None,
        "min_games": min_gp,
        "races": races,
        "leaders": leader_rows(players, min_gp),
    }


def collected_seasons(raw_dir: str = None, league: str = "nba") -> list:
    """Season labels with at least one collected box score, oldest first
    (career boards iterate ascending so a player's latest team wins)."""
    raw = raw_dir or leagues.raw_dir(league)
    if not os.path.isdir(raw):
        return []
    season_re = leagues.season_dir_re(league)
    return sorted(
        name for name in os.listdir(raw)
        if season_re.fullmatch(name)
        and glob.glob(os.path.join(raw, name, "games", "*.json"))
    )


def alltime_players(raw_dir: str = None, league: str = "nba") -> list:
    """Career aggregates merged across every collected season.

    Same row semantics as aggregate_players (DNP rows skipped), plus `seasons`
    (how many collected seasons he appeared in) and `peak_impact` (his best
    single-season per-game impact, feeding the GOAT ladder's peak component).
    Seasons are merged oldest-first, so team_abbrev is the most recent team."""
    merged: dict = {}
    for season in collected_seasons(raw_dir, league=league):
        for p in aggregate_players(season, raw_dir=raw_dir, league=league):
            entry = merged.get(p["player_id"])
            if entry is None:
                entry = merged[p["player_id"]] = {
                    "player_id": p["player_id"],
                    "player_name": p["player_name"],
                    "team_abbrev": None,
                    "seasons": 0, "gp": 0, "starts": 0, "minutes": 0,
                }
                for stat in CAREER_SUM_STATS:
                    entry[stat] = 0
            entry["seasons"] += 1
            entry["gp"] += p["gp"]
            entry["starts"] += p.get("starts") or 0
            entry["minutes"] += p.get("minutes") or 0
            for stat in CAREER_SUM_STATS:
                entry[stat] += p.get(stat) or 0
            entry["team_abbrev"] = p["team_abbrev"] or entry["team_abbrev"]
            entry["peak_impact"] = max(entry.get("peak_impact") or 0.0,
                                       _impact(p))
    return list(merged.values())


def _career_row(p: dict) -> dict:
    """One all-time board row: every counting total, every shooting split,
    every efficiency, with per-game context for the dashboard."""
    row = {
        "player_id": p["player_id"],
        "player_name": p["player_name"],
        "team_abbrev": p["team_abbrev"],
        "seasons": p.get("seasons", 0),
        "gp": p["gp"],
        "minutes": p.get("minutes") or 0,
        "ppg": _per_game(p, "pts"),
        "rpg": _per_game(p, "reb"),
        "apg": _per_game(p, "ast"),
        # Where the career line came from: ESPN's full-career statistics, or
        # (fetch failed / no history input) the collected window only.
        "line_source": p.get("line_source") or "window",
    }
    for stat in CAREER_SUM_STATS:
        # +/- exists only where collected box scores do: None (never a
        # fabricated 0) when the career never played in one, so boards can
        # tell "no data" apart from a real even-zero career total.
        row[stat] = (p.get(stat) if stat == "plus_minus"
                     else p.get(stat) or 0)
    row.update(efficiency(p))
    return row


def _meets_attempt_floor(p: dict, stat: str) -> bool:
    """Efficiency-board qualifier: enough attempts per game that the
    percentage means something (e.g. ≥5 FGA/g for FG%)."""
    field, floor = ALLTIME_ATTEMPT_FLOORS[stat]
    if not p["gp"]:
        return False
    return (p.get(field) or 0) / p["gp"] >= floor


def alltime_rows(players: list) -> dict:
    """{category: [top-N career rows]} over the collected window.

    Counting boards rank by career TOTAL (the classic all-time view) with the
    per-game rate as tie-breaker; efficiency boards rank by percentage behind
    ALLTIME_MIN_GP + the per-game attempts floors. Every row carries the full
    stat line, so the dashboard's table columns don't depend on which board
    is selected. The +/- board ranks only careers the collected box scores
    cover (ESPN's career lines carry no +/-), so an uncovered career is
    absent from that board instead of listed with a fake zero."""
    qualified = [p for p in players if p["gp"] >= ALLTIME_MIN_GP]
    out = {}
    for stat in STAT_CATEGORIES:
        rows = []
        for p in qualified:
            row = _career_row(p)
            if row.get(stat) is None:
                continue  # window-only stat, no collected game: not ranked
            rows.append(row)
        rows.sort(key=lambda r: (-r[stat], -r["ppg"], r["player_name"] or ""))
        out[stat] = _ranked(rows[:ALLTIME_PER_CATEGORY], ALLTIME_PER_CATEGORY)
    for stat in EFFICIENCY_CATEGORIES:
        # The raw player dict has no derived pct keys -- they only exist on
        # the built career row, so attempt-floor first, then drop None pcts
        # (no attempts left after qualification is still possible in theory).
        rows = []
        for p in qualified:
            if not _meets_attempt_floor(p, stat):
                continue
            row = _career_row(p)
            if row.get(stat) is not None:
                rows.append(row)
        rows.sort(key=lambda r: (-r[stat], -(r.get(
            ALLTIME_ATTEMPT_FLOORS[stat][0]) or 0), r["player_name"] or ""))
        out[stat] = _ranked(rows[:ALLTIME_PER_CATEGORY], ALLTIME_PER_CATEGORY)
    return out


def goat_rows(players: list, honours: dict = None,
              league: str = "nba") -> list:
    """The GOAT ladder across league history: production + honours + peak +
    championships.

    Production mixes, per stat, a GOAT_PRODUCTION_BLEND blend of the
    career total and the per-game rate against the best career/rate in the
    pool (weights in GOAT_PRODUCTION_WEIGHTS; +/- comes only from this
    repo's collected box scores and floors at zero for negative careers);
    honours scores the league's
    official ESPN awards -- each win of each award type worth
    honours_weights(league)[name] points, normalised to 0-100 against the
    richest resume; peak is the best season's per-game impact;
    championships normalise the title count against the most among
    qualified players (history.OFFICIAL_CHAMPIONSHIPS covers careers
    ESPN's index can't verify). The four are mixed with GOAT_WEIGHTS --
    the exact on-screen text is GOAT_FORMULA.

    Honest gaps, per player and listed in the row's `data_gaps`:
    - an impossible zero in a counted career total (PTS/REB/AST == 0 with
      a full season of games, e.g. a broken ESPN line);
    - a stat the career never had (pre-1974 STL/BLK, pre-1980 3PM never
      attempted): dropped from his blend instead of scoring a zero he
      could never earn -- tracked zeros (fg3a > 0) stay real zeros;
    - no collected-box-score game in the career (+/-'s only data source):
      dropped, not scored as a 0 he never earned;
    - no trusted peak (untrusted ESPN season rows and no collected
      season);
    - unknown championship count (career neither the champion index nor
      the official record covers);
    - `honours` input absent entirely (legacy window-only builds).
    Each drop renormalises over the remaining weights, so no one is
    punished for data we failed to collect -- the component simply isn't
    claimed.

    `honours` maps player_id -> {official award name: wins} (history.py).
    Qualified at >=GOAT_MIN_CAREER_GP career games so a ten-game hot
    streak can't be crowned the greatest ever."""
    honours = honours or {}
    qualified = [p for p in players if p["gp"] >= GOAT_MIN_CAREER_GP]
    if not qualified:
        return []
    max_totals = {
        # Ceilings floor at zero: only +/- can be negative, and a negative
        # pool best would put a negative denominator under zeroed numerators.
        stat: max((max(0.0, p.get(stat) or 0) for p in qualified),
                  default=0)
        for stat in GOAT_PRODUCTION_WEIGHTS
    }
    max_rates = {  # per-game ceilings for the production blend (gp >= 82)
        stat: max((max(0.0, p.get(stat) or 0) / p["gp"]
                   for p in qualified),
                  default=0)
        for stat in GOAT_PRODUCTION_WEIGHTS
    }
    honour_table = honours_weights(league)
    honour_points = {
        p["player_id"]: sum(honour_table.get(name, 0.0) * count
                            for name, count in
                            (honours.get(p["player_id"]) or {}).items())
        for p in qualified
    }
    max_honours = max(honour_points.values(), default=0)
    honours_tracked = bool(honours) and bool(max_honours)
    max_peak = max((p.get("peak_impact") or 0 for p in qualified), default=0)
    max_titles = max((p.get("championships") for p in qualified
                      if p.get("championships") is not None), default=0)
    titles_tracked = bool(max_titles)

    rows = []
    for p in qualified:
        gaps = []
        kept = {}
        scored = {}  # floored value per kept stat (only +/- can go negative)
        for stat, weight in GOAT_PRODUCTION_WEIGHTS.items():
            raw = p.get(stat)
            if stat == "plus_minus" and raw is None:
                # Window-only stat: no collected box-score game in this
                # career, so it drops from his blend -- never a 0 he never
                # earned (the row discloses it under data_gaps).
                gaps.append(stat)
                continue
            # A negative career +/- scores zero for the stat instead of
            # negative credit; every other career total is >= 0 already.
            value = max(0.0, raw or 0)
            impossible = (stat in ("pts", "reb", "ast") and not value
                          and p["gp"] >= ALLTIME_MIN_GP)
            # A stat the career never had is dropped, not scored as a zero
            # he could never earn: untracked era (STL/BLK before 1974,
            # 3PM before 1980 = never attempted). A tracked zero with
            # attempts (fg3a > 0, e.g. a career 0-for-N shooter) stays.
            untracked = (stat in ("stl", "blk", "fg3m") and not value
                         and p["gp"] >= ALLTIME_MIN_GP
                         and not (p.get("fg3a") or 0))
            if impossible or untracked:
                gaps.append(stat)
            elif max_totals[stat] and max_rates[stat]:
                kept[stat] = weight
                scored[stat] = value
        if kept:
            production = 100.0 * sum(
                weight * (
                    GOAT_PRODUCTION_BLEND
                    * scored[stat] / max_totals[stat]
                    + (1 - GOAT_PRODUCTION_BLEND)
                    * (scored[stat] / p["gp"]) / max_rates[stat])
                for stat, weight in kept.items()
            ) / sum(kept.values())
        else:
            production = 0.0

        player_honours = honours.get(p["player_id"]) or {}
        if honours_tracked:
            honours_score = (100.0 * honour_points[p["player_id"]]
                             / max_honours)
        else:
            honours_score = None
            gaps.append("honours")
        if p.get("peak_impact"):
            peak_score = 100.0 * p["peak_impact"] / max_peak
        else:
            peak_score = None
            gaps.append("peak")

        titles = p.get("championships")
        if titles_tracked and titles is not None:
            championships_score = 100.0 * titles / max_titles
        else:
            championships_score = None
            gaps.append("championships")

        available = {"production": production}
        if honours_score is not None:
            available["honours"] = honours_score
        if peak_score is not None:
            available["peak"] = peak_score
        if championships_score is not None:
            available["championships"] = championships_score
        total_weight = sum(GOAT_WEIGHTS[c] for c in available)
        score = (sum(GOAT_WEIGHTS[c] * value
                     for c, value in available.items()) / total_weight
                 if total_weight else 0.0)

        rows.append({
            "player_id": p["player_id"],
            "player_name": p["player_name"],
            "team_abbrev": p["team_abbrev"],
            "seasons": p.get("seasons", 0),
            "gp": p["gp"],
            "pts": p.get("pts") or 0,
            "reb": p.get("reb") or 0,
            "ast": p.get("ast") or 0,
            # None: no collected box-score game (see data_gaps); the row
            # display omits the field instead of inventing a zero.
            "plus_minus": p.get("plus_minus"),
            "ppg": _per_game(p, "pts"),
            "line_source": p.get("line_source") or "window",
            "honours": dict(player_honours),
            "honour_points": round(honour_points[p["player_id"]], 1),
            "honours_score": (round(honours_score, 1)
                              if honours_score is not None else None),
            "championships": p.get("championships"),  # None: component dropped
            "championships_score": (round(championships_score, 1)
                                    if championships_score is not None
                                    else None),
            "production": round(production, 1),
            "honours_total": int(sum(player_honours.values())),
            "peak_score": round(peak_score, 1) if peak_score is not None else None,
            "peak_impact": round(p.get("peak_impact") or 0.0, 1),
            "data_gaps": gaps,
            "score": round(score, 1),
        })
    rows.sort(key=lambda r: (-r["score"], -r["production"],
                             r["player_name"] or ""))
    return _ranked(rows, GOAT_SIZE)


def build_career(season_payloads: list, raw_dir: str = None,
                 history: dict = None, players: list = None,
                 league: str = "nba") -> dict:
    """The cross-season half of the dashboard_awards file: window metadata,
    the all-time boards, and the GOAT ladder.

    `history` is history.py's build() output (full-career ESPN lines for the
    leaders/award-winners/window pool, official honours, champion index,
    meta): with it the boards and the ladder span league history instead
    of just the collected window; without it this degrades to the legacy
    window-only shape (tests and offline builds). History lines supersede
    window lines per player -- the window entry still supplies the name/team/
    local peak fallback for fetch failures.

    `players` may pass a precomputed alltime_players() list (the refresh
    script reuses its box-score scan). `season_payloads` provide window
    metadata; their race finishes no longer feed the GOAT resume -- official
    honours do (the homegrown races stay on the Awards Ladder tab).

    Empty dict when no season has collected games."""
    if players is None:
        players = alltime_players(raw_dir=raw_dir, league=league)
    display = leagues.display(league)
    labels = sorted(p["season"] for p in season_payloads if p.get("season"))
    if not labels or not players:
        return {}
    window_player_count = len(players)
    if history and history.get("players"):
        index = {int(p["player_id"]): p for p in players}
        for entry in history["players"]:
            merged = dict(index.get(int(entry["player_id"])) or {})
            merged.update(entry)
            index[int(entry["player_id"])] = merged
        players = list(index.values())
    honours_map = (history or {}).get("honours") or {}
    meta = (history or {}).get("meta") or {}
    out = {
        "window": {"first": labels[0], "last": labels[-1],
                   "seasons": len(labels), "players": window_player_count},
        "alltime": {"leaders": alltime_rows(players)},
        "goat": {"rows": goat_rows(players, honours_map, league=league),
                 "min_career_gp": GOAT_MIN_CAREER_GP,
                 "formula": goat_formula(league)},
    }
    if meta:
        out["alltime"]["source"] = (
            f"Career lines for {meta.get('pool', 0)} players from ESPN "
            f"career statistics (full {display} history: "
            f"{meta.get('espn_lines', 0)} "
            f"career lines, {meta.get('window_fallback', 0)} collected-window "
            f"fallbacks), not just the {labels[0]}→{labels[-1]} box scores"
        )
        out["goat"]["source"] = (
            f"Production: career totals vs the best career among "
            f"qualified players (+/- summed from collected box scores "
            f"only, {labels[0]} onward); honours: {meta.get('honour_wins', 0)} "
            f"official {display} award wins across {meta.get('award_types', 0)} "
            f"award types ({meta.get('award_seasons', 0)} award seasons "
            f"read); peak: best season impact from trusted ESPN season rows "
            f"or the collected window; championship counts "
            f"({meta.get('champion_years', 0)} champion seasons indexed"
            + (f"; {meta.get('official_champions', 0)} careers counted from "
               f"the verified official record where ESPN's index can't reach"
               if meta.get("official_champions") else "")
            + ")"
        )
        quirks = (
            ". ESPN quirks kept as-is and captioned: ABA/NBA totals "
            "merged (Dr. J 30,026), the blocks leader category is "
            "mislabelled, and some pre-1977 careers have late-starting "
            "season rows (untrusted → peak/seasons blank)."
            if league == "nba" else
            ". ESPN quirks kept as-is: careers whose season rows can't "
            "be trusted show blank peak/seasons."
        )
        out["career_note"] = (
            f"All-{display}-history careers for {meta.get('pool', 0)} players "
            f"(career leaders + official-award winners + "
            f"{meta.get('window_41', 0)} collected players ≥"
            f"{ALLTIME_MIN_GP} GP), {meta.get('honour_wins', 0)} official "
            f"honours across {meta.get('award_types', 0)} award types"
            + (f"; rebounds for {meta.get('official_reb_lines', 0)} "
               "pre-1974 legends patched from the official record "
               "(career lines and season rows)"
               if meta.get("official_reb_lines") else "")
            + quirks
        )
    else:
        # Legacy window-only build: no ESPN history input, so say exactly
        # that -- no career_note key at all (the dashboard falls back to its
        # generic stamp note).
        out["alltime"]["source"] = (
            f"Collected box scores {labels[0]}→{labels[-1]} only; no ESPN "
            "career fetch (window-only build)")
        out["goat"]["source"] = (
            f"Collected window {labels[0]}→{labels[-1]} without official "
            "honours input: every row's honours component is dropped and "
            "rescaled (see data_gaps)")
    return out


if __name__ == "__main__":
    import sys

    league = sys.argv[2] if len(sys.argv) > 2 else "nba"
    target = sys.argv[1] if len(sys.argv) > 1 else None
    if target is None:
        season_re = leagues.season_dir_re(league)
        candidates = sorted(
            (name for name in os.listdir(leagues.raw_dir(league))
             if season_re.fullmatch(name)
             and glob.glob(os.path.join(leagues.raw_dir(league), name,
                                         "games", "*.json"))),
            reverse=True,
        )
        if not candidates:
            raise SystemExit(f"no collected seasons under {leagues.raw_dir(league)}")
        target = candidates[0]
    payload = build_payload(target, league=league)
    print(json.dumps(payload, indent=1)[:4000])
