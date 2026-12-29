"""Offline tests for the NBA horizon calibration + decomposition (Muse #16)."""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nba_issue16 as nba  # noqa: E402


def _df(rows):
    return pd.DataFrame(rows, columns=["bucket", "projected", "actual", "naive_points", "position"])


def test_horizon_calibration_shift_correction_improves_mae():
    # Two rows: projected 10, 12; actual 8, 9.
    # mae_before = (|10-8| + |12-9|) / 2 = 2.5.
    # shift = 1 -> corrected [9, 11] vs actual [8, 9] -> mae = 1.5.
    df = _df([
        {"bucket": "1-2 days out", "projected": 10.0, "actual": 8.0, "naive_points": np.nan, "position": "F"},
        {"bucket": "1-2 days out", "projected": 12.0, "actual": 9.0, "naive_points": np.nan, "position": "F"},
    ])
    calib = nba.horizon_calibration(df)
    entry = calib["buckets"][0]
    assert entry["n"] == 2
    assert entry["mae_before"] == 2.5
    assert entry["improved"] is True
    assert entry["mae_after"] < entry["mae_before"]


def test_horizon_calibration_without_improvement():
    # projected 0, 0; actual 10, 0 -> no constant shift fixes both rows.
    df = _df([
        {"bucket": "Same day", "projected": 0.0, "actual": 10.0, "naive_points": np.nan, "position": "F"},
        {"bucket": "Same day", "projected": 0.0, "actual": 0.0, "naive_points": np.nan, "position": "F"},
    ])
    calib = nba.horizon_calibration(df)
    entry = calib["buckets"][0]
    assert entry["improved"] is False
    assert entry["mae_after"] is None


def test_position_decomposition_groups_by_position():
    df = _df([
        {"bucket": "Same day", "projected": 5.0, "actual": 5.0, "naive_points": np.nan, "position": "F"},
        {"bucket": "Same day", "projected": 1.0, "actual": 3.0, "naive_points": np.nan, "position": "F"},
        {"bucket": "Same day", "projected": 4.0, "actual": 2.0, "naive_points": np.nan, "position": "G"},
    ])
    decomp = nba.position_decomposition(df)
    assert set(decomp["by_position"]) == {"F", "G"}
    assert decomp["by_position"]["F"]["n"] == 2
    assert decomp["by_position"]["G"]["n"] == 1


def test_data_blocked_lists_minutes_and_injuries():
    ids = [d["id"] for d in nba.DATA_BLOCKED]
    assert set(ids) == {"minutes_model", "injury_lineup_features"}
