"""Deterministic tests for award-race math and aggregation semantics --
qualifiers, multipliers, boundary conditions, and the payload envelope.
No network, no pandas: pure stdlib, fixture games under tmp_path.
"""

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import awards  # noqa: E402
import leagues  # noqa: E402


def _player(pid, name="Player", team="BOS", gp=10, starts=0, **stats):
    """A minimal aggregate_players()-shaped entry for the race functions."""
    entry = {
        "player_id": pid, "player_name": name, "team_abbrev": team,
        "gp": gp, "starts": starts, "minutes": gp * 30,
        "pts": 0, "reb": 0, "ast": 0, "stl": 0, "blk": 0, "to": 0,
    }
    entry.update(stats)
    return entry


def _box(pid, name, team, starter=False, dnp=False, minutes=30, pts=0,
         reb=0, ast=0, stl=0, blk=0, to=0, **extra):
    """A stored box-score player row (the shape snapshot.py writes); `extra`
    carries shooting splits (fgm/fga/fg3m/...) when a test needs them."""
    row = {
        "player_id": pid, "player_name": name, "team_abbrev": team,
        "starter": starter, "did_not_play": dnp, "min": minutes,
        "pts": pts, "reb": reb, "ast": ast, "stl": stl, "blk": blk, "to": to,
    }
    row.update(extra)
    return row


def _write_games(tmp_path, season, games):
    """games: {game_id: [player rows]} -> data/raw-shaped JSON files."""
    gdir = tmp_path / season / "games"
    gdir.mkdir(parents=True, exist_ok=True)
    for gid, rows in games.items():
        (gdir / f"{gid}.json").write_text(
            json.dumps({"players": rows}), encoding="utf-8"
        )


