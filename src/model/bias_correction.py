"""Expanding-window horizon bias correction (Muse issue #21).

Fits a per-horizon-bucket mean-bias correction on settled rows out-of-sample
(expanding window): for each settled row (ordered by game date, then game_id,
player_id) the correction is the mean(actual - projected) of PRIOR settled
rows in the same horizon bucket. A row is corrected only when at least
`min_prior` prior rows exist in its bucket; otherwise correction is 0.

This is out-of-sample by construction: no row uses its own outcome (or any
future outcome) to compute its correction.

The latest per-bucket correction (from all settled rows) is exposed so the
projection refresh can apply it to future projections. Applying that
correction is also out-of-sample: it was fit on settled rows that predate
the games being projected.
"""

from __future__ import annotations

import os
from typing import Any

import numpy as np
import pandas as pd

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
DATA_DIR = os.path.join(REPO_ROOT, "data")

BUCKET_ORDER = [
    "Same day",
    "1-2 days out",
    "3-7 days out",
    "8-14 days out",
    "15-21 days out",
]
MIN_PRIOR_DEFAULT = 50


def settled_path(season: str = "2026-27", league: str = "nba") -> str:
    suffix = "" if league == "nba" else "_wnba"
    return os.path.join(DATA_DIR, f"projection_accuracy{suffix}", f"{season}.csv")


def load_settled(season: str = "2026-27", league: str = "nba") -> pd.DataFrame:
    path = settled_path(season, league)
    df = pd.read_csv(path)
    df = df[df["actual"].notna()].copy()
    return df


