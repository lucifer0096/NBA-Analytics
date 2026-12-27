"""Calibration and error metrics for projection / probability outputs.

Pure stdlib math on plain records so the same code scores:
- live settled projections from the track-record ledger (projected vs actual),
- historical out-of-sample backtest rows (both leagues),
- the availability (P(plays)) classifier as the project's one genuine
  probability output for Brier score / reliability curves.

There is deliberately no win-probability model in this repository, and no
closing-line source; the dashboard states both facts instead of inventing a
number. Every helper returns sample sizes (`n`) alongside every metric so a
thin sample can never masquerade as a reliable one.
"""

import math

PROJECTION_BAND_EDGES = (0, 10, 20, 30, 40, 50)


def _finite(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _pairs(projected, actual):
    pairs = []
    for p, a in zip(projected, actual):
        pf, af = _finite(p), _finite(a)
        if pf is not None and af is not None:
            pairs.append((pf, af))
    return pairs


def error_metrics(projected, actual) -> dict:
    """n / MAE / bias (mean(actual - projected)) / RMSE.

    Bias sign matches the dashboard convention: negative means the
    projections run high (actual below projected), positive means they run
    low. An empty sample returns n=0 and None metrics, never 0.0.
    """
    pairs = _pairs(projected, actual)
    if not pairs:
        return {"n": 0, "mae": None, "bias": None, "rmse": None}
    n = len(pairs)
    errors = [a - p for p, a in pairs]
    return {
        "n": n,
        "mae": sum(abs(e) for e in errors) / n,
        "bias": sum(errors) / n,
        "rmse": math.sqrt(sum(e * e for e in errors) / n),
    }


def _band_label(lo, hi) -> str:
    return f"{lo:g}-{hi:g}" if hi is not None else f"{lo:g}+"


def projection_bands(projected, actual,
                     edges=PROJECTION_BAND_EDGES) -> list:
    """Calibration / error by PROJECTED-POINTS band.

    For every band (half-open [lo, hi), last band open-ended) returns the
    sample size, mean projected, mean actual, the calibration gap
    (mean actual - mean projected), MAE, bias and RMSE. Empty bands are
    omitted so the reader only sees bands with real settled samples.
    """
    pairs = _pairs(projected, actual)
    edges = sorted(float(x) for x in edges)
    if not edges:
        return []
    bounds = [(edges[i], edges[i + 1] if i + 1 < len(edges) else None)
              for i in range(len(edges))]
    out = []
    for lo, hi in bounds:
        rows = [
            (p, a) for p, a in pairs
            if p >= lo and (hi is None or p < hi)
        ]
        if not rows:
            continue
        metrics = error_metrics([r[0] for r in rows], [r[1] for r in rows])
        mean_p = sum(r[0] for r in rows) / len(rows)
        mean_a = sum(r[1] for r in rows) / len(rows)
        out.append({
            "band": _band_label(lo, hi),
            "lo": lo,
            "hi": hi,
            "n": metrics["n"],
            "mean_projected": round(mean_p, 2),
            "mean_actual": round(mean_a, 2),
            "calibration_gap": round(mean_a - mean_p, 2),
            "mae": round(metrics["mae"], 2),
            "bias": round(metrics["bias"], 2),
            "rmse": round(metrics["rmse"], 2),
        })
    return out


def brier_score(probabilities, outcomes) -> dict:
    """Brier score for binary probability predictions.

    Brier = mean((p - y)^2), lower is better; 0.25 is the uninformative
    50/50 forecast and `reference_brier` is the base-rate forecast
    (predict the observed positive rate for every row). `skill_score`
    = 1 - brier / reference_brier (positive beats the base rate).
    Outcomes accept 0/1, booleans, or anything truthy/falsy.
    """
    rows = []
    for p, y in zip(probabilities, outcomes):
        pf = _finite(p)
        if pf is None:
            continue
        pf = min(1.0, max(0.0, pf))
        rows.append((pf, 1.0 if bool(y) else 0.0))
    if not rows:
        return {"n": 0, "brier": None, "reference_brier": None,
                "skill_score": None, "base_rate": None}
    n = len(rows)
    brier = sum((p - y) ** 2 for p, y in rows) / n
    base_rate = sum(y for _, y in rows) / n
    reference = sum((base_rate - y) ** 2 for _, y in rows) / n
    return {
        "n": n,
        "brier": brier,
        "reference_brier": reference,
        "skill_score": (1.0 - brier / reference) if reference > 0 else None,
        "base_rate": base_rate,
    }


def calibration_curve(probabilities, outcomes, n_bins: int = 10) -> list:
    """Reliability table: equal-width probability bins, each with its
    sample size, mean predicted probability, observed outcome rate and
    absolute calibration gap (|observed - predicted|). Empty bins are
    omitted."""
    n_bins = max(1, int(n_bins))
    rows = []
    for p, y in zip(probabilities, outcomes):
        pf = _finite(p)
        if pf is None:
            continue
        pf = min(1.0, max(0.0, pf))
        rows.append((pf, 1.0 if bool(y) else 0.0))
    out = []
    for index in range(n_bins):
        lo = index / n_bins
        hi = (index + 1) / n_bins
        if index == n_bins - 1:
            bucket = [(p, y) for p, y in rows if lo <= p <= hi]
        else:
            bucket = [(p, y) for p, y in rows if lo <= p < hi]
        if not bucket:
            continue
        n = len(bucket)
        mean_p = sum(p for p, _ in bucket) / n
        observed = sum(y for _, y in bucket) / n
        out.append({
            "bin": f"{lo:.1f}-{hi:.1f}",
            "lo": lo,
            "hi": hi,
            "n": n,
            "mean_predicted": round(mean_p, 4),
            "observed_rate": round(observed, 4),
            "calibration_gap": round(observed - mean_p, 4),
        })
    return out


def error_series_by_date(rows, window: int = 7) -> list:
    """Aggregate projection errors by date, with a trailing rolling MAE over
    the last `window` dates in the series.

    rows: iterable of dicts with `date` (ISO string prefix or date), and
    numeric `projected` / `actual`; missing actuals are skipped (never
    scored as 0). Output is ordered chronologically so a chart can plot
    calibration over time.
    """
    grouped = {}
    for row in rows:
        date = str(row.get("date") or "")[:10]
        if not date:
            continue
        p, a = _finite(row.get("projected")), _finite(row.get("actual"))
        if p is None or a is None:
            continue
        grouped.setdefault(date, []).append((p, a))
    out = []
    errors_by_date = []
    for date in sorted(grouped):
        pairs = grouped[date]
        metrics = error_metrics([p for p, _ in pairs], [a for _, a in pairs])
        errors_by_date.append([a - p for p, a in pairs])
        recent = errors_by_date[-max(1, int(window)):]
        flat = [e for chunk in recent for e in chunk]
        out.append({
            "date": date,
            "n": metrics["n"],
            "mae": round(metrics["mae"], 2),
            "bias": round(metrics["bias"], 2),
            "rolling_mae": round(
                sum(abs(e) for e in flat) / len(flat), 2) if flat else None,
        })
    return out
