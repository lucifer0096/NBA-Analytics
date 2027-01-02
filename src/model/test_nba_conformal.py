"""Offline tests for NBA conformal intervals (Muse issue #24)."""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nba_conformal as conf  # noqa: E402


def _df(n=120, bucket="1-2 days out", bias=0.0, noise=1.0, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        pred = float(rng.uniform(5, 40))
        actual = pred + bias + float(rng.normal(0, noise))
        rows.append({
            "bucket": bucket,
            "projected": pred,
            "actual": actual,
            "date": f"2026-01-{(i % 28) + 1:02d}T00:00Z",
            "game_id": i + 1,
            "player_id": i + 1,
        })
    return pd.DataFrame(rows)


def test_prediction_interval_clips_at_zero():
    lo, hi = conf.prediction_interval(2.0, (-10.0, 5.0))
    assert lo == 0.0
    assert hi == 7.0


def test_expanding_coverage_returns_walk_forward_stats():
    df = _df(n=120, bias=0.0, noise=2.0)
    out = conf.expanding_coverage(df, alpha=0.2, min_prior=50)
    assert out["target_coverage"] == 0.8
    assert len(out["buckets"]) == 1
    b = out["buckets"][0]
    assert b["n"] == 120
    assert b["n_scored"] == 70  # 120-50
    assert b["coverage"] is not None
    # With well-behaved noise, coverage should be reasonably near target.
    assert 0.6 <= b["coverage"] <= 0.95
    assert out["overall_coverage"] == b["coverage"]


def test_latest_quantiles_require_min_prior():
    df = _df(n=10)
    assert conf.latest_quantiles_by_bucket(df, min_prior=50) == {}
    df2 = _df(n=60)
    q = conf.latest_quantiles_by_bucket(df2, min_prior=50)
    assert "1-2 days out" in q
    assert "q_lo" in q["1-2 days out"] and "q_hi" in q["1-2 days out"]


def test_expanding_coverage_no_leakage_first_rows_unscored():
    # First min_prior rows cannot be scored (no prior residuals) -> n_scored = n-min_prior
    df = _df(n=55, bias=0.0, noise=1.0)
    out = conf.expanding_coverage(df, alpha=0.2, min_prior=50)
    assert out["buckets"][0]["n_scored"] == 5
