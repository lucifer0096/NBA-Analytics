"""Horizon bias correction + error decomposition for the settled projection
accuracy (Muse issue #16, priority 1 and 6).

Reads the settled accuracy trail (data/projection_accuracy/{season}.csv,
rows with a real actual), and adds two blocks to
data/dashboard_projection_accuracy.json:

- ``horizon_calibration``: per horizon bucket, the before/after report
  (n, MAE before, bias before, an applied constant shift correction, MAE
  after, bias after, improved flag). A constant shift (corrected =
  projected - shift) is used because not every settled row has a naive
  baseline; where at least 50 settled rows also have naive values, the
  naive-anchored shrinkage (corrected = naive + f * (projected - naive))
  is reported as ``correction_factor`` / ``mae_naive_after``.
- ``decomposition``: error decomposition by position (n, MAE, bias) on
  the settled rows.
- ``data_blocked``: the experiments that cannot be evaluated from the
  committed data (minutes model, injury/lineup status features).

Run with:
    python src/model/nba_issue16.py [--payload PATH]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (_HERE, os.path.join(_HERE, "..", "..")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

REPO_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
DATA_DIR = os.path.join(REPO_ROOT, "data")

DATA_BLOCKED = [
    {
        "id": "minutes_model",
        "reason": "No timestamped minutes/injury history is committed; the settled trail has final box-score rows only.",
    },
    {
        "id": "injury_lineup_features",
        "reason": "Only current dashboard_injuries.json exists; no timestamped pre-game injury/starter status is available.",
    },
]


def load_settled(season: str = "2026-27") -> pd.DataFrame:
    path = os.path.join(DATA_DIR, "projection_accuracy", f"{season}.csv")
    df = pd.read_csv(path)
    return df[df["actual"].notna()].copy()


def _mae(pred, actual):
    return float(np.mean(np.abs(np.asarray(pred) - np.asarray(actual))))


def _bias(pred, actual):
    return float(np.mean(np.asarray(actual) - np.asarray(pred)))


def horizon_calibration(df: pd.DataFrame) -> dict:
    """Expanding-window mean-bias correction per horizon bucket (Muse #21).

    Out-of-sample by construction: each row's correction is the mean
    (actual - projected) of PRIOR settled rows in the same bucket; no row
    uses its own outcome. The latest per-bucket correction is what gets
    applied to future projections.
    """
    # Local import to keep module import-safe when used standalone.
    try:
        import bias_correction as _bc
    except ImportError:
        from . import bias_correction as _bc  # type: ignore

    block = _bc.expanding_window_bias(df, min_prior=_bc.MIN_PRIOR_DEFAULT)
    entries = []
    for b in block.get("buckets", []):
        entries.append({
            "bucket": b["bucket"],
            "n": b["n"],
            "n_corrected": b["n_corrected"],
            "mae_before": b["mae_before"],
            "bias_before": b["bias_before"],
            # "shift" kept as the latest correction to apply (add to projected) for compat.
            "shift": b["correction_latest"],
            "mae_after": b["mae_after_corrected_rows"],
            "bias_after": b["bias_after_corrected_rows"],
            "improved": b["improved"],
            "correction_latest": b["correction_latest"],
        })
    # Preserve bucket ordering for UI stability.
    order = {name: i for i, name in enumerate(_bc.BUCKET_ORDER)}
    entries.sort(key=lambda e: order.get(e["bucket"], 99))
    return {
        "method": block.get("method"),
        "min_prior": block.get("min_prior"),
        "buckets": entries,
        "overall": block.get("overall"),
        "latest_correction": block.get("latest_correction"),
        "note": block.get("note"),
    }


def position_decomposition(df: pd.DataFrame) -> dict:
    out = {}
    for position, sub in df.groupby("position"):
        pred = sub["projected"].to_numpy(float)
        actual = sub["actual"].to_numpy(float)
        out[str(position)] = {
            "n": int(len(sub)),
            "mae": round(_mae(pred, actual), 4),
            "bias": round(_bias(pred, actual), 4),
        }
    return {"by_position": out}


def build_blocks(season: str = "2026-27") -> dict:
    df = load_settled(season)
    out = {
        "horizon_calibration": horizon_calibration(df),
        "decomposition": position_decomposition(df),
        "data_blocked": DATA_BLOCKED,
    }
    # Muse #24: conformal intervals (walk-forward, by horizon bucket).
    try:
        import nba_conformal as _conf
    except ImportError:
        from . import nba_conformal as _conf  # type: ignore
    out["conformal_intervals"] = _conf.build_conformal_block(season=season, league="nba")
    return out


def update_payload(payload_path: str = None) -> bool:
    payload_path = payload_path or os.path.join(DATA_DIR, "dashboard_projection_accuracy.json")
    with open(payload_path, encoding="utf-8") as f:
        payload = json.load(f)
    blocks = build_blocks()
    changed = False
    for key, value in blocks.items():
        old = payload.get(key)
        if old != value:
            payload[key] = value
            changed = True
    if changed:
        with open(payload_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=True)
    return changed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", default=None)
    args = parser.parse_args(argv)
    changed = update_payload(args.payload)
    print("updated:", changed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
