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
    entries = []
    for bucket, sub in df.groupby("bucket"):
        pred = sub["projected"].to_numpy(float)
        actual = sub["actual"].to_numpy(float)
        mae_before = _mae(pred, actual)
        bias_before = _bias(pred, actual)
        # Constant shift correction: corrected = projected - shift.
        best_shift, best_mae = None, None
        for shift in np.linspace(-5.0, 5.0, 201):
            mae = _mae(pred - shift, actual)
            if best_mae is None or mae < best_mae:
                best_shift, best_mae = float(shift), mae
        improved = best_mae < mae_before
        entry = {
            "bucket": bucket,
            "n": int(len(sub)),
            "mae_before": round(mae_before, 4),
            "bias_before": round(bias_before, 4),
            "shift": round(best_shift, 4) if improved else None,
            "mae_after": round(best_mae, 4) if improved else None,
            "bias_after": None,
            "improved": bool(improved),
        }
        if improved:
            entry["bias_after"] = round(_bias(pred - best_shift, actual), 4)
        # Naive-anchored shrinkage where enough naive rows exist.
        mask = sub["naive_points"].notna().to_numpy()
        if int(mask.sum()) >= 50:
            p = pred[mask]
            n = sub.loc[mask, "naive_points"].to_numpy(float)
            a = actual[mask]
            err = p - n
            best_f, best_f_mae = None, None
            for f in np.linspace(-0.5, 1.5, 401):
                mae = _mae(n + f * err, a)
                if best_f_mae is None or mae < best_f_mae:
                    best_f, best_f_mae = float(f), mae
            if best_f_mae < mae_before:
                entry["correction_factor"] = round(best_f, 4)
                entry["mae_naive_after"] = round(best_f_mae, 4)
        entries.append(entry)
    entries.sort(key=lambda e: e["bucket"])
    return {"buckets": entries}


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
    return {
        "horizon_calibration": horizon_calibration(df),
        "decomposition": position_decomposition(df),
        "data_blocked": DATA_BLOCKED,
    }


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
