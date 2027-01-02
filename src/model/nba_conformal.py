"""Conformal prediction intervals for NBA/WNBA projections (Muse issue #24).

Split-style conformal intervals around the point projection, calibrated on
settled residuals with an expanding window per horizon bucket: the interval
used for a row is built only from prior settled residuals in the same bucket
(same leakage discipline as the expanding-window bias correction).

Residual = actual - projected. 80% interval uses 10th/90th percentiles.
Lower bound is clipped at 0 (fantasy points cannot be negative).

Honesty: calibrated on settled projection-accuracy rows (expanding window).
Not a guarantee; coverage is reported from the same expanding-window walk-forward.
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


def _sort_key(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["_date"] = pd.to_datetime(out.get("date"), errors="coerce", utc=True)
    out["_date_sort"] = out["_date"].fillna(pd.Timestamp("1970-01-01", tz="UTC"))
    out["_game_id"] = pd.to_numeric(out.get("game_id"), errors="coerce").fillna(-1)
    out["_player_id"] = pd.to_numeric(out.get("player_id"), errors="coerce").fillna(-1)
    return out.sort_values(["_date_sort", "_game_id", "_player_id", "bucket"], kind="mergesort")


def residual_quantiles(residuals: np.ndarray, alpha: float = 0.2) -> tuple[float, float]:
    lo_q, hi_q = alpha / 2.0, 1.0 - alpha / 2.0
    arr = np.asarray(residuals, dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) == 0:
        return (0.0, 0.0)
    lo, hi = np.nanquantile(arr, [lo_q, hi_q])
    return float(lo), float(hi)


def prediction_interval(prediction: float, quantiles: tuple[float, float]) -> tuple[float, float]:
    lo_q, hi_q = quantiles
    return max(0.0, float(prediction) + lo_q), max(0.0, float(prediction) + hi_q)


def expanding_coverage(df: pd.DataFrame, alpha: float = 0.2, min_prior: int = 50) -> dict[str, Any]:
    """Walk-forward expanding-window coverage by horizon bucket.

    For each row, interval uses only prior settled residuals in same bucket.
    Rows with fewer than min_prior prior residuals are not scored (no interval).
    """
    if df.empty:
        return {"alpha": alpha, "target_coverage": round(1 - alpha, 4), "buckets": [], "overall": None}
    work = _sort_key(df)
    work["projected"] = pd.to_numeric(work["projected"], errors="coerce")
    work["actual"] = pd.to_numeric(work["actual"], errors="coerce")
    work = work[work["projected"].notna() & work["actual"].notna()].copy()
    work["_residual"] = work["actual"] - work["projected"]

    bucket_rows = []
    all_hits = []
    for bucket in BUCKET_ORDER:
        sub_idx = work.index[work["bucket"] == bucket]
        if len(sub_idx) == 0:
            continue
        sub = work.loc[sub_idx]
        preds = sub["projected"].to_numpy(dtype=float)
        actuals = sub["actual"].to_numpy(dtype=float)
        resids = sub["_residual"].to_numpy(dtype=float)
        hits = []
        prior: list[float] = []
        for i in range(len(sub)):
            if len(prior) >= min_prior:
                lo_q, hi_q = residual_quantiles(np.asarray(prior), alpha=alpha)
                lo, hi = prediction_interval(float(preds[i]), (lo_q, hi_q))
                hits.append(1.0 if (lo <= float(actuals[i]) <= hi) else 0.0)
            prior.append(float(resids[i]))
        cov = float(np.mean(hits)) if hits else None
        # latest quantiles from all residuals in bucket (for future projections)
        lo_q_all, hi_q_all = residual_quantiles(resids, alpha=alpha) if len(resids) >= min_prior else (None, None)
        bucket_rows.append({
            "bucket": bucket,
            "n": int(len(sub)),
            "n_scored": len(hits),
            "coverage": round(cov, 4) if cov is not None else None,
            "q_lo": round(lo_q_all, 4) if lo_q_all is not None else None,
            "q_hi": round(hi_q_all, 4) if hi_q_all is not None else None,
        })
        all_hits.extend(hits)

    overall = round(float(np.mean(all_hits)), 4) if all_hits else None
    return {
        "alpha": alpha,
        "target_coverage": round(1 - alpha, 4),
        "min_prior": min_prior,
        "buckets": bucket_rows,
        "overall_coverage": overall,
        "n_scored": len(all_hits),
    }


def latest_quantiles_by_bucket(df: pd.DataFrame, alpha: float = 0.2, min_prior: int = 50) -> dict[str, dict[str, float]]:
    """Latest residual quantiles per bucket (from all settled rows) for future projections."""
    if df.empty:
        return {}
    work = df.copy()
    work["projected"] = pd.to_numeric(work["projected"], errors="coerce")
    work["actual"] = pd.to_numeric(work["actual"], errors="coerce")
    work = work[work["projected"].notna() & work["actual"].notna()].copy()
    work["_residual"] = work["actual"] - work["projected"]
    out: dict[str, dict[str, float]] = {}
    for bucket in BUCKET_ORDER:
        sub = work[work["bucket"] == bucket]
        if len(sub) < min_prior:
            continue
        lo_q, hi_q = residual_quantiles(sub["_residual"].to_numpy(dtype=float), alpha=alpha)
        out[bucket] = {"q_lo": round(lo_q, 4), "q_hi": round(hi_q, 4), "n": int(len(sub))}
    return out


def build_conformal_block(season: str = "2026-27", league: str = "nba", alpha: float = 0.2,
                          min_prior: int = 50) -> dict[str, Any]:
    suffix = "" if league == "nba" else "_wnba"
    path = os.path.join(DATA_DIR, f"projection_accuracy{suffix}", f"{season}.csv")
    if not os.path.exists(path):
        return {"label": "walk_forward_conformal", "season": season, "league": league,
                "alpha": alpha, "target_coverage": round(1-alpha, 4), "buckets": [], "overall_coverage": None,
                "note": "No settled projection accuracy file found."}
    df = pd.read_csv(path)
    df = df[df["actual"].notna()].copy()
    cov = expanding_coverage(df, alpha=alpha, min_prior=min_prior)
    latest = latest_quantiles_by_bucket(df, alpha=alpha, min_prior=min_prior)
    return {
        "label": "walk_forward_conformal",
        "season": season,
        "league": league,
        "alpha": alpha,
        "target_coverage": round(1 - alpha, 4),
        "min_prior": min_prior,
        "n_settled": int(len(df)),
        "overall_coverage": cov["overall_coverage"],
        "n_scored": cov["n_scored"],
        "buckets": cov["buckets"],
        "latest_quantiles": latest,
        "honesty_rules": [
            "Intervals are calibrated on settled projection-accuracy residuals with an expanding window per horizon bucket; no row uses its own outcome.",
            "Coverage is reported walk-forward (expanding window) on settled rows only; not a guarantee for future games.",
            "Interval lower bound is clipped at 0 because fantasy points cannot be negative.",
            "Intervals use horizon-bucket residuals (league/horizon), consistent with FPL's conformal approach.",
        ],
    }
