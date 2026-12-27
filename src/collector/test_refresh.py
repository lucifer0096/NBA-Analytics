"""Offline tests for refresh_dashboard_fallbacks.py's committed-data writes.

Three contracts that would otherwise rot silently:

- the split schedule layout (one data/schedules/{season}.json per season +
  a thin index), including the legacy merged-envelope migration and the
  idempotence that keeps daily runs from churning stamps/git;
- race-history snapshots (one per UTC day, content-gated so a finished
  season freezes instead of growing forever);
- the CI-survival merge: every CI checkout has raw/ for the current season
  only, so refresh_awards must preserve the committed historical season
  payloads, the games inventory and the players projection instead of
  rebuilding everything from a one-season box scan.

Everything runs against tmp_path with monkeypatched dirs: no network, no
data/raw writes, no touching the real committed files.
"""

import csv
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import refresh_dashboard_fallbacks as refresh

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEDULE_FIELDS = ["game_id", "date", "season", "home_id", "home_abbrev",
                   "home_score", "away_id", "away_abbrev", "away_score",
                   "status", "neutral"]


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    """Point every data dir the refresh script writes at tmp_path."""
    raw = tmp_path / "raw"
    data = tmp_path / "data"
    (data / "processed").mkdir(parents=True)
    (data / "races").mkdir()
    raw.mkdir()
    monkeypatch.setattr(refresh, "RAW_DIR", str(raw))
    monkeypatch.setattr(refresh, "DATA_DIR", str(data))
    monkeypatch.setattr(refresh, "PROCESSED_DIR", str(data / "processed"))
    monkeypatch.setattr(refresh, "SCHEDULES_DIR", str(data / "schedules"))
    monkeypatch.setattr(refresh, "POSTSEASON_DIR",
                        str(data / "postseason"))
    monkeypatch.setattr(refresh, "RACES_DIR", str(data / "races"))
    return {"raw": raw, "data": data}