def _write_schedule(tmp_path, season, rows):
    """rows: [(status, home, away, home_score, away_score), ...]."""
    sdir = tmp_path / season
    sdir.mkdir(parents=True, exist_ok=True)
    fields = ["game_id", "date", "status", "home_abbrev", "away_abbrev",
              "home_score", "away_score"]
    with open(sdir / "schedule.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for i, (status, home, away, hs, as_) in enumerate(rows, start=1):
            writer.writerow({
                "game_id": 1000 + i, "date": "2026-01-01", "status": status,
                "home_abbrev": home, "away_abbrev": away,
                "home_score": hs, "away_score": as_,
            })


def test_previous_season_century_wrap():
    assert awards.previous_season("2025-26") == "2024-25"
    # The two-digit suffix must roll 00 -> the previous century, not 25-26.
    assert awards.previous_season("2000-01") == "1999-00"
    # The WNBA's single-year labels subtract a plain year.
    assert awards.previous_season("2026", "wnba") == "2025"
    assert awards.previous_season("2001", "wnba") == "2000"


def test_goat_formula_per_league_prints_every_weight():
    """Each league's formula text must print every component weight and every
    honour-point weight it actually computes with, name its league, and keep
    the NBA's string byte-identical to the original constant."""
    assert awards.goat_formula("nba") == awards.GOAT_FORMULA
    for league in ("nba", "wnba"):
        formula = awards.goat_formula(league)
        for w in awards.GOAT_WEIGHTS.values():
            assert f"{w:.0%}" in formula
        for stat, w in awards.GOAT_PRODUCTION_WEIGHTS.items():
            assert f"{awards.GOAT_PROD_LABELS[stat]} {w:.0%}" in formula
        weights = awards.honours_weights(league)
        labels = awards.honour_labels(league)
        for name, w in weights.items():
            assert f"{labels[name]} ×{w:g}" in formula
        assert f"official {leagues.display(league)} honours" in formula
        assert "rescaled" in formula
        assert f"≥{awards.GOAT_MIN_CAREER_GP} career games" in formula
        # The window start shown on screen is that league's first season.
        assert leagues.first_season(league) in formula
        # One label per weight, no orphan keys.
        assert set(labels) == set(weights)
    # The WNBA text carries the WNBA table, not the NBA's award names.
    wnba = awards.goat_formula("wnba")
    assert "All-WNBA 1st" in wnba and "All-NBA 1st" not in wnba
    assert "Sixth Player" not in wnba  # short label used instead
    assert "6MOY ×1.5" in wnba
    assert len(awards.honours_weights("wnba")) == 15


def test_min_games_tracks_the_season_before_it_hits_the_old_floor():
    """Early season the bar tracks the season itself (half the busiest
    team's games, rounded up, floored at 1 -- the live tracker's rule):
    a rigid 8-game floor hid real leaders (Luka at 7 GP, 38.5 PPG in
    early Nov 2026 while Maxey topped the tile with 8). From 16 team
    games the ORIGINAL formula takes over, byte-identical for every
    completed season."""
    assert awards.min_games_for(0) == 1
    assert awards.min_games_for(1) == 1    # opening night
    assert awards.min_games_for(4) == 2
    assert awards.min_games_for(10) == 5   # the Nov-2026 window: 5, not 8
    assert awards.min_games_for(15) == 8   # ceil(7.5): meets the old floor
    assert awards.min_games_for(16) == 8   # int(0.5 * 16): old rule, unchanged
    # From here it's half the games any team played, as always.
    assert awards.min_games_for(82) == 41
    assert awards.min_games_for(100) == 50
    assert awards.min_games_for(73) == 36  # int() rounding, unchanged


def test_team_records_parses_float_scores_and_skips_non_final(tmp_path):
    _write_schedule(tmp_path, "2012-13", [
        ("STATUS_FINAL", "BOS", "NYK", "125.0", "110"),   # float-string score
        ("STATUS_SCHEDULED", "BOS", "NYK", "", ""),       # not final: skip
        ("STATUS_FINAL", "BOS", "NYK", "", "110"),        # scoreless: skip
    ])
    records = awards.team_records("2012-13", raw_dir=str(tmp_path))
    assert records["BOS"]["games"] == 1
    assert records["BOS"]["wins"] == 1
    assert records["BOS"]["win_pct"] == 1.0
    assert records["BOS"]["opp_pg"] == 110.0
    assert records["NYK"]["losses"] == 1
    assert awards.max_games_played(records) == 1


def test_mvp_multiplier_orders_equal_production():
    # Identical lines; only the team record differs -> win% multiplier decides.
    records = {
        "BOS": {"wins": 8, "losses": 2, "win_pct": 0.8, "opp_pg": 105.0,
                "games": 10},
        "DET": {"wins": 2, "losses": 8, "win_pct": 0.2, "opp_pg": 118.0,
                "games": 10},
    }
    winner = _player(1, "Alpha", "BOS", pts=200, reb=80, ast=60)
    loser = _player(2, "Beta", "DET", pts=200, reb=80, ast=60)
    # Below the qualifier: same production, must not appear at all.
    short = _player(3, "Gamma", "BOS", gp=9, pts=200, reb=80, ast=60)

    rows = awards.mvp_rows([loser, short, winner], records, min_gp=10)
    assert [r["player_name"] for r in rows] == ["Alpha", "Beta"]
    assert rows[0]["rank"] == 1 and rows[1]["rank"] == 2
    # Game Score = (200 + 0.7*60)/10 = 24.2 (the fixture records no
    # shooting/foul/oreb-dreb fields); multipliers 0.92 vs 0.68.
    assert rows[0]["score"] == 22.26
    assert rows[1]["score"] == 16.46


def test_gmsc_caption_prints_every_weight_verbatim():
    """The on-screen Game Score text is RENDERED from GMSC_WEIGHTS (the
    goat_formula rule): pin the exact string so a weight change can never
    ship without its caption following, and the race captions embed it."""
    expected = ("Game Score per game (pts + 0.4·fgm − 0.7·fga − 0.4·ftm + "
                "0.4·fta + 0.7·oreb + 0.3·dreb + stl + 0.7·blk + 0.7·ast − "
                "0.4·pf − to)")
    assert awards.gmsc_formula_text() == expected
    assert awards.gmsc_formula_text(per_36=True) == expected.replace(
        "per game", "per 36 minutes")
    assert expected in awards.RACE_FORMULAS["mvp"]
    assert expected in awards.RACE_FORMULAS["roy"]
    assert (awards.gmsc_formula_text(per_36=True)
            in awards.RACE_FORMULAS["mip"])


def test_mvp_gmsc_prices_efficiency_not_empty_volume():
    """Same points, rebounds and assists -- the player who needed MORE
    attempts and committed more fouls/turnovers to get them ranks lower:
    Game Score prices the whole box score, so empty volume can't win."""
    records = {"BOS": {"wins": 8, "losses": 2, "win_pct": 0.8,
                       "opp_pg": 105.0, "games": 10}}
    efficient = _player(1, "Efficient", "BOS", pts=200, oreb=10, dreb=70,
                        ast=60, fgm=80, fga=140, ftm=40, fta=45,
                        pf=20, to=15)
    volume = _player(2, "Volume", "BOS", pts=200, oreb=10, dreb=70,
                     ast=60, fgm=70, fga=190, ftm=50, fta=60,
                     pf=40, to=30)
    rows = awards.mvp_rows([volume, efficient], records, min_gp=10)
    assert [r["player_name"] for r in rows] == ["Efficient", "Volume"]
    # Same team -> same win% multiplier, so only the box score decides:
    # -0.7 per extra FGA, -0.4 per foul, -1 per turnover.
    assert (rows[0]["score"], rows[1]["score"]) == (16.84, 11.32)


def test_sixth_man_start_filter_boundary():
    # Exactly 40% starts is IN (<= the cap); 50% is out.
    bench = _player(1, "Sixth", "MIA", gp=10, starts=4, pts=200, ast=40,
                    reb=40)
    starterish = _player(2, "Starter", "MIA", gp=10, starts=5, pts=300)
    rows = awards.sixth_man_rows([bench, starterish], {}, min_gp=8)
    assert [r["player_name"] for r in rows] == ["Sixth"]
    assert rows[0]["start_pct"] == 0.4
    # score = (200 + 0.5*40 + 0.25*40)/10 = 230/10 = 23.0
    assert rows[0]["score"] == 23.0


def test_mip_needs_prev_season():
    p = _player(1, "Riser", "BOS", pts=300)
    # No collected prior-season games -> honest empty, never an invented winner.
    assert awards.mip_rows([p], [], min_gp=8, min_gp_prev=8) == []


def test_mip_per_36_ignores_a_minutes_bump():
    """MIP ranks per-36-MINUTES Game Score: rotation growth alone (same
    per-game totals over more minutes -> a worse per-minute rate) does
    NOT read as improvement, while a genuine per-minute leap does."""
    # Same scoring totals, 10 more minutes a night: the rate drops.
    grew = _player(1, "Minutes", gp=40, pts=800, minutes=1600)
    prev_grew = _player(1, "Minutes", gp=40, pts=800, minutes=1200)
    # Same minutes, 5 more points a night: the rate climbs.
    leaped = _player(2, "Leap", gp=40, pts=800, minutes=1200)
    prev_leaped = _player(2, "Leap", gp=40, pts=600, minutes=1200)
    rows = awards.mip_rows([grew, leaped], [prev_grew, prev_leaped],
                           min_gp=10, min_gp_prev=10)
    assert [r["player_name"] for r in rows] == ["Leap", "Minutes"]
    assert rows[1]["score"] == -6.0       # more minutes, same output = worse
    assert rows[0]["score"] == 6.0
    # No recorded minutes in either season: skipped, never compared at an
    # invented rate (an honest absent row beats an invented number).
    assert awards.mip_rows([_player(3, "No Min", gp=40, pts=800,
                                    minutes=0)],
                           [_player(3, "No Min", gp=40, pts=600)],
                           min_gp=10, min_gp_prev=10) == []


def test_leader_rows_qualification_and_rank_cap():
    # 12 qualifiers + 1 short-season player; RACE_SIZE caps at 10.
    players = [_player(i, f"P{i}", "BOS", gp=10, pts=10 * i, minutes=300)
               for i in range(1, 13)]
    players.append(_player(99, "Short", "BOS", gp=7, pts=5000))

    out = awards.leader_rows(players, min_gp=10)
    assert set(out) == set(awards.STAT_CATEGORIES)
    pts_rows = out["pts"]
    assert len(pts_rows) == awards.RACE_SIZE
    assert [r["rank"] for r in pts_rows] == list(range(1, awards.RACE_SIZE + 1))
    assert 99 not in [r["player_id"] for r in pts_rows]
    # Highest per-game rate first: P12 has pts 120 / 10 gp = 12.0.
    assert pts_rows[0]["player_id"] == 12
    assert pts_rows[0]["per_game"] == 12.0
    # The tooltip's full stat line needs minutes per game too.
    assert pts_rows[0]["mpg"] == 30.0
    assert pts_rows[0]["total"] == 120


def test_build_payload_empty_without_games(tmp_path):
    # A season with no collected box scores -> {} (caller keeps old file).
    assert awards.build_payload("2099-00", raw_dir=str(tmp_path)) == {}


def test_efficiency_splits_and_none_guards():
    # 10-20 FG, 4-10 3P, 6-7 FT, 30 pts:
    # eFG = (10 + 0.5*4)/20 = 60%, TS = 30 / (2*(20 + 0.44*7)) = 65%.
    eff = awards.efficiency({"pts": 30, "fgm": 10, "fga": 20, "fg3m": 4,
                             "fg3a": 10, "ftm": 6, "fta": 7})
    assert eff == {"fgp": 50.0, "fg3p": 40.0, "ftp": 85.7, "efg": 60.0,
                   "ts": 65.0}
    # No attempts at all -> None everywhere, never an invented 0.0/100.0.
    assert set(awards.efficiency({}).values()) == {None}


def test_aggregate_players_sums_shooting_splits(tmp_path):
    _write_games(tmp_path, "2018-19", {
        1: [_box(1, "Shooter", "BOS", minutes=36, pts=30, fgm=11, fga=20,
                 fg3m=4, fg3a=10, ftm=4, fta=5, oreb=1, dreb=4)],
        2: [_box(1, "Shooter", "BOS", minutes=34, pts=20, fgm=8, fga=18,
                 fg3m=2, fg3a=8, ftm=2, fta=2, oreb=0, dreb=5)],
    })
    players = {p["player_id"]: p for p in
               awards.aggregate_players("2018-19", raw_dir=str(tmp_path))}
    p = players[1]
    assert p["gp"] == 2 and p["minutes"] == 70
    assert (p["fgm"], p["fga"]) == (19, 38)
    assert (p["fg3m"], p["fg3a"]) == (6, 18)
    assert (p["ftm"], p["fta"]) == (6, 7)
    assert (p["oreb"], p["dreb"]) == (1, 9)


def test_aggregate_players_skips_corrupt_box_score(tmp_path, capsys):
    """One truncated or wrong-shaped game file must not kill the awards
    build forever: it is skipped with a warning and the next snapshot run
    re-fetches it (pending_box_scores treats unreadable files as pending)."""
    _write_games(tmp_path, "2018-19", {
        1: [_box(1, "Star", "BOS", pts=25)],
    })
    gdir = tmp_path / "2018-19" / "games"
    (gdir / "2.json").write_text('{"players": [{"player_id": 3, ',
                                 encoding="utf-8")  # truncated JSON
    (gdir / "3.json").write_text('[1, 2]', encoding="utf-8")  # wrong shape

    players = awards.aggregate_players("2018-19", raw_dir=str(tmp_path))

    assert [(p["player_id"], p["gp"]) for p in players] == [(1, 1)]
    assert "skipped 2 unreadable box score" in capsys.readouterr().out


def _write_dated_games(tmp_path, season, games):
    """{game_id: (date, [player rows])} -> raw-shaped box scores carrying
    the date hot_form needs to order the rolling window (the plain
    _write_games fixture omits it)."""
    gdir = tmp_path / season / "games"
    gdir.mkdir(parents=True, exist_ok=True)
    for gid, (date, rows) in games.items():
        for row in rows:
            row.setdefault("date", date)
        (gdir / f"{gid}.json").write_text(
            json.dumps({"players": rows}), encoding="utf-8"
        )


def test_hot_form_rolls_last_window_against_season_mean(tmp_path):
    """The who's-hot board prices a player's RECENT Game Score against his
    OWN season mean: the window is his last HOTFORM_WINDOW games in date
    order, delta = window - season, sorted hottest first. A hot stretch
    must move the delta positive and a cold one negative -- the comparison
    is always against himself, never a league-wide ranking."""
    games = {}
    for n in range(12):
        # Only pts is nonzero, so Game Score == pts exactly.
        hot_pts = 10 if n < 2 else 30     # cold early, hot late
        cold_pts = 30 if n < 10 else 10   # hot early, cold late
        games[100 + n] = (
            f"2018-10-{1 + n:02d}T00:00Z",
            [_box(1, "Hot", "BOS", pts=hot_pts),
             _box(2, "Cold", "CLE", pts=cold_pts)],
        )
    _write_dated_games(tmp_path, "2018-19", games)

    rows = awards.hot_form("2018-19", raw_dir=str(tmp_path))

    assert [r["player_name"] for r in rows] == ["Hot", "Cold"]
    hot, cold = rows
    # Window = last 10 of 12 games: Hot's last 10 are all 30.
    assert (hot["gp"], hot["window"]) == (12, 10)
    assert hot["window_gmsc"] == 30.0
    assert hot["season_gmsc"] == round(320 / 12, 2)   # 26.67
    assert hot["delta"] == round(30 - 320 / 12, 2)    # +3.33
    assert hot["team_abbrev"] == "BOS"
    # Cold's window holds 8x30 + 2x10 = 26.0, below his own 26.67 norm.
    assert cold["window_gmsc"] == 26.0
    assert cold["season_gmsc"] == round(320 / 12, 2)
    assert cold["delta"] == round(26.0 - 320 / 12, 2)  # -0.67
    assert cold["team_abbrev"] == "CLE"


def test_hot_form_enforces_sample_floor_and_ignores_dnp(tmp_path):
    """Nobody under HOTFORM_MIN_GP COUNTED games is published -- a two-game
    burst must not top the board -- did-not-play games don't count toward
    that floor, and a season with no qualifying player yields an empty
    board rather than an invented ranking."""
    games = {}
    # Short: 4 games played (< 5) -> excluded.
    for n in range(4):
        games[200 + n] = (f"2018-11-{1 + n:02d}T00:00Z",
                          [_box(3, "Short", "NYK", pts=40)])
    # Dnp-padded: 6 games on disk but only 4 counted (2 DNP) -> excluded.
    for n in range(6):
        games[210 + n] = (
            f"2018-12-{1 + n:02d}T00:00Z",
            [_box(4, "DnpPadded", "MIA", pts=40, dnp=(n >= 4))],
        )
    # Just over the floor: 5 counted games -> published.
    for n in range(5):
        games[220 + n] = (f"2019-01-{1 + n:02d}T00:00Z",
                          [_box(5, "Qualified", "LAL", pts=20)])
    _write_dated_games(tmp_path, "2018-19", games)

    rows = awards.hot_form("2018-19", raw_dir=str(tmp_path))

    assert [r["player_name"] for r in rows] == ["Qualified"]
    assert rows[0]["gp"] == 5 and rows[0]["window"] == 5


def test_hot_form_empty_and_corrupt_box_scores(tmp_path, capsys):
    """No collected games -> no rows (the dashboard renders the honest
    'nobody qualifies' caption). One truncated or wrong-shaped file is
    skipped with a warning, never fatal -- same survival rule as the
    awards build, since hot_form reads the same files."""
    assert awards.hot_form("2099-00", raw_dir=str(tmp_path)) == []

    _write_dated_games(tmp_path, "2018-19", {
        10 + n: (f"2018-10-{1 + n:02d}T00:00Z",
                 [_box(1, "Star", "BOS", pts=25)])
        for n in range(5)
    })
    gdir = tmp_path / "2018-19" / "games"
    (gdir / "2.json").write_text('{"players": [{"player_id": 3, ',
                                 encoding="utf-8")  # truncated JSON
    (gdir / "3.json").write_text('[1, 2]', encoding="utf-8")  # wrong shape

    rows = awards.hot_form("2018-19", raw_dir=str(tmp_path))

    # The one good player's five identical games still publish.
    assert [(r["player_name"], r["gp"]) for r in rows] == [("Star", 5)]
    assert "skipped 2 unreadable box score" in capsys.readouterr().out


def test_leader_rows_carry_shooting_splits_and_3pm_board():
    players = [_player(1, "Sniper", "BOS", gp=10, pts=100, fgm=40, fga=80,
                       fg3m=20, fg3a=50, minutes=300),
               _player(2, "Driver", "CLE", gp=10, pts=120, fgm=50, fga=90,
                       fg3m=0, fg3a=0, minutes=300)]
    out = awards.leader_rows(players, min_gp=8)
    # 3PM joins the season boards; totals rank, 0-for-0 shows no fake 3P%.
    assert "fg3m" in out
    assert out["fg3m"][0]["player_name"] == "Sniper"
    assert out["fg3m"][0]["per_game"] == 2.0
    row = out["pts"][0]
    assert (row["fgm"], row["fga"]) == (50, 90)
    assert row["fgp"] is not None
    sniper = next(r for r in out["fg3m"] if r["player_name"] == "Sniper")
    assert sniper["fg3p"] == 40.0


def test_alltime_players_merges_seasons_and_tracks_peak(tmp_path):
    _write_games(tmp_path, "2016-17", {
        1: [_box(1, "Ace", "BOS", minutes=30, pts=20, fgm=8, fga=16)],
        2: [_box(9, "Ghost", "BOS", dnp=True)],
    })
    _write_games(tmp_path, "2017-18", {
        1: [_box(1, "Ace", "CLE", minutes=32, pts=30, fgm=11, fga=20)],
    })
    merged = {p["player_id"]: p
              for p in awards.alltime_players(raw_dir=str(tmp_path))}
    ace = merged[1]
    assert ace["seasons"] == 2 and ace["gp"] == 2
    assert ace["pts"] == 50
    assert (ace["fgm"], ace["fga"]) == (19, 36)
    assert ace["team_abbrev"] == "CLE"        # latest season wins
    assert ace["peak_impact"] == 30.0         # best season's impact/pg
    assert 9 not in merged                    # DNP-only rows never aggregate


def test_alltime_rows_boards_and_qualifiers():
    players = [
        _player(1, "Volume", "BOS", gp=82, pts=2000, fgm=700, fga=1500,
                fg3m=100, fg3a=300, ftm=500, fta=600),
        _player(2, "Efficient", "CLE", gp=82, pts=1600, fgm=640, fga=1100,
                fg3m=150, fg3a=350, ftm=170, fta=200),
        _player(3, "Tiny", "NYK", gp=40, pts=800),        # < 41 career GP
        _player(4, "OneGame", "MIA", gp=41, pts=200, fgm=5, fga=6),
    ]
    boards = awards.alltime_rows(players)
    assert set(boards) == set(awards.ALLTIME_CATEGORIES)
    # Counting boards rank by career TOTAL behind the GP floor (OneGame
    # clears 41 GP, so his tiny total legitimately lands third).
    pts_names = [r["player_name"] for r in boards["pts"]]
    assert pts_names == ["Volume", "Efficient", "OneGame"]
    assert boards["pts"][0]["pts"] == 2000
    # FG%: Efficient (58.2%) over Volume (46.7%); OneGame fails the
    # >=5 FGA/g floor; Tiny already failed the career GP floor.
    fgp_names = [r["player_name"] for r in boards["fgp"]]
    assert fgp_names == ["Efficient", "Volume"]
    # Every row carries the full parameter set for the dashboard table.
    row = boards["pts"][0]
    for field in ("oreb", "dreb", "to", "ftm", "fta", "minutes", "efg", "ts",
                  "plus_minus"):
        assert field in row
    # Window-only stat: the fixtures never played a collected game, so the
    # column is None -- NOT a fabricated zero the board could rank by.
    assert row["plus_minus"] is None
    assert boards["plus_minus"] == []
    # With a real collected total the board ranks it; careers without one
    # stay off it entirely (same alltime_rows call, one player covered).
    covered = players + [_player(5, "Window", "GSW", gp=82, pts=1000,
                                 plus_minus=150)]
    pm_board = awards.alltime_rows(covered)["plus_minus"]
    assert [r["player_name"] for r in pm_board] == ["Window"]
    assert pm_board[0]["plus_minus"] == 150


def test_goat_rows_formula_titles_and_career_gate():
    players = [
        _player(1, "King", "CLE", gp=164, pts=4000, reb=1600, ast=1600,
                stl=300, blk=100, fg3m=300, peak_impact=35.0),
        _player(2, "Role", "BOS", gp=82, pts=1000, reb=400, ast=400,
                stl=80, blk=20, fg3m=60, peak_impact=15.0),
        _player(3, "Short", "MIA", gp=81, pts=3000),      # < 82 career GP
    ]
    # Official ESPN award names -> wins (history.py's shape).
    honours = {
        1: {"MVP": 4, "Finals MVP": 3, "All-NBA 1st Team": 8},
        2: {"All-Defensive 2nd Team": 3, "All-Rookie 1st Team": 1},
    }
    rows = awards.goat_rows(players, honours)
    assert [r["player_name"] for r in rows] == ["King", "Role"]
    king, role = rows
    # Honour points: King = 4×6 + 3×5 + 8×3 = 63.0,
    # Role = 3×1.5 + 1×0.5 = 5.0; unweighted names contribute nothing.
    assert king["honour_points"] == 63.0
    assert king["honours_total"] == 15
    assert role["honour_points"] == 5.0
    assert king["honours"] == honours[1]
    # The headline score IS the captioned weighted mix (0-100 components);
    # these fixtures have unknown title counts, so the championships
    # component drops and the other three rescale over what's available.
    weights = awards.GOAT_WEIGHTS
    for r in rows:
        expected = (weights["production"] * r["production"]
                    + weights["honours"] * r["honours_score"]
                    + weights["peak"] * r["peak_score"]) / (
            weights["production"] + weights["honours"] + weights["peak"])
        assert abs(r["score"] - round(expected, 1)) <= 0.15
    # Production is normalized against the pool's best: King leads every
    # counted category -> 100.0.
    assert king["production"] == 100.0
    # Below the career gate: never appears, however good the stats.
    assert all(r["player_name"] != "Short" for r in rows)
    # The formula string shown on screen is the committed one.
    assert awards.GOAT_FORMULA.count("+") >= 2
    assert f"{awards.GOAT_MIN_CAREER_GP}" in awards.GOAT_FORMULA


def test_goat_formula_prints_every_weight_verbatim():
    """GOAT_FORMULA must contain each component weight and each of the 20
    honour-point weights, so an on-screen reader can audit the whole math
    without opening the source."""
    formula = awards.GOAT_FORMULA
    for w in awards.GOAT_WEIGHTS.values():
        assert f"{w:.0%}" in formula
    for stat, w in awards.GOAT_PRODUCTION_WEIGHTS.items():
        assert f"{awards.GOAT_PROD_LABELS[stat]} {w:.0%}" in formula
    for name, w in awards.GOAT_HONOURS_WEIGHTS.items():
        assert f"{awards.GOAT_HONOUR_LABELS[name]} ×{w:g}" in formula
    assert len(awards.GOAT_HONOURS_WEIGHTS) == 20
    assert "rescaled" in formula
    assert f"≥{awards.GOAT_MIN_CAREER_GP} career games" in formula
    # Production weights are shares of one component: they must sum to 100%
    # or the printed percentages would not describe the math.
    assert abs(sum(awards.GOAT_PRODUCTION_WEIGHTS.values()) - 1.0) < 1e-9
    # The window-only nature of +/- and its zero floor are on screen too.
    assert "collected box scores" in formula
    assert "negative credit" in formula


def test_goat_rows_plus_minus_is_weighted_floored_and_gapped():
    """+/- is a weighted production stat with two honest rules: a positive
    career total earns credit against the pool's best, a negative one
    floors at zero (never negative credit), and a career with no collected
    box-score game drops the stat -- named in data_gaps -- instead of
    being scored a zero it never earned."""
    star = _player(1, "Star", "BOS", gp=164, pts=4000, reb=1000, ast=1000,
                   plus_minus=800)
    sink = _player(2, "Sink", "DET", gp=164, pts=4000, reb=1000, ast=1000,
                   plus_minus=-400)
    outsider = _player(3, "Outsider", "MIA", gp=164, pts=4000, reb=1000,
                       ast=1000)
    rows = {r["player_name"]: r for r in awards.goat_rows(
        [star, sink, outsider])}
    # Identical PTS/REB/AST, only the window +/- differs.
    w = awards.GOAT_PRODUCTION_WEIGHTS
    assert rows["Star"]["production"] == 100.0
    # Sink's negative career floors at 0 on that stat: the other kept
    # weights (.35+.15+.15) over his kept total (.75) decide his score.
    expected_sink = 100.0 * (w["pts"] + w["reb"] + w["ast"]) / (
        w["pts"] + w["reb"] + w["ast"] + w["plus_minus"])
    assert abs(rows["Sink"]["production"] - expected_sink) <= 0.15
    assert rows["Sink"]["production"] < rows["Star"]["production"]
    # The outsider's gap drops + rescales over what he has: no punishment
    # for careers this repo's window never covered.
    assert rows["Outsider"]["production"] == rows["Star"]["production"]
    assert "plus_minus" in rows["Outsider"]["data_gaps"]
    assert "plus_minus" not in rows["Star"]["data_gaps"]
    # A real negative total is data, not a gap -- it floors, it doesn't hide.
    assert "plus_minus" not in rows["Sink"]["data_gaps"]
    assert rows["Star"]["plus_minus"] == 800
    assert rows["Sink"]["plus_minus"] == -400
    assert rows["Outsider"]["plus_minus"] is None


def test_goat_rows_drop_untrusted_components_and_rescale():
    """A player with impossible-zero REB (Wilt's ESPN line) has that stat
    dropped and the remaining production weights rescaled; missing peak or
    honours input drops that component and rescales GOAT_WEIGHTS."""
    players = [
        _player(1, "King", "CLE", gp=164, pts=4000, reb=1600, ast=1600,
                stl=300, blk=100, fg3m=300, peak_impact=35.0),
        _player(4, "Broken", "LAL", gp=1045, pts=31419, reb=0, ast=4643,
                peak_impact=30.0),
    ]
    honours = {1: {"MVP": 4}, 4: {"MVP": 2}}
    rows = {r["player_name"]: r for r in awards.goat_rows(players, honours)}
    broken = rows["Broken"]
    assert "reb" in broken["data_gaps"]
    # Production rescaled over PTS/AST/STL/BLK/3PM only -- the gap is
    # disclosed, not silently counted as zero.
    assert broken["production"] > 0
    # No honours input at all -> the component is dropped for everyone.
    rows2 = awards.goat_rows(players, None)
    for r in rows2:
        assert "honours" in r["data_gaps"]
        assert r["honours_score"] is None
        expected = (awards.GOAT_WEIGHTS["production"] * r["production"]
                    + awards.GOAT_WEIGHTS["peak"] * r["peak_score"]) / (
            awards.GOAT_WEIGHTS["production"] + awards.GOAT_WEIGHTS["peak"])
        assert abs(r["score"] - round(expected, 1)) <= 0.15
    # No peak (untrusted rows, no collected season) -> peak dropped.
    players[0]["peak_impact"] = 0
    players[1]["peak_impact"] = 0
    rows3 = awards.goat_rows(players, honours)
    for r in rows3:
        assert "peak" in r["data_gaps"]
        assert r["peak_score"] is None
        expected = (awards.GOAT_WEIGHTS["production"] * r["production"]
                    + awards.GOAT_WEIGHTS["honours"] * r["honours_score"]) / (
            awards.GOAT_WEIGHTS["production"] + awards.GOAT_WEIGHTS["honours"])
        assert abs(r["score"] - round(expected, 1)) <= 0.15


def test_goat_rows_score_championships_bounded():
    """Titles are their own GOAT component: normalized against the most
    titles among qualified players, a ringless player scores 0 there (a
    fact, not a gap), and an unknown count drops the component and
    rescales instead of punishing the player."""
    players = [
        _player(1, "Crowned", gp=982, pts=28000, reb=7000, ast=7000,
                stl=1800, blk=600, fg3m=2500, fg3a=6000, peak_impact=40.0,
                championships=6),
        _player(2, "Ringless", gp=900, pts=26000, reb=6500, ast=6500,
                stl=1700, blk=500, fg3m=2000, fg3a=5500, peak_impact=38.0,
                championships=0),
        _player(3, "Unknown", gp=870, pts=25000, reb=6400, ast=6400,
                stl=1650, blk=480, fg3m=1900, fg3a=5200, peak_impact=37.0),
    ]
    honours = {1: {"MVP": 2}, 2: {"MVP": 1}, 3: {"MVP": 1}}
    rows = {r["player_name"]: r for r in awards.goat_rows(players, honours)}
    crowned, ringless = rows["Crowned"], rows["Ringless"]
    unknown = rows["Unknown"]
    assert crowned["championships_score"] == 100.0  # most titles in pool
    assert ringless["championships_score"] == 0.0
    assert "championships" not in ringless["data_gaps"]
    assert unknown["championships_score"] is None
    assert "championships" in unknown["data_gaps"]
    weights = awards.GOAT_WEIGHTS
    expected = (weights["production"] * unknown["production"]
                + weights["honours"] * unknown["honours_score"]
                + weights["peak"] * unknown["peak_score"]) / (
        weights["production"] + weights["honours"] + weights["peak"])
    assert abs(unknown["score"] - round(expected, 1)) <= 0.15
    assert crowned["score"] > ringless["score"]


def test_goat_rows_production_blends_rates_and_drops_untracked_era():
    """Production is a 50/50 blend of career total and per-game rate (hand-
    computed below), and stats a career never had (pre-1974 STL/BLK,
    never-attempted 3PM) drop from his blend with the rest rescaled --
    they are era facts, not zeros to score."""
    longevity = _player(1, "Longevity", gp=1200, pts=24000, reb=6000,
                        ast=6000, stl=0, blk=0, fg3m=0, fg3a=0,
                        peak_impact=30.0, championships=1)
    sharp = _player(2, "Sharp", gp=600, pts=18000, reb=4500, ast=4500,
                    stl=600, blk=600, fg3m=900, fg3a=2100,
                    peak_impact=34.0, championships=1)
    honours = {1: {"MVP": 1}, 2: {"MVP": 1}}
    rows = {r["player_name"]: r for r in awards.goat_rows(
        [longevity, sharp], honours)}
    old = rows["Longevity"]
    # untracked-era drops are disclosed on the row -- and so is the
    # window-only +/- the fixtures never earned (no collected game).
    assert {"stl", "blk", "fg3m"} <= set(old["data_gaps"])
    assert "plus_minus" in old["data_gaps"]
    # Hand-computed blend: kept = PTS/REB/AST (.35/.15/.15 of the
    # component; +/- dropped as a gap, stl/blk/3pm untracked-era).
    # Pool maxes: totals 24000/6000/6000, rates 20/5/5 vs
    # Sharp's 30/7.5/7.5. Every kept share = .5*1 + .5*(2/3) = .8333.
    expected = 100.0 * (0.35 + 0.15 + 0.15) * (0.5 + 0.5 * (20 / 30)) / 0.65
    assert abs(old["production"] - expected) <= 0.15
    # a shorter, higher-rate career earns more per game than totals give
    # Longevity: rate credit is real, not an afterthought
    assert rows["Sharp"]["production"] > 0


def test_build_career_window_and_honest_empties(tmp_path):
    for season, scorer in (("2016-17", 20), ("2017-18", 30)):
        _write_games(tmp_path, season, {
            1: [_box(1, "Ace", "BOS", minutes=30, pts=scorer,
                     fgm=8, fga=16)],
        })
    season_payloads = [awards.build_payload(s, raw_dir=str(tmp_path))
                       for s in ("2017-18", "2016-17")]
    career = awards.build_career(season_payloads, raw_dir=str(tmp_path))
    assert career["window"] == {"first": "2016-17", "last": "2017-18",
                                "seasons": 2, "players": 1}
    assert set(career["alltime"]["leaders"]) == set(awards.ALLTIME_CATEGORIES)
    assert career["goat"]["formula"] == awards.GOAT_FORMULA
    # 2 career games: below the 41-GP boards and the 82-GP ladder ->
    # honest empties, never an invented king.
    assert all(rows == []
               for rows in career["alltime"]["leaders"].values())
    assert career["goat"]["rows"] == []
    # No season payloads at all -> {} (caller keeps the previous file).
    assert awards.build_career([], raw_dir=str(tmp_path)) == {}
    # With history meta, the goat source caption says where championship
    # counts come from: indexed champion seasons plus the official-record
    # fallback's career count; legacy meta keeps the indexed-only sentence.
    hist = {"meta": {"champion_years": 57, "official_champions": 33}}
    src = awards.build_career(season_payloads, raw_dir=str(tmp_path),
                              history=hist)["goat"]["source"]
    assert "57 champion seasons indexed" in src
    assert ("33 careers counted from the verified official record "
            "where ESPN's index can't reach") in src
    legacy = awards.build_career(season_payloads, raw_dir=str(tmp_path),
                                 history={"meta": {"champion_years": 57}})
    assert "official record" not in legacy["goat"]["source"]


def test_build_career_prose_ignores_the_history_stamp(tmp_path):
    """The history stamp never rides along in the source prose: two builds
    at different times produce byte-identical captions, so an unchanged
    career file compares equal once freshness stamps are stripped
    (refresh_dashboard_fallbacks' contract) and the collector never commits
    timestamp-only churn."""
    for season, scorer in (("2016-17", 20), ("2017-18", 30)):
        _write_games(tmp_path, season, {
            1: [_box(1, "Ace", "BOS", minutes=30, pts=scorer,
                     fgm=8, fga=16)],
        })
    season_payloads = [awards.build_payload(s, raw_dir=str(tmp_path))
                       for s in ("2017-18", "2016-17")]

    def _prose(stamp):
        career = awards.build_career(
            season_payloads, raw_dir=str(tmp_path),
            history={"meta": {"champion_years": 57}, "stamp": stamp})
        return (career["alltime"]["source"], career["goat"]["source"],
                career["career_note"])

    early = _prose("2026-10-01T00:00:00Z")
    late = _prose("2026-12-31T23:59:59Z")
    assert early == late, "prose changed with the build timestamp"
    assert not any("as of" in text or "2026-10-01" in text for text in early)


def test_build_payload_envelope(tmp_path):
    """End-to-end over a synthetic 8-game season: DNP skip, traded majority,
    a 4-4 traded tie resolved to the first sorted game, starter counts, the
    qualifier floor, and an honest empty MIP (no prior season collected)."""
    games = {}
    for i in range(1, 9):
        rows = [
            _box(1, "Star", "BOS", starter=(i <= 4), minutes=30, pts=30,
                 reb=8, ast=6, stl=1, blk=1),
            _box(2, "Bench", "BOS", minutes=25, pts=20, reb=5, ast=4,
                 stl=1, blk=0),
            # Majority: AAA x3 then BBB x5 -> BBB.
            _box(4, "Traded", "AAA" if i <= 3 else "BBB", minutes=20, pts=10,
                 reb=4, ast=3, stl=1, blk=1),
            # 4-4 tie -> first sorted game (1.json) says AAA.
            _box(5, "Tie", "AAA" if i % 2 == 1 else "BBB", minutes=20, pts=12,
                 reb=4, ast=3, stl=2, blk=0),
            # DNP rows never count: only game 8 gives him gp=1.
            _box(3, "DNP Guy", "NYK", dnp=(i <= 7),
                 minutes=10, pts=5, reb=1, ast=1),
        ]
        games[i] = rows
    _write_games(tmp_path, "2012-13", games)
    _write_schedule(tmp_path, "2012-13", [
        ("STATUS_FINAL", "BOS", "NYK", "110.0", "100.0") for _ in range(8)
    ])

    players = {p["player_id"]: p
               for p in awards.aggregate_players("2012-13", raw_dir=str(tmp_path))}
    assert players[1]["gp"] == 8 and players[1]["starts"] == 4
    assert players[3]["gp"] == 1                      # 7 DNPs skipped
    assert players[4]["team_abbrev"] == "BBB"         # 5 > 3 majority
    assert players[5]["team_abbrev"] == "AAA"         # 4-4 tie -> first game

    payload = awards.build_payload("2012-13", raw_dir=str(tmp_path))
    assert payload["season"] == "2012-13"
    assert payload["prev_season"] is None             # 2011-12 not collected
    assert payload["min_games"] == 4                  # ceil(8/2): the
    # season's own bar (an 8-game season tracks itself, no rigid floor)
    assert payload["races"]["mip"] == []              # needs the prior season

    mvp = payload["races"]["mvp"]
    assert [r["player_name"] for r in mvp] == ["Star", "Bench", "Tie",
                                               "Traded"]
    assert mvp[0]["score"] == 35.9     # Game Score (240 + 0.7*48 + 8 + 0.7*8)/8 * 1.0
    assert mvp[0]["wins"] == 8                        # BOS swept the fixture
    # DNP guy cleared only 1 game: below the qualifier, in no race.
    assert all(r["player_id"] != 3 for rows in payload["races"].values()
               for r in rows)

    sixth = payload["races"]["sixth_man"]
    # Star started 50% of his games -> out; the three never-started are in.
    assert [r["player_name"] for r in sixth] == ["Bench", "Tie", "Traded"]

    assert len(payload["races"]["dpoy"]) == 4

    pts = payload["leaders"]["pts"]
    assert pts[0]["player_name"] == "Star"
    assert pts[0]["per_game"] == 30.0
    assert pts[0]["mpg"] == 30.0
    assert len(pts) == 4                             # DNP guy excluded


def test_build_payload_mip_baseline_from_committed_aggregates(tmp_path):
    """The daily CI checkout collects the CURRENT season only, so the prior
    season's box scores are unreadable there -- without a fallback MIP sat
    empty all year while the race existed. A committed snapshot of that
    (completed) season -- the same sums over the same box scores -- feeds
    the race instead, and the build republishes its OWN season's aggregates
    so the next season's flip finds a baseline in a checkout that can't
    read box scores back either."""
    games = {}
    for i in range(1, 5):
        games[i] = [_box(1, "Riser", "BOS", minutes=30, pts=20, reb=5,
                         oreb=1, dreb=4, ast=4, stl=1, blk=0, to=3,
                         fgm=8, fga=16, ftm=2, fta=4, pf=2)]
    _write_games(tmp_path, "2012-13", games)
    _write_schedule(tmp_path, "2012-13", [
        ("STATUS_FINAL", "BOS", "NYK", "110.0", "100.0")
        for _ in range(4)])

    # 2011-12 has NO files in this checkout: only the snapshot.
    prev = {"player_id": 1, "player_name": "Riser", "team_abbrev": "BOS",
            "gp": 40, "starts": 30, "minutes": 1200,
            "pts": 400, "reb": 160, "oreb": 40, "dreb": 120, "ast": 80,
            "stl": 40, "blk": 0, "to": 80, "fgm": 160, "fga": 360,
            "fg3m": 0, "fg3a": 0, "ftm": 40, "fta": 80, "pf": 80,
            "plus_minus": 0}
    aggregates = {"2011-12": {"min_games": 20, "players": [prev]}}

    payload = awards.build_payload("2012-13", raw_dir=str(tmp_path),
                                   season_aggregates=aggregates)
    assert payload["prev_season"] == "2011-12"   # baseline found, not raw
    mip = payload["races"]["mip"]
    assert [r["player_name"] for r in mip] == ["Riser"]
    assert mip[0]["gp_prev"] == 40
    # 17.64 Game Score per 36 now (58.8 over 120 min) vs 8.28 then
    # (276 over 1,200 min) -- the GMSC_WEIGHTS sums, not a stubbed number.
    assert mip[0]["score"] == 9.36

    # In-place publish: this season's own sums landed (the flip's future
    # baseline), while the prior snapshot this run never read stays as-is.
    assert aggregates["2011-12"]["players"] == [prev]
    assert [p["player_id"] for p in aggregates["2012-13"]["players"]] == [1]
    assert aggregates["2012-13"]["min_games"] == payload["min_games"]

    # No snapshot for the prior season -> the honest empty race, unchanged.
    plain = awards.build_payload("2012-13", raw_dir=str(tmp_path))
    assert plain["prev_season"] is None
    assert plain["races"]["mip"] == []


def test_season_start_year_reads_both_label_shapes():
    """A season's START year is the rookie clock for both leagues: the
    NBA's split labels key off their first four digits, the WNBA's
    single-year labels ARE their start year -- and ESPN's debut and draft
    years are start-year values on both (debut 2025 = the 2025-26 season)."""
    assert awards.season_start_year("2025-26") == 2025
    assert awards.season_start_year("2010-11") == 2010
    assert awards.season_start_year("1999-00") == 1999
    assert awards.season_start_year("2026") == 2026


def test_roy_rows_ranks_only_the_rookies_by_gmsc():
    """The ROY ladder ranks EXACTLY the given rookies (the refresh's debut
    set) by Game Score per game with no team-record scaling: a veteran
    who outscored everyone never ranks, a rookie below the games-played
    bar never ranks, the score is the raw Game Score -- and an empty/None
    roster is an honest empty race, never a guess that fills with
    veterans."""
    players = [
        {"player_id": 1, "player_name": "Veteran", "team_abbrev": "AAA",
         "gp": 8, "pts": 400, "reb": 64, "oreb": 16, "dreb": 48, "ast": 80,
         "stl": 16, "blk": 8, "to": 32, "pf": 32, "fgm": 200, "fga": 400},
        {"player_id": 2, "player_name": "Rookie", "team_abbrev": "BBB",
         "gp": 8, "pts": 160, "reb": 40, "oreb": 8, "dreb": 32, "ast": 32,
         "stl": 8, "blk": 4, "to": 15, "pf": 16, "fgm": 60, "fga": 130},
        {"player_id": 3, "player_name": "Cup Note", "team_abbrev": "CCC",
         "gp": 2, "pts": 30, "reb": 10, "ast": 6},
    ]
    rows = awards.roy_rows(players, {2, 3}, min_gp=4)
    # The veteran's 32.3 Game Score dwarfs the rookie's 15.0, but he isn't
    # in the set; the third player is, but 2 GP clears no 4-game bar.
    assert [r["player_name"] for r in rows] == ["Rookie"]
    assert rows[0]["rank"] == 1
    assert rows[0]["score"] == 15.0      # Game Score/pg, no win% multiplier
    assert (rows[0]["ppg"], rows[0]["rpg"], rows[0]["apg"]) == (20.0, 5.0, 4.0)
    assert rows[0]["fgp"] == 46.2
    assert "wins" not in rows[0] and "win_pct" not in rows[0]
    # The set is the whole gate: list everyone and both qualified players
    # rank by score (the refresh never hands it a veteran).
    listed = awards.roy_rows(players, {1, 2, 3}, min_gp=4)
    assert [r["player_name"] for r in listed] == ["Veteran", "Rookie"]
    assert awards.roy_rows(players, None, 1) == []
    assert awards.roy_rows(players, set(), 1) == []


def test_build_payload_roy_race_joins_only_with_rookie_identities(tmp_path):
    """Box scores can't say who is a rookie, so the payload carries the
    ROY race only when the caller supplies the identities: with them the
    race lands ranked (qualifier and all), an empty set is a real 'no
    rookies' answer (present, empty), and without them the payload keeps
    EXACTLY its four historical races."""
    games = {}
    for i in range(1, 9):
        games[i] = [
            _box(1, "Vet", "BOS", starter=True, minutes=30, pts=30, reb=8,
                 ast=6),
            _box(2, "Rookie", "BOS", minutes=30, pts=20, reb=5, ast=4),
            # DNP rows never count: only game 8 gives him gp=1.
            _box(3, "Cup Note", "NYK", dnp=(i <= 7), minutes=10, pts=5,
                 reb=1, ast=1),
        ]
    _write_games(tmp_path, "2012-13", games)
    _write_schedule(tmp_path, "2012-13", [
        ("STATUS_FINAL", "BOS", "NYK", "110.0", "100.0") for _ in range(8)
    ])

    plain = awards.build_payload("2012-13", raw_dir=str(tmp_path))
    assert set(plain["races"]) == {"mvp", "dpoy", "sixth_man", "mip"}

    payload = awards.build_payload("2012-13", raw_dir=str(tmp_path),
                                   rookies={2, 3})
    assert set(payload["races"]) == {"mvp", "dpoy", "sixth_man", "mip",
                                     "roy"}
    roy = payload["races"]["roy"]
    assert [r["player_name"] for r in roy] == ["Rookie"]  # 1 GP < 4
    assert roy[0]["score"] == 22.8       # Game Score/pg, no win% multiplier
    assert payload["min_games"] == 4      # the same qualifier as MVP

    empty = awards.build_payload("2012-13", raw_dir=str(tmp_path),
                                 rookies=set())
    assert empty["races"]["roy"] == []    # an honest empty, still present


# ---------------------------------------------------------------------------
# Finals MVP: the season formula, applied to a playoff series
# ---------------------------------------------------------------------------

def _series_meta(home, away, hs, aws, gid=0):
    """A parse_summary game-meta dict for a played series game."""
    return {"game_id": gid, "home_abbrev": home, "away_abbrev": away,
            "home_score": hs, "away_score": aws, "status": "STATUS_FINAL"}


def test_finals_formula_caption_matches_the_math():
    """The printed Finals formula carries every constant the math runs
    with (rendered from them, the goat_formula rule): the Game Score
    weights, the multiplier floor and ceiling, and the series qualifier."""
    text = awards.FINALS_MVP_FORMULA
    assert awards.gmsc_formula_text() in text
    # Pin the weight VALUES too (not just the helper's output): a GMSC
    # change that didn't update the printed text would fail here.
    assert ("pts + 0.4·fgm − 0.7·fga − 0.4·ftm + 0.4·fta + 0.7·oreb + "
            "0.3·dreb + stl + 0.7·blk + 0.7·ast − 0.4·pf − to") in text
    assert (f"{awards.MULTIPLIER_FLOOR:.1f}× floor to "
            f"{1.0:.1f}× for a sweep") in text
    assert "MVP race formula" in text
    assert "half the series' games" in text


def test_finals_min_gp_scales_to_the_series():
    # Half the series, rounded up, floored at 1 (a curtailed series still
    # ranks whoever played).
    assert awards.finals_min_gp(4) == 2
    assert awards.finals_min_gp(5) == 3
    assert awards.finals_min_gp(7) == 4
    assert awards.finals_min_gp(3) == 2
    assert awards.finals_min_gp(1) == 1
    assert awards.finals_min_gp(0) == 1


def test_series_results_and_finals_mvp_rows():
    """A 3-1 series ranked by the season MVP formula on series aggregates:
    the champion's star wins on production AND the series win percentage,
    the runner-up's star ranks second at his own team's 0.25, and a
    one-game cameo is gated out (min_gp = ceil(4/2))."""
    metas = [_series_meta("CHI", "BOS", 101, 95, 1),
             _series_meta("BOS", "CHI", 99, 96, 2),
             _series_meta("CHI", "BOS", 105, 98, 3),
             _series_meta("CHI", "BOS", 97, 91, 4)]
    results = awards.series_results(metas)
    assert results["CHI"] == {"wins": 3, "losses": 1, "games": 4,
                              "win_pct": 0.75}
    assert results["BOS"]["win_pct"] == 0.25

    rows = []
    for gid in (1, 2, 3, 4):
        rows.append(_box(1, "Star Guy", "CHI", starter=True, min=36,
                         pts=30, reb=8, ast=6, fgm=12, fga=22, gid=gid))
        rows.append(_box(2, "Runner Guy", "BOS", starter=True, min=35,
                         pts=28, reb=4, ast=4, fgm=10, fga=20, gid=gid))
        rows.append(_box(3, "Sixth Guy", "CHI", min=28, pts=14, reb=4,
                         ast=3, fgm=6, fga=12, gid=gid))
    rows.append(_box(1, "Star Guy", "CHI", dnp=True, pts=0))  # DNP: no GP
    rows.append(_box(4, "Bench Guy", "CHI", min=6, pts=6, gid=1))  # 1 GP: gated

    ladder, min_gp = awards.finals_mvp_rows(rows, metas)
    assert min_gp == 2
    top = ladder[0]
    assert top["player_name"] == "Star Guy"
    # Game Score 23.6 ((120 + 0.4*48 − 0.7*88 + 0.7*24)/4) * (0.6 + 0.4*0.75)
    assert top["score"] == 21.24
    assert (top["wins"], top["losses"], top["win_pct"]) == (3, 1, 0.75)
    assert top["ppg"] == 30.0 and top["rpg"] == 8.0 and top["apg"] == 6.0
    assert top["gp"] == 4
    assert top["fgp"] == round(100 * 48 / 88, 1)
    second = ladder[1]
    assert second["player_name"] == "Runner Guy"
    # Game Score 20.8 * (0.6 + 0.4*0.25) -- his team's 0.25 series win%
    assert second["score"] == 14.56
    names = [r["player_name"] for r in ladder]
    assert "Bench Guy" not in names and "Star Guy (DNP)" not in names
    assert set(names) == {"Star Guy", "Runner Guy", "Sixth Guy"}

    # An unplayed game in the series list (no scores) changes nothing.
    unplayed = metas + [{"game_id": 5, "home_abbrev": "CHI",
                         "away_abbrev": "BOS", "home_score": None,
                         "away_score": None}]
    ladder2, min_gp2 = awards.finals_mvp_rows(rows, unplayed)
    assert min_gp2 == 2
    assert [r["player_name"] for r in ladder2] == names


def test_aggregate_series_games_sums_and_skips():
    """Series aggregates follow the season rules: DNP rows and id-less
    rows count for nothing; totals sum across games -- including personal
    fouls (RACE_SUM_STATS, Game Score's -0.4*fouls term)."""
    rows = [_box(7, "Guy", "LAL", starter=True, min=30, pts=20, reb=3,
                 ast=9, fgm=8, fga=15, pf=4),
            _box(7, "Guy", "LAL", starter=True, min=28, pts=25, reb=5,
                 ast=7, fgm=10, fga=18, pf=5),
            _box(7, "Guy", "LAL", dnp=True),
            {"player_name": "No Id", "team_abbrev": "LAL"}]
    agg = awards.aggregate_series_games(rows)
    assert len(agg) == 1
    entry = agg[0]
    assert entry["player_id"] == 7
    assert entry["gp"] == 2 and entry["starts"] == 2
    assert entry["minutes"] == 58
    assert (entry["pts"], entry["reb"], entry["ast"]) == (45, 8, 16)
    assert (entry["fgm"], entry["fga"]) == (18, 33)
    assert entry["pf"] == 9


def test_in_season_min_gp_scales_with_the_schedule():
    """Half the busiest team's games, rounded UP, floored at 1 so opening
    night ranks whoever played instead of printing an empty race. This is
    the live tracker's qualifier all season AND min_games_for's own bar
    for the season's first 16 team games (its old rigid 8-floor locked
    October shut)."""
    assert awards.in_season_min_gp(0) == 1
    assert awards.in_season_min_gp(1) == 1    # opening night
    assert awards.in_season_min_gp(2) == 1
    assert awards.in_season_min_gp(3) == 2
    assert awards.in_season_min_gp(4) == 2
    assert awards.in_season_min_gp(7) == 4
    assert awards.in_season_min_gp(44) == 22  # full WNBA season
    assert awards.in_season_min_gp(82) == 41  # full NBA season
    # The committed rule now adopts this exact bar early in the season.
    assert awards.in_season_min_gp(10) == awards.min_games_for(10) == 5
