"""Offline tests for horizon bias correction (Muse #16/#21)."""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bias_correction as bc  # noqa: E402
import nba_issue16 as nba  # noqa: E402


def _df(rows):
    return pd.DataFrame(rows, columns=["bucket", "projected", "actual", "naive_points", "position", "date", "game_id", "player_id"])


def test_expanding_window_correction_is_out_of_sample():
    # 60 prior rows establish a positive bias (+2 actual-projected), then one new row.
    rows = []
    for i in range(60):
        rows.append({"bucket": "1-2 days out", "projected": 10.0, "actual": 12.0,
                     "naive_points": np.nan, "position": "G", "date": f"2026-01-{(i%28)+1:02d}T00:00Z",
                     "game_id": i + 1, "player_id": i + 1})
    # row 61: projected 10, actual 11 -> uncorrected error 1; correction should be ~2 from prior rows only
    rows.append({"bucket": "1-2 days out", "projected": 10.0, "actual": 11.0,
                 "naive_points": np.nan, "position": "G", "date": "2026-02-01T00:00Z",
                 "game_id": 999, "player_id": 999})
    df = _df(rows)
    block = bc.expanding_window_bias(df, min_prior=50)
    b = block["buckets"][0]
    assert b["n"] == 61
    assert b["n_corrected"] == 11  # rows 50..60 (0-indexed) get correction
    assert b["mae_before"] is not None
    assert b["mae_after_corrected_rows"] is not None
    # Latest correction uses ALL settled rows in bucket (including last row).
    # 60*2 + 1*1 = 121; 121/61 = 1.9836
    assert b["correction_latest"] is not None
    assert abs(b["correction_latest"] - (121/61)) < 0.01
    # No in-sample leakage: first 50 rows must not be corrected
    # (verified indirectly via n_corrected)
    assert b["improved"] is True


def test_expanding_window_no_correction_when_insufficient_prior():
    df = _df([
        {"bucket": "Same day", "projected": 10.0, "actual": 8.0, "naive_points": np.nan, "position": "F",
         "date": "2026-01-01T00:00Z", "game_id": 1, "player_id": 1},
        {"bucket": "Same day", "projected": 12.0, "actual": 9.0, "naive_points": np.nan, "position": "F",
         "date": "2026-01-02T00:00Z", "game_id": 2, "player_id": 2},
    ])
    block = bc.expanding_window_bias(df, min_prior=50)
    b = block["buckets"][0]
    assert b["n_corrected"] == 0
    assert b["mae_after_corrected_rows"] is None
    assert b["correction_latest"] is None
    assert b["improved"] is False


def test_horizon_calibration_block_shape():
    # Enough rows to produce a correction.
    rows = []
    for i in range(60):
        rows.append({"bucket": "3-7 days out", "projected": 10.0, "actual": 13.0,
                     "naive_points": np.nan, "position": "C", "date": f"2026-01-{(i%28)+1:02d}T00:00Z",
                     "game_id": i + 1, "player_id": i + 1})
    df = _df(rows)
    calib = nba.horizon_calibration(df)
    assert calib["method"] == "expanding_window_mean_bias"
    assert calib["min_prior"] == bc.MIN_PRIOR_DEFAULT
    entry = calib["buckets"][0]
    assert entry["bucket"] == "3-7 days out"
    assert entry["n"] == 60
    assert entry["n_corrected"] > 0
    assert entry["mae_after"] < entry["mae_before"]
    assert "latest_correction" in calib
    assert calib["latest_correction"]["3-7 days out"] is not None


def test_position_decomposition_groups_by_position():
    df = _df([
        {"bucket": "Same day", "projected": 5.0, "actual": 5.0, "naive_points": np.nan, "position": "F", "date": "", "game_id": 1, "player_id": 1},
        {"bucket": "Same day", "projected": 1.0, "actual": 3.0, "naive_points": np.nan, "position": "F", "date": "", "game_id": 2, "player_id": 2},
        {"bucket": "Same day", "projected": 4.0, "actual": 2.0, "naive_points": np.nan, "position": "G", "date": "", "game_id": 3, "player_id": 3},
    ])
    decomp = nba.position_decomposition(df)
    assert set(decomp["by_position"]) == {"F", "G"}
    assert decomp["by_position"]["F"]["n"] == 2
    assert decomp["by_position"]["G"]["n"] == 1


def test_data_blocked_lists_minutes_and_injuries():
    ids = [d["id"] for d in nba.DATA_BLOCKED]
    assert set(ids) == {"minutes_model", "injury_lineup_features"}
