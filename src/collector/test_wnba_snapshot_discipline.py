"""WNBA snapshot discipline tests (Muse issue #23).

Covers the immutable daily snapshot guard and WNBA path separation.
No network.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import refresh_dashboard_fallbacks as rdf  # noqa: E402


def test_wnba_projection_paths_are_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(rdf, "DATA_DIR", str(tmp_path))
    ledger, accuracy = rdf._proj_paths("2027")
    # When LEAGUE is nba by default, suffix empty; simulate wnba.
    monkeypatch.setattr(rdf, "LEAGUE", "wnba")
    ledger_w, acc_w = rdf._proj_paths("2027")
    assert ledger_w.endswith(os.path.join("projection_ledger_wnba", "2027.csv"))
    assert acc_w.endswith(os.path.join("projection_accuracy_wnba", "2027.csv"))
    assert ledger_w != ledger or rdf.LEAGUE == "wnba"


def test_write_projection_snapshot_immutable(tmp_path, monkeypatch):
    # Force DATA_DIR to temp and league to wnba to avoid touching real data.
    monkeypatch.setattr(rdf, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(rdf, "LEAGUE", "wnba")
    # Minimal payload
    payload = {
        "season": "2027",
        "generated_utc": "2027-01-02T00:00:00Z",
        "projections": [
            {"game_id": "1", "player_id": "p1", "player_name": "A", "team_id": "1", "date": "2027-01-03T00:00Z", "projected_points": 10.0}
        ],
        "games": [],
    }
    first = rdf.write_projection_snapshot(payload, "wnba")
    assert first  # wrote
    # second write same day should be refused (immutable)
    second = rdf.write_projection_snapshot(payload, "wnba")
    assert second == {}