def _sort_key(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["_date"] = pd.to_datetime(out.get("date"), errors="coerce", utc=True)
    # Missing dates sort first but keep stable order via game_id/player_id.
    out["_date_sort"] = out["_date"].fillna(pd.Timestamp("1970-01-01", tz="UTC"))
    out["_game_id"] = pd.to_numeric(out.get("game_id"), errors="coerce").fillna(-1)
    out["_player_id"] = pd.to_numeric(out.get("player_id"), errors="coerce").fillna(-1)
    return out.sort_values(["_date_sort", "_game_id", "_player_id", "bucket"], kind="mergesort")


def expanding_window_bias(df: pd.DataFrame, min_prior: int = MIN_PRIOR_DEFAULT) -> dict[str, Any]:
    """Compute expanding-window mean-bias correction per horizon bucket.

    Returns a dict with:
      - buckets: per-bucket summary (n, n_corrected, mae_before, mae_after,
        bias_before, bias_after, correction_latest, improved)
      - overall: overall before/after on rows where correction was applied
        and overall on all settled rows
      - latest_correction: {bucket: correction} using all settled rows (for
        applying to future projections)
      - method/min_prior: honesty metadata
    """
    if df.empty:
        return {
            "method": "expanding_window_mean_bias",
            "min_prior": min_prior,
            "buckets": [],
            "overall": {"n": 0, "n_corrected": 0, "mae_before": None, "mae_after": None,
                        "bias_before": None, "bias_after": None},
            "latest_correction": {},
        }

    work = _sort_key(df)
    work["projected"] = pd.to_numeric(work["projected"], errors="coerce")
    work["actual"] = pd.to_numeric(work["actual"], errors="coerce")
    work = work[work["projected"].notna() & work["actual"].notna()].copy()
    work["_residual"] = work["actual"] - work["projected"]  # bias = actual - projected
    work["_correction"] = 0.0
    work["_has_correction"] = False

    latest_correction: dict[str, float] = {}
    bucket_summaries = []

    for bucket in BUCKET_ORDER:
        sub_idx = work.index[work["bucket"] == bucket]
        if len(sub_idx) == 0:
            continue
        sub = work.loc[sub_idx]
        residuals = sub["_residual"].to_numpy(dtype=float)
        preds = sub["projected"].to_numpy(dtype=float)
        actuals = sub["actual"].to_numpy(dtype=float)

        corrections = np.zeros(len(sub), dtype=float)
        has_corr = np.zeros(len(sub), dtype=bool)
        running_sum = 0.0
        running_n = 0
        for i in range(len(sub)):
            if running_n >= min_prior:
                corrections[i] = running_sum / running_n
                has_corr[i] = True
            # update AFTER computing correction for row i (expanding window, no leakage)
            running_sum += residuals[i]
            running_n += 1

        work.loc[sub_idx, "_correction"] = corrections
        work.loc[sub_idx, "_has_correction"] = has_corr

        latest = float(running_sum / running_n) if running_n >= min_prior else 0.0
        latest_correction[bucket] = round(latest, 6)

        corrected_preds = preds + corrections
        mae_before = float(np.mean(np.abs(preds - actuals)))
        bias_before = float(np.mean(actuals - preds))
        # Report after-metrics on rows that actually received a correction (out-of-sample).
        mask = has_corr
        n_corrected = int(mask.sum())
        if n_corrected > 0:
            mae_after = float(np.mean(np.abs(corrected_preds[mask] - actuals[mask])))
            bias_after = float(np.mean(actuals[mask] - corrected_preds[mask]))
        else:
            mae_after = None
            bias_after = None

        bucket_summaries.append({
            "bucket": bucket,
            "n": int(len(sub)),
            "n_corrected": n_corrected,
            "mae_before": round(mae_before, 4),
            "bias_before": round(bias_before, 4),
            "correction_latest": round(latest, 4) if running_n >= min_prior else None,
            "mae_after_corrected_rows": round(mae_after, 4) if mae_after is not None else None,
            "bias_after_corrected_rows": round(bias_after, 4) if bias_after is not None else None,
            "improved": bool(mae_after is not None and mae_after < mae_before),
        })

    # Overall on corrected rows only (honest out-of-sample comparison)
    corrected_mask = work["_has_correction"].to_numpy(dtype=bool)
    preds_all = work["projected"].to_numpy(dtype=float)
    actuals_all = work["actual"].to_numpy(dtype=float)
    corr_all = work["_correction"].to_numpy(dtype=float)
    n_corrected = int(corrected_mask.sum())
    overall = {
        "n": int(len(work)),
        "n_corrected": n_corrected,
        "mae_before_all": round(float(np.mean(np.abs(preds_all - actuals_all))), 4),
        "bias_before_all": round(float(np.mean(actuals_all - preds_all)), 4),
    }
    if n_corrected > 0:
        overall["mae_before_corrected_rows"] = round(float(np.mean(np.abs(preds_all[corrected_mask] - actuals_all[corrected_mask]))), 4)
        overall["mae_after_corrected_rows"] = round(float(np.mean(np.abs((preds_all[corrected_mask] + corr_all[corrected_mask]) - actuals_all[corrected_mask]))), 4)
        overall["bias_before_corrected_rows"] = round(float(np.mean(actuals_all[corrected_mask] - preds_all[corrected_mask])), 4)
        overall["bias_after_corrected_rows"] = round(float(np.mean(actuals_all[corrected_mask] - (preds_all[corrected_mask] + corr_all[corrected_mask]))), 4)
        overall["improved"] = bool(overall["mae_after_corrected_rows"] < overall["mae_before_corrected_rows"])
    else:
        overall["mae_before_corrected_rows"] = None
        overall["mae_after_corrected_rows"] = None
        overall["bias_before_corrected_rows"] = None
        overall["bias_after_corrected_rows"] = None
        overall["improved"] = False

    return {
        "method": "expanding_window_mean_bias",
        "min_prior": min_prior,
        "buckets": bucket_summaries,
        "overall": overall,
        "latest_correction": latest_correction,
        "note": (
            "Correction per row = mean(actual-projected) of prior settled rows in the same "
            "horizon bucket (expanding window). A row is corrected only when >= min_prior "
            "prior rows exist; no row uses its own outcome. Latest correction is fit on all "
            "settled rows and applied to future projections (out-of-sample)."
        ),
    }


def build_bias_correction_block(season: str = "2026-27", league: str = "nba",
                                min_prior: int = MIN_PRIOR_DEFAULT) -> dict[str, Any]:
    df = load_settled(season, league)
    block = expanding_window_bias(df, min_prior=min_prior)
    block["season"] = season
    block["league"] = league
    block["n_settled"] = int(len(df))
    return block
