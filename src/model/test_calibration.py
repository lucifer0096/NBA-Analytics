"""Fixture tests for calibration metrics: error summaries, projection
bands, Brier score + reliability curve, and error over time."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import calibration  # noqa: E402


def test_error_metrics_basic_and_empty():
    out = calibration.error_metrics([10, 20], [12, 17])
    assert out["n"] == 2
    assert out["mae"] == pytest.approx(2.5)   # |2| + |-3| / 2
    assert out["bias"] == pytest.approx(-0.5)  # (2 + -3) / 2
    assert out["rmse"] == pytest.approx((6.5) ** 0.5)

    empty = calibration.error_metrics([], [])
    assert empty == {"n": 0, "mae": None, "bias": None, "rmse": None}


def test_error_metrics_skips_missing_actual_and_never_scores_zero():
    out = calibration.error_metrics([10, 20, 30], [12, None, ""])
    assert out["n"] == 1
    assert out["mae"] == pytest.approx(2.0)


def test_projection_bands_groups_half_open_and_omits_empty():
    projected = [5, 9.9, 10, 19, 45, 50, 70]
    actual = [4, 12, 11, 17, 50, 48, 65]
    bands = calibration.projection_bands(projected, actual)
    by_band = {b["band"]: b for b in bands}
    # 0-10: two rows (5, 9.9); 10-20: two rows; 40-50: one; 50+: two.
    assert by_band["0-10"]["n"] == 2
    assert by_band["10-20"]["n"] == 2
    assert by_band["40-50"]["n"] == 1
    assert by_band["50+"]["n"] == 2
    assert "20-30" not in by_band and "30-40" not in by_band

    # Calibration gap = mean actual - mean projected for that band.
    b = by_band["0-10"]
    assert b["mean_projected"] == pytest.approx(7.45)
    assert b["mean_actual"] == pytest.approx(8.0)
    assert b["calibration_gap"] == pytest.approx(0.55)
    assert b["mae"] == pytest.approx((1.0 + 2.1) / 2)


def test_brier_score_and_baseline():
    # Perfect predictions -> 0 Brier.
    perfect = calibration.brier_score([1.0, 0.0], [1, 0])
    assert perfect["brier"] == 0.0
    assert perfect["skill_score"] == pytest.approx(1.0)

    # 0.5 for everything -> 0.25 Brier, base-rate reference same.
    flat = calibration.brier_score([0.5, 0.5], [1, 0])
    assert flat["brier"] == pytest.approx(0.25)
    assert flat["reference_brier"] == pytest.approx(0.25)
    assert flat["skill_score"] == pytest.approx(0.0)

    # Known fixture: three rows, base rate 2/3.
    out = calibration.brier_score([0.8, 0.6, 0.1], [1, 1, 0])
    expected = ((0.8 - 1) ** 2 + (0.6 - 1) ** 2 + (0.1 - 0) ** 2) / 3
    assert out["n"] == 3
    assert out["brier"] == pytest.approx(expected)
    assert out["base_rate"] == pytest.approx(2 / 3)
    assert out["reference_brier"] == pytest.approx(
        ((1 / 3) ** 2 + (1 / 3) ** 2 + (2 / 3) ** 2) / 3)
    assert out["skill_score"] == pytest.approx(
        1 - expected / out["reference_brier"])

    assert calibration.brier_score([], [])["n"] == 0


def test_calibration_curve_bins_and_gaps():
    curve = calibration.calibration_curve(
        [0.05, 0.15, 0.85, 0.95], [0, 0, 1, 1], n_bins=10)
    assert len(curve) == 4
    first = curve[0]
    assert first["bin"] == "0.0-0.1"
    assert first["n"] == 1 and first["observed_rate"] == 0.0
    assert first["calibration_gap"] == pytest.approx(-0.05)
    last = curve[-1]
    # The final bin includes 1.0 on the right edge.
    assert last["bin"] == "0.9-1.0"
    assert last["mean_predicted"] == pytest.approx(0.95)
    assert last["observed_rate"] == 1.0
    assert last["calibration_gap"] == pytest.approx(0.05)

    # Only non-empty bins are returned.
    one = calibration.calibration_curve([0.51], [1], n_bins=10)
    assert len(one) == 1 and one[0]["bin"] == "0.5-0.6"


def test_error_series_by_date_orders_and_rolls():
    rows = [
        {"date": "2026-01-03T01:00Z", "projected": 10, "actual": 12},
        {"date": "2026-01-01T00:00Z", "projected": 10, "actual": 10},
        {"date": "2026-01-02T00:00Z", "projected": 10, "actual": None},
        {"date": "2026-01-02T00:00Z", "projected": 20, "actual": 16},
    ]
    series = calibration.error_series_by_date(rows, window=2)
    assert [r["date"] for r in series] == ["2026-01-01", "2026-01-02",
                                           "2026-01-03"]
    assert series[0]["mae"] == 0.0
    assert series[1]["n"] == 1 and series[1]["mae"] == 4.0
    # Rolling MAE over the last two dates (01-02, 01-03): | -4 | and | +2 | -> 3.0.
    assert series[2]["rolling_mae"] == pytest.approx(3.0)
    assert series[2]["bias"] == pytest.approx(2.0)
