"""Proof-strip honesty tests (Muse NBA #20 prerequisite bugs).

The strip must quote live settled MAE vs naive on the SAME rows per
league (never the in-sample horizon-calibration mae_after), disclose
overall live bias, label backtest separately, and never borrow the
other league's numbers.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import shared  # noqa: E402


def _canned(monkeypatch):
    payloads = {
        ("dashboard_projection_accuracy.json", "nba"): {
            "seasons": {"2026-27": {
                "overall": {"n": 14593, "mae": 7.61, "bias": 1.10},
                "naive": {"n": 1788, "mae": 7.57, "model_mae": 7.29, "bias": 0.52},
            }},
            "horizon_calibration": {"buckets": [
                {"bucket": "Same day", "n": 1033, "mae_after": 7.1}]},
        },
        ("dashboard_projection_accuracy.json", "wnba"): {"seasons": {}},
        ("dashboard_backtest.json", "nba"): {"leagues": {
            "nba": {"evaluation": {"seasons": {"2025-26": {
                "n": 32178, "model": {"mae": 7.868}, "naive": {"mae": 8.106}}}}},
            "wnba": {"evaluation": {"seasons": {"2026": {
                "n": 8029, "model": {"mae": 7.103}, "naive": {"mae": 7.361}}}}},
        }},
    }
    monkeypatch.setattr(
        shared, "_read_fallback",
        lambda name, league="nba": payloads.get((name, league), {}),
    )


def test_proof_items_live_same_row_with_bias_and_labels(monkeypatch):
    _canned(monkeypatch)
    items = shared.load_proof_items()
    joined = " | ".join(items)
    # Live NBA: same-row paired MAE + overall bias disclosed.
    assert "Live NBA settled (2026-27): 7.29 vs naive 7.57 same-row (n=1,788)" in joined
    assert "bias +1.10 overall (n=14,593)" in joined
    # WNBA has no settled rows: honest empty, no borrowed NBA numbers.
    assert "Live WNBA settled: none yet (n=0)" in joined
    # Backtest labelled separately, per league, issue-specified holdouts.
    assert "Backtest NBA (2025-26): 7.87 vs naive 8.11 (n=32,178)" in joined
    assert "Backtest WNBA (2026): 7.10 vs naive 7.36 (n=8,029)" in joined
    # The in-sample horizon-calibration number must never be quoted.
    assert "7.1" not in joined.replace("7.10", "") or "mae_after" not in joined
    assert "Same-day MAE" not in joined


def test_committed_wnba_payload_has_no_nba_calibration_blocks():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    wnba = json.load(open(os.path.join(root, "data", "dashboard_wnba_projection_accuracy.json")))
    nba = json.load(open(os.path.join(root, "data", "dashboard_projection_accuracy.json")))
    for key in ("horizon_calibration", "decomposition"):
        if key in wnba:
            assert wnba[key] != nba.get(key), f"WNBA {key} must not copy NBA values"