def _write_csv(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SCHEDULE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _row(game_id: str, season: str, status: str = "STATUS_FINAL",
         home_score: str = "94.0", away_score: str = "88.0") -> dict:
    return {"game_id": game_id, "date": "2016-04-13T23:00Z", "season": season,
            "home_id": "4", "home_abbrev": "CHI", "home_score": home_score,
            "away_id": "2", "away_abbrev": "BOS", "away_score": away_score,
            "status": status, "neutral": "False"}


# ---------------------------------------------------------------------------
# refresh_schedule: split files + thin index
# ---------------------------------------------------------------------------

def test_set_league_rebinds_paths_and_writes_wnba_names(monkeypatch):
    """One refresh pass = one league: set_league() rebinds every data path
    together and _in_dir gives the WNBA's committed files their '_wnba'
    names while the NBA keeps the historical ones."""
    saved = {name: getattr(refresh, name) for name in
             ("LEAGUE", "RAW_DIR", "SCHEDULES_DIR", "POSTSEASON_DIR",
              "RACES_DIR", "SEASON_DIR_RE")}
    try:
        refresh.set_league("wnba")
        assert refresh.LEAGUE == "wnba"
        assert refresh.RAW_DIR.endswith("raw_wnba")
        assert refresh.SCHEDULES_DIR.endswith("schedules_wnba")
        assert refresh.POSTSEASON_DIR.endswith("postseason_wnba")
        assert refresh.RACES_DIR.endswith("races_wnba")
        assert refresh.SEASON_DIR_RE.fullmatch("2026")
        assert not refresh.SEASON_DIR_RE.fullmatch("2010-11")
        assert refresh._dash("dashboard_teams.json").endswith(
            "dashboard_wnba_teams.json")
        assert refresh._dash("dashboard_players.json").endswith(
            "dashboard_wnba_players.json")
        assert refresh._in_dir(refresh.PROCESSED_DIR,
                               "dashboard_leaderboards.json").endswith(
            "dashboard_wnba_leaderboards.json")
        with pytest.raises(ValueError):
            refresh.set_league("nope")
    finally:
        # Plain setattr, not monkeypatch: setattr records the value in
        # place, so monkeypatch would undo back to THIS test's mutation.
        for name, value in saved.items():
            setattr(refresh, name, value)
    # NBA round trip: historical names restored, no '_wnba' anywhere.
    assert refresh.LEAGUE == "nba"
    assert refresh._dash("dashboard_teams.json").endswith(
        "dashboard_teams.json")
    assert "_wnba" not in refresh._dash("dashboard_teams.json")
    assert refresh.SEASON_DIR_RE.fullmatch("2010-11")


def test_wnba_season_candidates_are_single_year_labels(monkeypatch):
    """The candidate list for the WNBA never carries an NBA two-year label
    (the completed/current seasons are plain calendar years)."""
    saved = {name: getattr(refresh, name) for name in
             ("LEAGUE", "RAW_DIR", "SCHEDULES_DIR", "POSTSEASON_DIR",
              "RACES_DIR", "SEASON_DIR_RE")}
    try:
        refresh.set_league("wnba")
        candidates = refresh.season_candidates()
        assert candidates
        assert all(refresh.SEASON_DIR_RE.fullmatch(c) for c in candidates)
        # Two distinct seasons: the completed one and the current one.
        assert len(set(candidates)) >= 2
    finally:
        for name, value in saved.items():
            setattr(refresh, name, value)


def test_standings_candidates_lead_with_current_season():
    """Standings try the CURRENT season first (it is the app's default
    season once collected, so its table is the one that must load) while
    season_candidates() stays completed-first for leaderboards -- same
    members, reordered; single calendar years for the WNBA."""
    saved = {name: getattr(refresh, name) for name in
             ("LEAGUE", "RAW_DIR", "SCHEDULES_DIR", "RACES_DIR",
              "SEASON_DIR_RE")}
    try:
        for league in ("nba", "wnba"):
            refresh.set_league(league)
            current = refresh.espn_api.current_season_label(league=league)
            shared = refresh.season_candidates()
            candidates = refresh.standings_candidates()
            assert candidates[0] == current          # current leads
            assert set(candidates) == set(shared)    # same members, reordered
            assert len(set(candidates)) == len(candidates)  # deduped
            assert all(refresh.SEASON_DIR_RE.fullmatch(c)
                       for c in candidates)
    finally:
        for name, value in saved.items():
            setattr(refresh, name, value)


def test_refresh_schedule_splits_and_migrates(isolated):
    """The legacy merged envelope is materialised into per-season files (with
    its ORIGINAL stamp, not a fresh one), local raw csvs win with cleaned
    scores, and the index carries only {season: {games}} counts."""
    legacy = {
        "season": "2015-16", "games": [],
        "seasons": {"2015-16": [_row("1", "2015-16")]},
        "_generated_utc": "2026-09-24T00:00:00Z", "source": "local",
    }
    (isolated["data"] / "dashboard_schedule.json").write_text(
        json.dumps(legacy), encoding="utf-8")
    _write_csv(isolated["raw"] / "2026-27" / "schedule.csv",
               [_row("2", "2026-27"),
                _row("3", "2026-27", "STATUS_SCHEDULED", "", "")])

    index = refresh.refresh_schedule("2026-27")

    old = json.loads((isolated["data"] / "schedules" / "2015-16.json")
                     .read_text(encoding="utf-8"))
    assert old["games"] == [_row("1", "2015-16")]
    assert old["_generated_utc"] == "2026-09-24T00:00:00Z"  # stamp preserved

    new = json.loads((isolated["data"] / "schedules" / "2026-27.json")
                     .read_text(encoding="utf-8"))
    assert new["games"][0]["home_score"] == "94"  # "94.0" cleaned
    assert new["games"][0]["away_score"] == "88"
    assert new["games"][1]["home_score"] == ""  # scheduled stays empty

    assert index["season"] == "2026-27"
    assert index["seasons"] == {"2015-16": {"games": 1},
                                "2026-27": {"games": 2}}
    assert "games" not in index  # no merged 4.5MB blob in the index
    assert index["source"] == "local"
    assert index["_generated_utc"] == max(old["_generated_utc"],
                                          new["_generated_utc"])


def test_refresh_schedule_is_idempotent(isolated):
    """A second run with unchanged csvs rewrites nothing: every per-season
    stamp (and the index stamp derived from them) stays byte-identical, so
    daily CI runs only touch the season that actually changed."""
    _write_csv(isolated["raw"] / "2024-25" / "schedule.csv",
               [_row("1", "2024-25")])
    refresh.refresh_schedule("2026-27")
    paths = sorted((isolated["data"] / "schedules").glob("*.json"))
    before = {p.name: p.read_text(encoding="utf-8") for p in paths}
    before_index = (isolated["data"] / "dashboard_schedule.json").read_text(
        encoding="utf-8")

    refresh.refresh_schedule("2026-27")

    after = {p.name: p.read_text(encoding="utf-8") for p in paths}
    assert after == before
    assert (isolated["data"] / "dashboard_schedule.json").read_text(
        encoding="utf-8") == before_index


def test_refresh_schedule_keeps_committed_seasons_absent_locally(isolated):
    """A CI checkout's raw/ holds one season; the other committed seasons
    must survive a refresh untouched."""
    (isolated["data"] / "schedules").mkdir(parents=True)
    committed = {"season": "2010-11", "games": [_row("1", "2010-11")],
                 "_generated_utc": "2026-09-24T00:00:00Z", "source": "local"}
    (isolated["data"] / "schedules" / "2010-11.json").write_text(
        json.dumps(committed), encoding="utf-8")

    index = refresh.refresh_schedule("2026-27")

    assert index["seasons"]["2010-11"] == {"games": 1}
    kept = json.loads((isolated["data"] / "schedules" / "2010-11.json")
                      .read_text(encoding="utf-8"))
    assert kept == committed


# ---------------------------------------------------------------------------
# refresh_postseason_schedule: the separate postseason tree, same contracts
# ---------------------------------------------------------------------------

def test_refresh_postseason_schedule_writes_cleans_and_preserves(isolated):
    """Postseason rows land under data/postseason/ with refresh_schedule's
    contracts: scores cleaned "94.0" -> "94", scheduled rows keep their
    blanks, committed seasons absent locally preserved, unchanged content
    never rewritten (byte-identical stamps), and NO index file -- the app
    reads the selected season's file directly."""
    (isolated["data"] / "postseason").mkdir()
    committed = {"season": "2015-16",
                 "games": [_row("1", "2015-16", home_score="94",
                                away_score="88")],
                 "_generated_utc": "2026-09-24T00:00:00Z", "source": "local"}
    (isolated["data"] / "postseason" / "2015-16.json").write_text(
        json.dumps(committed), encoding="utf-8")
    _write_csv(isolated["raw"] / "2026-27" / "postseason.csv",
               [_row("5", "2026-27"),
                _row("6", "2026-27", "STATUS_SCHEDULED", "", "")])

    counts = refresh.refresh_postseason_schedule()

    assert counts == {"2015-16": 1, "2026-27": 2}
    old = json.loads((isolated["data"] / "postseason" / "2015-16.json")
                     .read_text(encoding="utf-8"))
    assert old == committed  # untouched: raw for it doesn't exist locally
    new = json.loads((isolated["data"] / "postseason" / "2026-27.json")
                     .read_text(encoding="utf-8"))
    assert new["season"] == "2026-27"
    assert new["games"][0]["home_score"] == "94"  # "94.0" cleaned
    assert new["games"][0]["away_score"] == "88"
    assert new["games"][1]["home_score"] == ""    # scheduled stays empty
    assert not (isolated["data"] / "dashboard_postseason.json").exists()
    assert not (isolated["data"] / "dashboard_schedule.json").exists()

    # Idempotent: a second run rewrites nothing (stamp included).
    before = (isolated["data"] / "postseason" / "2026-27.json").read_text(
        encoding="utf-8")
    refresh.refresh_postseason_schedule()
    assert (isolated["data"] / "postseason" / "2026-27.json").read_text(
        encoding="utf-8") == before


def test_refresh_postseason_schedule_never_touches_the_regular_tree(
        isolated):
    """The two trees never bleed: a postseason refresh writes files ONLY
    under data/postseason/ -- schedules/ and its index stay byte-identical
    (that separation is what keeps every computed view regular-season)."""
    (isolated["data"] / "schedules").mkdir(parents=True)
    regular = {"season": "2026-27", "games": [_row("1", "2026-27")],
               "_generated_utc": "2026-09-24T00:00:00Z", "source": "local"}
    (isolated["data"] / "schedules" / "2026-27.json").write_text(
        json.dumps(regular), encoding="utf-8")
    _write_csv(isolated["raw"] / "2026-27" / "schedule.csv",
               [_row("9", "2026-27")])
    _write_csv(isolated["raw"] / "2026-27" / "postseason.csv",
               [_row("5", "2026-27")])

    refresh.refresh_postseason_schedule()

    kept = json.loads((isolated["data"] / "schedules" / "2026-27.json")
                      .read_text(encoding="utf-8"))
    assert kept == regular  # regular tree never saw this pass


# ---------------------------------------------------------------------------
# _record_race_history: daily snapshots, content-gated
# ---------------------------------------------------------------------------

def test_record_race_history_gates_on_content_and_day(isolated):
    payload = {"season": "2030-31",
               "races": {"mvp": [{"player_id": 1, "player_name": "A",
                                  "rank": 1, "score": 50.0,
                                  "extra": "dropped"}],
                         "dpoy": []}}
    path = isolated["data"] / "races" / "2030-31.json"

    refresh._record_race_history([payload])
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert len(doc["snapshots"]) == 1
    snap = doc["snapshots"][0]
    assert snap["races"]["mvp"][0] == {"player_id": 1, "player_name": "A",
                                       "rank": 1, "score": 50.0}

    # Nothing moved since the earlier snapshot: no append.
    doc["snapshots"][0]["date"] = "2000-01-01"
    path.write_text(json.dumps(doc), encoding="utf-8")
    refresh._record_race_history([payload])
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert [s["date"] for s in doc["snapshots"]] == ["2000-01-01"]

    # Moved on a later day: appended as a new snapshot.
    moved = json.loads(json.dumps(payload))
    moved["races"]["mvp"][0]["score"] = 55.0
    refresh._record_race_history([moved])
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert [s["date"] for s in doc["snapshots"]] == ["2000-01-01",
                                                     doc["snapshots"][-1]["date"]]
    assert len(doc["snapshots"]) == 2
    assert doc["snapshots"][0]["races"]["mvp"][0]["score"] == 50.0

    # Same day, content changed again (late box scores): replaced, not grown.
    moved["races"]["mvp"][0]["score"] = 60.0
    refresh._record_race_history([moved])
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert len(doc["snapshots"]) == 2
    assert doc["snapshots"][-1]["races"]["mvp"][0]["score"] == 60.0

    # A frozen season (content identical to the last snapshot) stops forever.
    doc["snapshots"][-1]["date"] = "2000-01-02"
    path.write_text(json.dumps(doc), encoding="utf-8")
    refresh._record_race_history([moved])
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert len(doc["snapshots"]) == 2
    assert doc["snapshots"][-1]["date"] == "2000-01-02"


def test_record_race_history_caps_snapshots(isolated):
    """The newest RACE_HISTORY_CAP snapshots are kept: an over-full history
    appends (content moved) and drops the oldest entries in the same write."""
    path = isolated["data"] / "races" / "2030-31.json"
    doc = {"season": "2030-31",
           "snapshots": [{"date": "2000-01-01", "races": {"mvp": [{"x": i}]}}
                         for i in range(refresh.RACE_HISTORY_CAP + 5)]}
    path.write_text(json.dumps(doc), encoding="utf-8")

    refresh._record_race_history([{"season": "2030-31", "races": {"mvp": []}}])

    doc = json.loads(path.read_text(encoding="utf-8"))
    assert len(doc["snapshots"]) == refresh.RACE_HISTORY_CAP


# ---------------------------------------------------------------------------
# refresh_awards: the CI-survival merge
# ---------------------------------------------------------------------------

@pytest.fixture()
def partial_raw_env(isolated):
    """A CI-shaped checkout: raw/ has ONE season, while the committed
    envelope and players projection know all of history."""
    game = isolated["raw"] / "2024-25" / "games" / "1.json"
    game.parent.mkdir(parents=True)
    game.write_text("{}", encoding="utf-8")

    real_data = REPO_ROOT / "data"
    real_awards = json.loads((real_data / "dashboard_awards.json").read_text(
        encoding="utf-8"))
    real_players = json.loads((real_data / "dashboard_players.json").read_text(
        encoding="utf-8"))
    prior = {
        "seasons": {k: real_awards["seasons"][k]
                    for k in ("2010-11", "2024-25")
                    if k in real_awards["seasons"]},
        "games_by_season": {k: real_awards["games_by_season"][k]
                            for k in ("2010-11", "2024-25")
                            if k in real_awards["games_by_season"]},
        "goat": real_awards.get("goat"),
        "alltime": real_awards.get("alltime"),
        "window": real_awards.get("window"),
        "career_note": real_awards.get("career_note"),
        "_generated_utc": "2026-09-20T00:00:00Z",
        "source": "local",
    }
    assert len(prior["seasons"]) == 2, "committed envelope lacks fixtures"
    (isolated["data"] / "dashboard_awards.json").write_text(
        json.dumps(prior), encoding="utf-8")
    slice_players = dict(list(real_players["players"].items())[:5])
    (isolated["data"] / "dashboard_players.json").write_text(
        json.dumps({"players": slice_players,
                    "_generated_utc": "2026-09-20T00:00:00Z",
                    "source": "local"}), encoding="utf-8")
    return {"prior": prior, "players": slice_players}


def _fresh_payload(season: str) -> dict:
    return {"season": season,
            "races": {"mvp": [{"player_id": 9, "player_name": "Fresh",
                               "rank": 1, "score": 42.0}]},
            "leaders": {}}


def test_refresh_awards_preserves_history_when_raw_is_partial(
        isolated, partial_raw_env, monkeypatch):
    """The one-season CI checkout: fresh races for the local season, every
    committed historical payload + inventory count preserved, and the window
    pool fed from the COMMITTED players projection (not the one-season box
    scan). History failure keeps the previous career half while the freshly
    computed races still land."""
    import awards
    import history

    monkeypatch.setattr(awards, "build_payload",
                        lambda season, raw_dir=None, league="nba",
                        rookies=None, season_aggregates=None:
                        _fresh_payload(season))
    captured = {}

    def _boom(window_players, cache=None, live=True):
        captured["players"] = window_players
        raise RuntimeError("offline")

    monkeypatch.setattr(history, "build", _boom)

    envelope = refresh.refresh_awards(["2010-11", "2024-25", "2026-27"])

    # Local season rebuilt, the absent season's payload preserved verbatim.
    assert envelope["seasons"]["2010-11"] == \
        partial_raw_env["prior"]["seasons"]["2010-11"]
    assert envelope["seasons"]["2024-25"]["races"]["mvp"][0]["player_id"] == 9
    # Inventory: prior counts preserved, the locally-observed season wins.
    assert envelope["games_by_season"]["2010-11"] == \
        partial_raw_env["prior"]["games_by_season"]["2010-11"]
    assert envelope["games_by_season"]["2024-25"] == 1  # local box file
    # Window pool came from the committed projection, not raw.
    assert [p["player_id"] for p in captured["players"]] == \
        [p["player_id"] for p in partial_raw_env["players"].values()]
    # History failed: career half preserved, players file untouched.
    assert envelope["goat"] == partial_raw_env["prior"]["goat"]
    assert envelope["career_note"] == partial_raw_env["prior"]["career_note"]
    players_on_disk = json.loads(
        (isolated["data"] / "dashboard_players.json").read_text(
            encoding="utf-8"))
    assert set(players_on_disk["players"]) == set(partial_raw_env["players"])
    # The local season's race got snapshotted.
    assert (isolated["data"] / "races" / "2024-25.json").exists()


def test_refresh_awards_window_metadata_spans_merged_seasons(
        isolated, partial_raw_env, monkeypatch):
    """When history succeeds, the rebuilt career half's window metadata must
    describe the MERGED collected window (both seasons), not just the one
    season the local raw happens to carry."""
    import awards
    import history

    monkeypatch.setattr(awards, "build_payload",
                        lambda season, raw_dir=None, league="nba",
                        rookies=None, season_aggregates=None:
                        _fresh_payload(season))
    real_players = json.loads(
        (REPO_ROOT / "data" / "dashboard_players.json").read_text(
            encoding="utf-8"))
    sample = [dict(p) for p in list(real_players["players"].values())[:2]]

    monkeypatch.setattr(
        history, "build",
        lambda window_players, cache=None, live=True: {
            "players": sample,
            "honours": {},
            "champions": {},
            "finals_mvp": {2025: [{"player_id": 7,
                                   "player_name": "Sample Winner",
                                   "team_id": 8}]},
            "official_winners": {2025: {"mvp": [{"player_id": 7,
                                                 "player_name":
                                                 "Sample Winner"}]}},
            "meta": {"pool": len(window_players), "espn_lines": 2,
                     "window_fallback": 0, "honour_wins": 0, "award_types": 0,
                     "award_seasons": 0, "champion_years": 0},
            "stamp": "2026-09-26T00:00:00Z",
        })

    envelope = refresh.refresh_awards(["2024-25", "2026-27"])

    assert envelope["window"]["first"] == "2010-11"
    assert envelope["window"]["last"] == "2024-25"
    assert envelope["window"]["seasons"] == 2
    assert envelope["window"]["players"] == 5  # committed projection length
    written = json.loads(
        (isolated["data"] / "dashboard_players.json").read_text(
            encoding="utf-8"))
    assert set(written["players"]) == {str(p["player_id"]) for p in sample}
    # The Finals MVP tracker's feed passes through to the published file.
    assert written["finals_mvp"]["2025"][0]["player_name"] == "Sample Winner"
    assert written["official_winners"]["2025"]["mvp"][0]["player_name"] == \
        "Sample Winner"


def test_refresh_awards_keeps_only_the_two_season_mip_baseline(
        isolated, partial_raw_env, monkeypatch):
    """season_aggregates is a rolling two-season MIP baseline: the prior
    envelope's copy is handed to build_payload (so a prior season this
    checkout can't read box scores for still feeds the race) and only the
    current season + its predecessor are written back -- never every
    season a full local rebuild touches, which would grow the envelope
    without bound."""
    import awards
    import history

    current = refresh.espn_api.current_season_label(league="nba")
    keep = {current, awards.previous_season(current, "nba")}
    stale = "2010-11"                      # no run ever reads it back
    path = isolated["data"] / "dashboard_awards.json"
    prior = json.loads(path.read_text(encoding="utf-8"))
    prior["season_aggregates"] = {
        label: {"min_games": 4, "players": [{"player_id": 1}]}
        for label in keep | {stale}}
    path.write_text(json.dumps(prior), encoding="utf-8")

    seen = {}

    def _capture(season, raw_dir=None, league="nba", rookies=None,
                 season_aggregates=None):
        seen[season] = dict(season_aggregates or {})
        return _fresh_payload(season)

    def _boom(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(awards, "build_payload", _capture)
    monkeypatch.setattr(history, "build", _boom)

    envelope = refresh.refresh_awards(["2024-25"])

    # The committed baseline was handed to the build (its fallback source).
    assert stale in seen["2024-25"]
    assert seen["2024-25"][stale]["players"] == [{"player_id": 1}]
    # Written back: the two seasons MIP can ask for, nothing else.
    assert set(envelope["season_aggregates"]) == keep


def test_refresh_awards_wires_debut_records_into_the_roy_race(
        isolated, monkeypatch):
    """Rookie identities flow into every rebuilt payload from the debut
    records, in the refresh's documented order: the fresh history build's
    entries merged over the committed index's stable facts (the fallback
    when history fails), each season filtered to ITS OWN start-year
    rookies. (The season being played has its newcomers fetched by a
    separate seam -- neither source's 41-GP gate reaches them -- in
    test_refresh_awards_fetches_current_season_newcomers_for_roy.)
    With debut records nowhere the call degrades to an explicit
    None -- the four box-score races still build, no rookies guessed from
    first appearance in the window."""
    import awards
    import history

    # A local season so labels aren't empty (its box content never
    # matters: build_payload is stubbed to CAPTURE the rookie set).
    game = isolated["raw"] / "2024-25" / "games" / "1.json"
    game.parent.mkdir(parents=True)
    game.write_text("{}", encoding="utf-8")

    def _write_index(players: dict) -> None:
        # Each scenario starts from ITS OWN committed index: a successful
        # history run rewrites the real file (both stub rows sit below the
        # index's 41-GP gate, so scenario 1 empties it).
        (isolated["data"] / "dashboard_players.json").write_text(
            json.dumps({"players": players}), encoding="utf-8")

    # Committed state: an envelope (so the window pool comes from the
    # players projection) and an index whose only debut is a 2010 vet --
    # nobody's rookie in 2024-25.
    (isolated["data"] / "dashboard_awards.json").write_text(json.dumps(
        {"seasons": {"2010-11": {"season": "2010-11",
                                 "races": {"mvp": []}, "leaders": {}}}}),
        encoding="utf-8")
    _write_index({"11": {"player_id": 11, "debut": 2010, "gp": 800},
                  "12": {"player_id": 12, "gp": 5}})

    captured = {}

    def _capture(season, raw_dir=None, league="nba", rookies=None,
                 season_aggregates=None):
        captured[season] = rookies
        return _fresh_payload(season)

    monkeypatch.setattr(awards, "build_payload", _capture)
    monkeypatch.setattr(history, "build", lambda window_players, cache=None,
                        live=True: {
                            "players": [{"player_id": 13, "debut": 2024,
                                         "gp": 12},
                                        {"player_id": 14, "debut": 2023}],
                            "honours": {}, "champions": {},
                            "meta": {"pool": len(window_players)},
                            "stamp": "x"})

    refresh.refresh_awards(["2024-25"])
    # 2024-25's start year is 2024: hist's fresh rookie joins, the
    # committed index's 2010 veteran and its debut-less row don't.
    assert captured["2024-25"] == {13}

    # History failed -> the committed index is the stable fallback: its
    # debut years still feed the race (an empty set for this season is an
    # honest 'no rookies known', not a None guess).
    captured.clear()
    _write_index({"11": {"player_id": 11, "debut": 2010, "gp": 800},
                  "12": {"player_id": 12, "gp": 5}})
    monkeypatch.setattr(history, "build", _raise("offline"))
    refresh.refresh_awards(["2024-25"])
    assert captured["2024-25"] == set()

    # No debut records anywhere -> None: build_payload then ships the four
    # box-score races only, and the refresh's own note says why.
    captured.clear()
    _write_index({"11": {"player_id": 11, "gp": 800}})
    refresh.refresh_awards(["2024-25"])
    assert captured["2024-25"] is None


def test_refresh_awards_fetches_current_season_newcomers_for_roy(
        isolated, monkeypatch, capsys):
    """The in-season ROY roster seam: box-score players of the CURRENT
    season who have no debut record yet (exactly the players the index's
    and history's 41-GP gates skip) go to ensure_debuts, and whatever it
    confirms becomes that season's rookie set -- an already-indexed
    veteran in the same scan is never re-asked, a season that is NOT
    current never triggers the fetch, and a failed fetch leaves the
    races standing on the index's records with a warning."""
    import awards
    import history

    game = isolated["raw"] / "2024-25" / "games" / "1.json"
    game.parent.mkdir(parents=True)
    game.write_text(json.dumps({"players": [
        {"player_id": 99, "player_name": "Newcomer", "team_abbrev": "NYK",
         "starter": False, "did_not_play": False, "min": 30, "pts": 12,
         "reb": 4, "ast": 3, "stl": 1, "blk": 0, "to": 2},
        {"player_id": 11, "player_name": "Veteran", "team_abbrev": "BOS",
         "starter": True, "did_not_play": False, "min": 32, "pts": 20,
         "reb": 5, "ast": 5, "stl": 1, "blk": 0, "to": 3},
    ]}), encoding="utf-8")
    # Envelope (window pool from the committed projection) + an index that
    # already knows the veteran's 2010 debut but nothing about the newcomer.
    (isolated["data"] / "dashboard_awards.json").write_text(json.dumps(
        {"seasons": {"2010-11": {"season": "2010-11",
                                 "races": {"mvp": []}, "leaders": {}}}}),
        encoding="utf-8")
    (isolated["data"] / "dashboard_players.json").write_text(json.dumps(
        {"players": {"11": {"player_id": 11, "debut": 2010, "gp": 800}}}),
        encoding="utf-8")

    monkeypatch.setattr(refresh.espn_api, "current_season_label",
                        lambda league="nba": "2024-25")
    captured, asked = {}, []

    def _capture(season, raw_dir=None, league="nba", rookies=None,
                 season_aggregates=None):
        captured[season] = rookies
        return _fresh_payload(season)

    monkeypatch.setattr(awards, "build_payload", _capture)
    monkeypatch.setattr(history, "build", lambda window_players, cache=None,
                        live=True: {"players": [], "honours": {},
                                    "champions": {}, "meta": {}, "stamp": "x"})

    def _ensure(ids, live=True):
        asked.append(set(ids))
        return {99: 2024}          # ESPN confirms the newcomer only

    monkeypatch.setattr(history, "ensure_debuts", _ensure)

    refresh.refresh_awards(["2024-25"])

    assert asked == [{99}]                  # 11 already has a record
    assert captured["2024-25"] == {99}      # start-year rookies from it

    # Not the current season -> the fetch never runs; settled seasons read
    # their rookies from the index/history exactly as before.
    asked.clear()
    monkeypatch.setattr(refresh.espn_api, "current_season_label",
                        lambda league="nba": "2025-26")
    refresh.refresh_awards(["2024-25"])
    assert asked == []

    # A failed fetch must not kill the rebuild: the races still land on
    # the index's records, with a warning saying why. (The earlier
    # successful runs rewrote the index from the stub history's -- empty
    # -- output, so restore the committed facts first, as the real world
    # has them.)
    (isolated["data"] / "dashboard_players.json").write_text(json.dumps(
        {"players": {"11": {"player_id": 11, "debut": 2010, "gp": 800}}}),
        encoding="utf-8")
    monkeypatch.setattr(refresh.espn_api, "current_season_label",
                        lambda league="nba": "2024-25")

    def _boom(ids, live=True):
        raise OSError("cache unwritable")

    monkeypatch.setattr(history, "ensure_debuts", _boom)
    captured.clear()
    refresh.refresh_awards(["2024-25"])
    assert captured["2024-25"] == set()      # index vet only: honest empty
    assert "in-season debut fetch failed" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Stamp-stable writes: the game-night cadence (collector.yml runs hourly
# through the 01:00-06:30 UTC finish window) would otherwise commit a fresh
# _generated_utc on every dashboard file several times a day. _write compares
# CONTENT with freshness stamps stripped and keeps the committed file (and
# its honest last-updated stamp) whenever nothing else moved.
# ---------------------------------------------------------------------------

def test_write_keeps_file_and_stamp_when_only_stamps_differ(isolated):
    path = isolated["data"] / "dashboard_teams.json"
    old = {"teams": [{"team_id": 1, "abbrev": "ATL"}],
           "_generated_utc": "2026-10-20T00:00:00Z", "source": "espn"}
    path.write_text(json.dumps(old), encoding="utf-8")

    fresh = {"teams": [{"team_id": 1, "abbrev": "ATL"}],
             "_generated_utc": "2026-10-24T03:40:00Z", "source": "espn"}
    assert refresh._write(str(path), fresh) is False  # stamp-only: no write
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == old  # stamp preserved, byte-for-byte content

    # Real content movement still lands, stamps included.
    moved = {"teams": [{"team_id": 1, "abbrev": "ATL"},
                       {"team_id": 2, "abbrev": "BOS"}],
             "_generated_utc": "2026-10-24T03:41:00Z", "source": "espn"}
    assert refresh._write(str(path), moved) is True
    assert json.loads(path.read_text(encoding="utf-8")) == moved


def test_write_strips_stamps_at_any_depth_and_heals_corrupt_files(
        isolated):
    """Freshness keys live inside the history meta too; a corrupt or missing
    on-disk file is healed by the next write instead of raising."""
    path = isolated["data"] / "dashboard_players.json"
    payload = {"players": {"7": {"player_id": 7}},
               "meta": {"pool": 1, "stamp": "2026-10-24T03:40:00Z"}}
    first = refresh._write(str(path), payload)
    assert first is True
    # Same content, new nested stamp -> silent.
    restamped = {"players": {"7": {"player_id": 7}},
                 "meta": {"pool": 1, "stamp": "2026-10-24T04:40:00Z"}}
    assert refresh._write(str(path), restamped) is False
    # Corrupt on-disk bytes -> rewritten (healing), not a crash.
    path.write_text("{broken json", encoding="utf-8")
    assert refresh._write(str(path), restamped) is True
    assert json.loads(path.read_text(encoding="utf-8")) == restamped


# ---------------------------------------------------------------------------
# Fault isolation: transient ESPN failures and corrupt local files must
# degrade to the committed fallbacks instead of killing the refresh run
# (the Sep 2026 weekly-refresh failure opened issue #1).
# ---------------------------------------------------------------------------

def _raise(message="HTTP Error 500: Internal Server Error"):
    def raiser(*args, **kwargs):
        raise RuntimeError(message)
    return raiser


def test_refresh_teams_keeps_committed_on_fetch_failure(isolated, monkeypatch):
    committed = {"teams": [{"team_id": 1, "abbrev": "ATL"}],
                 "_generated_utc": "2026-09-20T00:00:00Z", "source": "espn"}
    (isolated["data"] / "dashboard_teams.json").write_text(
        json.dumps(committed), encoding="utf-8")
    monkeypatch.setattr(refresh.espn_api, "get_teams", _raise())

    assert refresh.refresh_teams() == committed
    on_disk = json.loads((isolated["data"] / "dashboard_teams.json")
                         .read_text(encoding="utf-8"))
    assert on_disk == committed  # untouched, nothing raised


def test_refresh_injuries_writes_report_and_degrades_honestly(
        isolated, monkeypatch):
    """The current injury report lands as data/dashboard_injuries.json
    with the stamp envelope; a fetch failure OR an unrecognized shape
    keeps the committed rows (an outage never blanks the tab, a shape
    change never writes an empty over real rows), while ESPN's own empty
    answer -- nobody hurt, between seasons -- is written as such."""
    payload = {"injuries": [
        {"displayName": "Atlanta Hawks", "injuries": [
            {"status": "Out", "shortComment": "out a week",
             "date": "2026-11-05T01:19Z",
             "athlete": {"displayName": "Some Player"}}]}]}
    monkeypatch.setattr(refresh.espn_api, "get_injuries",
                        lambda league="nba": payload)
    made = refresh.refresh_injuries()
    assert [r["player_name"] for r in made["injuries"]] == ["Some Player"]
    on_disk = json.loads((isolated["data"] / "dashboard_injuries.json")
                         .read_text(encoding="utf-8"))
    assert on_disk["injuries"] == made["injuries"]
    assert on_disk["source"] == "espn" and on_disk["_generated_utc"]

    committed = {"injuries": made["injuries"],
                 "_generated_utc": "2026-11-04T00:00:00Z", "source": "espn"}
    (isolated["data"] / "dashboard_injuries.json").write_text(
        json.dumps(committed), encoding="utf-8")

    monkeypatch.setattr(refresh.espn_api, "get_injuries", _raise())
    assert refresh.refresh_injuries() == committed

    monkeypatch.setattr(refresh.espn_api, "get_injuries",
                        lambda league="nba": {"status": {"code": 200}})
    assert refresh.refresh_injuries() == committed
    on_disk = json.loads((isolated["data"] / "dashboard_injuries.json")
                         .read_text(encoding="utf-8"))
    assert on_disk == committed  # still the real rows, never an empty

    monkeypatch.setattr(refresh.espn_api, "get_injuries",
                        lambda league="nba": {"injuries": []})
    assert refresh.refresh_injuries() == {"injuries": []}
    on_disk = json.loads((isolated["data"] / "dashboard_injuries.json")
                         .read_text(encoding="utf-8"))
    assert on_disk["injuries"] == []  # ESPN's empty IS the answer


def test_refresh_positions_corrupt_raw_and_failed_fetch_keeps_committed(
        isolated, monkeypatch):
    committed = {"players": [{"player_id": 7, "position": "G"}],
                 "_generated_utc": "2026-09-20T00:00:00Z", "source": "espn"}
    (isolated["data"] / "dashboard_positions.json").write_text(
        json.dumps(committed), encoding="utf-8")
    (isolated["raw"] / "player_positions.json").write_text(
        "{broken json", encoding="utf-8")
    monkeypatch.setattr(refresh.espn_api, "get_teams", _raise())

    assert refresh.refresh_positions() == committed


def test_refresh_positions_partial_fetch_writes_what_arrived(
        isolated, monkeypatch):
    """One team's roster 500: the other team's rows still land (the failed
    team's players show honest missing positions until a later run)."""
    monkeypatch.setattr(refresh.espn_api, "get_teams",
                        lambda league="nba": {})
    monkeypatch.setattr(refresh.parsing, "parse_teams",
                        lambda payload: [{"team_id": 1}, {"team_id": 2}])

    def get_roster(team_id, season, league="nba"):
        if team_id == 1:
            raise RuntimeError("HTTP Error 500: Internal Server Error")
        return {}

    monkeypatch.setattr(refresh.espn_api, "get_roster", get_roster)
    monkeypatch.setattr(refresh.parsing, "parse_roster",
                        lambda payload, team_id: [{"player_id": 9,
                                                   "team_id": team_id,
                                                   "position": "G"}])

    assert refresh.refresh_positions() == {
        "players": [{"player_id": 9, "team_id": 2, "position": "G"}]}


def test_refresh_leaderboards_skips_corrupt_box_file(isolated):
    games = isolated["raw"] / "2024-25" / "games"
    games.mkdir(parents=True)
    good = {"players": [{"player_id": 1, "player_name": "Good",
                         "team_abbrev": "BOS", "did_not_play": False,
                         "min": 30, "pts": 20}]}
    (games / "1.json").write_text(json.dumps(good), encoding="utf-8")
    (games / "2.json").write_text("{truncated", encoding="utf-8")

    out = refresh.refresh_leaderboards(["2024-25", "2010-11"])

    assert out["season"] == "2024-25"
    assert [row["player_name"] for row in out["leaders"]] == ["Good"]


def test_refresh_leaderboards_all_corrupt_keeps_committed(isolated):
    committed = {"season": "2024-25", "leaders": [{"player_id": 1}],
                 "_generated_utc": "2026-09-20T00:00:00Z", "source": "local"}
    out_path = isolated["data"] / "processed" / "dashboard_leaderboards.json"
    out_path.write_text(json.dumps(committed), encoding="utf-8")
    games = isolated["raw"] / "2024-25" / "games"
    games.mkdir(parents=True)
    (games / "1.json").write_text("{truncated", encoding="utf-8")

    assert refresh.refresh_leaderboards(["2024-25"]) == {}
    assert json.loads(out_path.read_text(encoding="utf-8")) == committed


def test_refresh_awards_survives_one_seasons_build_failure(
        isolated, partial_raw_env, monkeypatch):
    """A corrupt box file raising inside build_payload for the local season:
    both seasons keep their committed payloads verbatim and the run lives."""
    import awards
    import history

    monkeypatch.setattr(awards, "build_payload", _raise("corrupt box score"))
    monkeypatch.setattr(history, "build", _raise("offline"))

    envelope = refresh.refresh_awards(["2024-25", "2010-11"])

    assert envelope["seasons"] == partial_raw_env["prior"]["seasons"]
    assert envelope["goat"] == partial_raw_env["prior"]["goat"]


def test_refresh_awards_career_build_failure_keeps_previous_career(
        isolated, partial_raw_env, monkeypatch):
    import awards
    import history

    monkeypatch.setattr(awards, "build_payload",
                        lambda season, raw_dir=None, league="nba",
                        rookies=None, season_aggregates=None:
                        _fresh_payload(season))
    real_players = json.loads(
        (REPO_ROOT / "data" / "dashboard_players.json").read_text(
            encoding="utf-8"))
    sample = [dict(p) for p in list(real_players["players"].values())[:2]]
    monkeypatch.setattr(
        history, "build",
        lambda window_players, cache=None, live=True: {
            "players": sample, "honours": {}, "champions": {},
            "meta": {"pool": len(window_players)}, "stamp": "x"})
    monkeypatch.setattr(awards, "build_career", _raise("boom"))

    envelope = refresh.refresh_awards(["2024-25", "2026-27"])

    # Fresh races still landed; the career half stays the committed one.
    assert envelope["seasons"]["2024-25"]["races"]["mvp"][0]["player_id"] == 9
    assert envelope["goat"] == partial_raw_env["prior"]["goat"]
    assert envelope["career_note"] == partial_raw_env["prior"]["career_note"]


# ---------------------------------------------------------------------------
# projection accuracy ledger
# ---------------------------------------------------------------------------

def _proj_payload(rows: list, season: str = "2026-27") -> dict:
    return {"season": season, "projections": rows}


def _proj_row(game_id: str, player_id: int, days_out: int,
              projected: float, position: str = "F") -> dict:
    """A projection made for a game `days_out` days from today."""
    from datetime import datetime, timedelta, timezone

    game_day = datetime.now(timezone.utc).date() + timedelta(days=days_out)
    return {"game_id": game_id, "date": f"{game_day.isoformat()}T20:00Z",
            "season": "2026-27", "player_id": player_id, "team_id": 4,
            "opponent_id": 2, "is_home": True, "position": position,
            "projected_points": projected}


def test_projection_accuracy_upserts_by_bucket(isolated):
    """The ledger keeps the LAST projection per (game, player, horizon
    bucket): a re-run inside a bucket overwrites, a later horizon adds a
    row, and a game outside the 21-day window is not recorded at all --
    that is what keeps the committed file bounded."""
    first = refresh.refresh_projection_accuracy(
        "2026-27", _proj_payload([_proj_row("4019", 1, days_out=10,
                                           projected=18.0)]))
    assert first["seasons"]["2026-27"]["pending"] == 1

    # Same bucket, same key: newest value wins, still one row.
    refresh.refresh_projection_accuracy(
        "2026-27", _proj_payload([_proj_row("4019", 1, days_out=9,
                                           projected=21.5)]))
    # Closer horizon: a NEW bucket row for the same player.
    refresh.refresh_projection_accuracy(
        "2026-27", _proj_payload([_proj_row("4019", 1, days_out=1,
                                           projected=24.0)]))
    # Outside the window: not recorded, ledger stays at 2 rows.
    out = refresh.refresh_projection_accuracy(
        "2026-27", _proj_payload([_proj_row("4019", 1, days_out=30,
                                           projected=1.0)]))

    import pandas as pd

    ledger = pd.read_csv(Path(isolated['data']) / "projection_ledger"
                         / "2026-27.csv", dtype=str)
    assert len(ledger) == 2
    assert sorted(ledger["bucket"]) == ["1-2 days out", "8-14 days out"]
    # The same-bucket overwrite kept the newest projection, not the first.
    assert float(ledger[ledger["bucket"] == "8-14 days out"]
                 ["projected_points"].iloc[0]) == 21.5
    assert out["seasons"]["2026-27"]["pending"] == 2


def test_projection_accuracy_settles_against_box_score(isolated):
    """Once a game's box score exists, its ledger rows move to the settled
    trail with the REAL final: a played row scores its actual points from
    scoring.score_row, a did-not-play row scores 0, a projected player with
    no box-score row is recorded with an empty actual (counted, never
    scored as 0), and games without a box score stay pending."""
    games_dir = Path(isolated["raw"]) / "2026-27" / "games"
    games_dir.mkdir(parents=True)

    refresh.refresh_projection_accuracy(
        "2026-27",
        _proj_payload([
            _proj_row("4019", 1, days_out=2, projected=20.0),
            _proj_row("4019", 2, days_out=2, projected=10.0),
            _proj_row("4019", 3, days_out=2, projected=5.0),
            _proj_row("4020", 4, days_out=1, projected=8.0),
        ]))

    (games_dir / "4019.json").write_text(json.dumps({"players": [
        # 10 + 5 + 2*3 + 3*1 + 3*0 - 2 = 22 under the default line.
        {"game_id": "4019", "player_id": 1, "player_name": "P One",
         "did_not_play": False, "min": 30, "pts": 10, "reb": 5, "ast": 3,
         "stl": 1, "blk": 0, "to": 2},
        {"game_id": "4019", "player_id": 2, "player_name": "P Two",
         "did_not_play": True, "min": 0, "pts": 0, "reb": 0, "ast": 0,
         "stl": 0, "blk": 0, "to": 0},
    ]}), encoding="utf-8")

    out = refresh.refresh_projection_accuracy("2026-27")
    entry = out["seasons"]["2026-27"]

    # Errors are over the two rows with a real final: |22-20| and |0-10|.
    assert entry["scored"] == 2
    assert entry["no_player_row"] == 1
    assert entry["dnp_zero"] == 1
    assert entry["pending"] == 1, "the game without a box score must stay"
    bucket = entry["buckets"][0]
    assert bucket["bucket"] == "1-2 days out"
    assert bucket["n"] == 2
    assert bucket["mae"] == 6.0
    assert bucket["bias"] == -4.0
    assert bucket["rmse"] == 7.21

    import pandas as pd

    trail = pd.read_csv(Path(isolated['data']) / "projection_accuracy"
                        / "2026-27.csv", dtype=str)
    assert len(trail) == 3
    by_pid = trail.set_index("player_id")
    assert float(by_pid.loc["1", "actual"]) == 22.0
    assert by_pid.loc["1", "played"] == "1"
    assert float(by_pid.loc["2", "actual"]) == 0.0
    assert by_pid.loc["2", "played"] == "0"
    assert pd.isna(by_pid.loc["3", "actual"])

    ledger = pd.read_csv(Path(isolated['data']) / "projection_ledger"
                         / "2026-27.csv", dtype=str)
    assert list(ledger["game_id"]) == ["4020"]


def test_projection_accuracy_deletes_an_empty_ledger(isolated):
    """When the last pending row settles, the ledger file is removed
    instead of lingering as a header-only file the workflow would keep
    committing forever."""
    games_dir = Path(isolated["raw"]) / "2026-27" / "games"
    games_dir.mkdir(parents=True)
    refresh.refresh_projection_accuracy(
        "2026-27", _proj_payload([_proj_row("4019", 1, days_out=1,
                                           projected=12.0)]))
    (games_dir / "4019.json").write_text(json.dumps({"players": [
        {"game_id": "4019", "player_id": 1, "player_name": "P One",
         "did_not_play": False, "min": 10, "pts": 4, "reb": 1, "ast": 0,
         "stl": 0, "blk": 0, "to": 0},
    ]}), encoding="utf-8")

    refresh.refresh_projection_accuracy("2026-27")

    assert not (Path(isolated['data']) / "projection_ledger"
                / "2026-27.csv").exists()


def test_projection_accuracy_runs_for_wnba_with_wnba_paths(isolated,
                                                           monkeypatch):
    """Both leagues carry their own model, so the WNBA pass runs the same
    ledger against WNBA raw box scores and keeps its own suffixed files
    (`projection_ledger_wnba/`, `projection_accuracy_wnba/`,
    `dashboard_wnba_projection_accuracy.json`) -- labels like '2026' never
    mix with the NBA's '2026-27'."""
    monkeypatch.setattr(refresh, "LEAGUE", "wnba")
    games_dir = Path(isolated["raw"]) / "2026" / "games"
    games_dir.mkdir(parents=True)
    row = _proj_row("5019", 11, days_out=1, projected=12.0)
    row["season"] = "2026"
    row["naive_points"] = 10.0
    payload = {"season": "2026", "projections": [row]}
    refresh.refresh_projection_accuracy("2026", payload)

    (games_dir / "5019.json").write_text(json.dumps({"players": [
        {"game_id": "5019", "player_id": 11, "player_name": "W One",
         "did_not_play": False, "min": 25, "pts": 10, "reb": 3, "ast": 2,
         "stl": 1, "blk": 0, "to": 1},
    ]}), encoding="utf-8")
    out = refresh.refresh_projection_accuracy("2026")
    entry = out["seasons"]["2026"]
    assert out["league"] == "wnba"
    assert entry["scored"] == 1 and entry["pending"] == 0
    # Actual under the default weights: 10 + 3 + 2*2 + 3*1 - 1 = 19;
    # model MAE 7, naive MAE (19 - 10) = 9 -> model delta -2 (better here).
    assert entry["overall"]["mae"] == 7.0
    assert entry["naive"]["mae"] == 9.0
    assert entry["naive"]["model_mae"] == 7.0
    assert entry["bands"][0]["band"] == "10-20"
    assert entry["bands"][0]["n"] == 1

    assert (Path(isolated["data"]) / "projection_accuracy_wnba"
            / "2026.csv").exists()
    assert (Path(isolated["data"])
            / "dashboard_wnba_projection_accuracy.json").exists()
    assert not (Path(isolated["data"]) / "projection_accuracy").exists()


def test_projection_accuracy_exposes_bands_series_and_naive(isolated):
    """The aggregate carries the #8 calibration views: projection-band
    calibration, a date-ordered residual series and naive-baseline MAE."""
    games_dir = Path(isolated["raw"]) / "2026-27" / "games"
    games_dir.mkdir(parents=True)
    rows = []
    for idx, (days, projected, naive) in enumerate(
            [(1, 12.0, 10.0), (3, 24.0, 20.0)], start=1):
        r = _proj_row(f"60{idx}", idx, days_out=days, projected=projected)
        r["naive_points"] = naive
        rows.append(r)
    refresh.refresh_projection_accuracy(
        "2026-27", _proj_payload(rows))
    for idx, pts in ((1, 10), (2, 20)):
        (games_dir / f"60{idx}.json").write_text(json.dumps({"players": [
            {"game_id": f"60{idx}", "player_id": idx,
             "player_name": f"P {idx}", "did_not_play": False,
             "min": 25, "pts": pts, "reb": 0, "ast": 0, "stl": 0,
             "blk": 0, "to": 0},
        ]}), encoding="utf-8")
    out = refresh.refresh_projection_accuracy("2026-27")
    entry = out["seasons"]["2026-27"]
    assert len(entry["bands"]) == 2
    assert {b["band"] for b in entry["bands"]} == {"10-20", "20-30"}
    assert len(entry["series"]) == 2
    assert [s["date"] for s in entry["series"]] == sorted(
        s["date"] for s in entry["series"])
    assert entry["naive"]["n"] == 2
    assert "generated_utc" in out


def test_projection_snapshot_is_immutable_json_and_csv(isolated):
    """The daily snapshot is written once per UTC day as JSON + CSV with
    the documented schema and freshness stamp; a later same-day run never
    rewrites it (no retro-fitting projections after games)."""
    payload = {
        "_generated_utc": "2026-12-27T01:00:00Z",
        "source": "local",
        "season": "2026-27",
        "window_days": 21,
        "model": "proj_model.txt",
        "model_version": "sha256:abc123",
        "weights": {"pts": 1.0, "ast": 2.0},
        "projections": [{
            "game_id": 4019, "date": "2026-12-28T01:00Z",
            "season": "2026-27", "player_id": 11,
            "player_name": "P One", "team_id": 4, "opponent_id": 2,
            "is_home": True, "position": "G",
            "projected_points": 32.5, "naive_points": 30.0,
        }],
    }
    first = refresh.write_projection_snapshot(payload, "nba")
    assert first["schema_version"] == refresh.PROJECTIONS_SCHEMA_VERSION
    assert first["freshness"]["generated_utc"] == "2026-12-27T01:00:00Z"
    assert first["freshness"]["projection_count"] == 1
    assert first["projections"][0]["game_date"] == "2026-12-28"

    out_dir = Path(isolated["data"]) / "projections" / "nba"
    json_path = out_dir / "2026-12-27.json"
    csv_path = out_dir / "2026-12-27.csv"
    assert json_path.exists() and csv_path.exists()

    # Second write same day with different numbers: immutable, ignored.
    changed = json.loads(json.dumps(payload))
    changed["projections"][0]["projected_points"] = 999.0
    assert refresh.write_projection_snapshot(changed, "nba") == {}
    saved = json.loads(json_path.read_text(encoding="utf-8"))
    assert saved["projections"][0]["projected_points"] == 32.5
    with open(csv_path, newline="", encoding="utf-8") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 1
    assert csv_rows[0]["league"] == "nba"
    assert csv_rows[0]["generated_utc"] == "2026-12-27T01:00:00Z"
    assert csv_rows[0]["model_version"] == "sha256:abc123"


def test_projection_buckets_cover_the_whole_window():
    """Every day from 0 to 21 maps to exactly one bucket, and anything
    outside that window maps to none (so it is never silently filed under
    the nearest bucket)."""
    labels = [refresh._projection_bucket(d) for d in range(22)]
    assert all(label is not None for label in labels)
    assert labels[0] == "Same day"
    assert labels[21] == "15-21 days out"
    assert refresh._projection_bucket(22) is None
    assert refresh._projection_bucket(-1) is None
