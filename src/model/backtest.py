"""Leak-free projection calibration + lineup-optimizer backtest (both leagues).

One command reproduces the committed artifact behind the dashboard's
track-record page:

    python src/model/backtest.py            # both leagues
    python src/model/backtest.py --league wnba

What it does, per league:

1. **Out-of-sample projections** - reads the leak-free feature table built
   from committed box scores (`data/processed/historical_games[_wnba].parquet`
   -> `features[_wnba].parquet`, built only when the feature file is absent)
   and scores the committed single-stage model on seasons it never saw:
   NBA 2024-25 validation + 2025-26 holdout; WNBA 2024 validation, 2025
   holdout and 2026 later out-of-sample. Features use shift(1) rolling form
   only, so every projection is pre-game information.
2. **Calibration / Brier** - projection error by projection band, error over
   time, naive rolling-5 comparison, and Brier score + reliability curve for
   the one probability output the project has: the two-stage model's
   P(plays) classifier trained on the same chronological training split. No
   win-probability model exists; CLV has no legitimate line source. Both are
   recorded as unavailable rather than guessed.
3. **Optimizer backtest** - for each game date (slate) in the evaluation
   seasons, builds lineups from the pre-game projections only:
   - optimizer: `optimizer.best_lineup()` PuLP MILP (2 G / 2 F / 1 C /
     2 UTIL, no salary cap),
   - greedy baseline: highest-projected eligible player per slot in listed
     order (G, G, F, F, C, UTIL, UTIL),
   - random baseline: seeded valid random lineups (2 G / 2 F / 1 C + 2
     random remaining), averaged over N samples.
   Lineups are scored by the real box-score target (`fantasy_points`).
   Honest caveat printed in the artifact: with no salary cap and a single
   all-position UTIL slot, the MILP optimum generally picks the same set of
   players as the position-aware greedy baseline, so ties there are expected
   and reported explicitly.

Comparing projections against actuals for an already-finished season is a
backtest, not a live track record: the dashboard labels these numbers as
backtest and keeps them separate from the settled pre-game ledger (#7).
"""

import argparse
import json
import os
import random
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import calibration  # noqa: E402
import features as feature_builders  # noqa: E402
import optimizer  # noqa: E402
import predict  # noqa: E402
import train  # noqa: E402

REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DATA_DIR = os.path.join(REPO_ROOT, "data")
PROCESSED_DIR = os.path.join(DATA_DIR, "processed")
MODELS_DIR = os.path.join(REPO_ROOT, "models")

LEAGUE_CONFIG = {
    "nba": {
        "validation_season": "2024-25",
        "holdout_season": "2025-26",
        "eval_seasons": ["2024-25", "2025-26"],
        "model": "proj_model.txt",
        "metrics": "metrics.json",
        "features": "features.parquet",
        "history": "historical_games.parquet",
    },
    "wnba": {
        "validation_season": "2024",
        "holdout_season": "2025",
        "eval_seasons": ["2024", "2025", "2026"],
        "model": "proj_model_wnba.txt",
        "metrics": "metrics_wnba.json",
        "features": "features_wnba.parquet",
        "history": "historical_games_wnba.parquet",
    },
}

CLV_STATEMENT = {
    "available": False,
    "reason": (
        "No legitimate closing-line / odds source is integrated, and odds "
        "sites are not scraped against their terms. Closing-line value "
        "cannot be computed honestly from the data this project collects, "
        "so it is documented as unavailable rather than estimated."
    ),
}

WIN_PROBABILITY_STATEMENT = {
    "available": False,
    "reason": (
        "There is no win-probability (moneyline) model in this repository. "
        "The Brier score and reliability curve below therefore evaluate the "
        "model's P(plays) availability classifier -- the only probability "
        "output the pipeline produces -- on out-of-sample seasons."
    ),
}

CAVEATS = [
    "The backtest uses out-of-sample seasons only (chronological split: "
    "training seasons precede every evaluation season).",
    "No salary cap and no team/player-count constraint are encoded in the "
    "default optimizer, so the MILP optimum usually selects the same "
    "player set as the projection-ordered greedy lineup; ties with greedy "
    "are expected and reported, not hidden.",
    "Positions come from the current-only position map; players with UNK "
    "position are excluded from lineup pools, and slates without at least "
    "2 G / 2 F / 1 C of known-position players are skipped and counted.",
    "These are backtest numbers from finished seasons, kept separate from "
    "the live pre-game snapshot ledger on the dashboard.",
]


def _file_version(path: str) -> str:
    import hashlib

    if not os.path.exists(path):
        return "missing"
    with open(path, "rb") as f:
        return "sha256:" + hashlib.sha256(f.read()).hexdigest()[:12]


def ensure_features(league: str) -> pd.DataFrame:
    """Load the league's feature parquet, rebuilding it from the committed
    historical table when absent (features are gitignored for both
    leagues)."""
    cfg = LEAGUE_CONFIG[league]
    feature_path = os.path.join(PROCESSED_DIR, cfg["features"])
    if os.path.exists(feature_path):
        return pd.read_parquet(feature_path)
    history_path = os.path.join(PROCESSED_DIR, cfg["history"])
    if not os.path.exists(history_path):
        raise SystemExit(
            f"missing {history_path}: cannot build {cfg['features']}")
    print(f"building {cfg['features']} from {cfg['history']} ...")
    history = pd.read_parquet(history_path)
    featured = feature_builders.build_feature_table(history)
    featured.to_parquet(feature_path, index=False)
    return featured


def _position_buckets(position) -> set:
    return optimizer._bucket(str(position).upper())


def _dedupe_pool(df: pd.DataFrame) -> pd.DataFrame:
    """One row per player for a slate, keeping that player's highest
    projected row (a duplicate player row shouldn't be selected twice)."""
    pool = df.copy()
    pool = pool[pool["projected_points"].notna()]
    pool = pool[pool["position"].notna()]
    pool = pool[pool["position"].map(
        lambda p: bool(_position_buckets(p)))]
    if pool.empty:
        return pool
    pool = pool.sort_values("projected_points", ascending=False)
    pool = pool.drop_duplicates(subset=["player_id"], keep="first")
    return pool.reset_index(drop=True)


def greedy_lineup(pool: pd.DataFrame,
                  pred_col: str = "projected_points") -> pd.DataFrame:
    """Highest-projected eligible player per slot, in slot order
    G, G, F, F, C, UTIL, UTIL.

    A valid baseline: each slot takes the best remaining player eligible
    for it. Raises optimizer.InfeasiblePool when the pool cannot fill the
    slots (same contract as the MILP)."""
    slots = list(optimizer.DEFAULT_SLOTS.items())
    order = []
    for bucket, count in slots:
        order.extend([bucket] * int(count))
    remaining = pool.sort_values(pred_col, ascending=False).copy()
    chosen = []
    for bucket in order:
        found = None
        if bucket == "UTIL":
            found = remaining.iloc[0] if not remaining.empty else None
            # Every optimizer-eligible player can fill UTIL; guard anyway.
            if found is not None and not _position_buckets(found["position"]):
                found = next(
                    (r for _, r in remaining.iterrows()
                     if _position_buckets(r["position"])), None)
        else:
            for _, row in remaining.iterrows():
                if bucket in _position_buckets(row["position"]):
                    found = row
                    break
        if found is None:
            raise optimizer.InfeasiblePool(
                f"no eligible player left for {bucket} slot")
        chosen.append({**found.to_dict(), "slot": bucket})
        remaining = remaining.drop(index=found.name)
    return pd.DataFrame(chosen).reset_index(drop=True)


def random_valid_lineup(pool: pd.DataFrame,
                        rng: random.Random) -> pd.DataFrame:
    """One seeded valid random lineup: 2 random G, 2 random F, 1 random C,
    then 2 random remaining eligible players for UTIL."""
    positions = pool["position"].map(
        lambda p: _position_buckets(p)).tolist()
    by_bucket = {"G": [], "F": [], "C": []}
    for idx, buckets in enumerate(positions):
        for bucket in ("G", "F", "C"):
            if bucket in buckets:
                by_bucket[bucket].append(idx)
    if (len(by_bucket["G"]) < 2 or len(by_bucket["F"]) < 2
            or len(by_bucket["C"]) < 1):
        raise optimizer.InfeasiblePool("not enough positional players")
    used = set()
    chosen = []
    for bucket, count in (("G", 2), ("F", 2), ("C", 1)):
        candidates = [i for i in by_bucket[bucket] if i not in used]
        if len(candidates) < count:
            raise optimizer.InfeasiblePool(
                f"not enough {bucket} players for random lineup")
        picks = rng.sample(candidates, count)
        for idx in picks:
            used.add(idx)
            chosen.append({**pool.iloc[idx].to_dict(), "slot": bucket})
    remaining = [i for i in range(len(pool))
                 if i not in used and bool(positions[i])]
    if len(remaining) < 2:
        raise optimizer.InfeasiblePool("not enough remaining UTIL players")
    for idx in rng.sample(remaining, 2):
        used.add(idx)
        chosen.append({**pool.iloc[idx].to_dict(), "slot": "UTIL"})
    return pd.DataFrame(chosen).reset_index(drop=True)


def actual_score(lineup: pd.DataFrame) -> float:
    """Sum the real box-score target of the selected lineup rows."""
    if lineup.empty:
        return 0.0
    values = pd.to_numeric(lineup["fantasy_points"], errors="coerce")
    if values.isna().any():
        raise ValueError("lineup contains a row without a real actual score")
    return float(values.sum())


def _optimizer_backtest_season(df: pd.DataFrame, season: str,
                               league: str,
                               random_samples: int = 200) -> tuple:
    """Run the optimizer vs greedy vs random on every feasible game date in
    one evaluation season. Returns (summary dict, skipped slates count)."""
    season_df = df[df["season"].astype(str) == str(season)].copy()
    season_df["_date"] = season_df["date"].astype(str).str[:10]
    season_df = season_df[season_df["_date"].str.len() == 10]
    slates = []
    skipped = 0
    for date, day_rows in season_df.groupby("_date", sort=True):
        day = day_rows[day_rows["fantasy_points"].notna()].copy()
        pool = _dedupe_pool(day)
        if pool.empty:
            skipped += 1
            continue
        try:
            opt_lineup = optimizer.best_lineup(pool)
        except optimizer.InfeasiblePool:
            skipped += 1
            continue
        try:
            greed = greedy_lineup(pool)
        except optimizer.InfeasiblePool:
            greed = None
        opt_actual = actual_score(opt_lineup)
        greed_actual = actual_score(greed) if greed is not None else None

        rng = random.Random(f"{league}:{season}:{date}")
        random_scores = []
        for _ in range(max(1, int(random_samples))):
            try:
                pick = random_valid_lineup(pool, rng)
            except optimizer.InfeasiblePool:
                break
            random_scores.append(actual_score(pick))
        random_mean = (sum(random_scores) / len(random_scores)
                       if random_scores else None)
        slates.append({
            "date": date,
            "n_players": int(len(pool)),
            "projected_total": round(optimizer.total_points(opt_lineup), 2),
            "optimizer_actual": round(opt_actual, 2),
            "greedy_actual": (round(greed_actual, 2)
                              if greed_actual is not None else None),
            "random_actual_mean": (round(random_mean, 2)
                                   if random_mean is not None else None),
            "random_samples": len(random_scores),
        })

    if not slates:
        return ({
            "n_slates": 0, "n_skipped_slates": skipped,
            "optimizer_mean_actual": None,
            "greedy_mean_actual": None,
            "random_mean_actual": None,
            "optimizer_minus_greedy": None,
            "optimizer_minus_random": None,
            "optimizer_vs_greedy": {"wins": 0, "ties": 0, "losses": 0},
            "optimizer_vs_random": {"wins": 0, "ties": 0, "losses": 0},
            "slates": [],
        }, skipped)

    def _mean(key):
        vals = [s[key] for s in slates if s[key] is not None]
        return sum(vals) / len(vals) if vals else None

    def _record(opt_key, base_key):
        wins = ties = losses = 0
        for s in slates:
            if s[opt_key] is None or s[base_key] is None:
                continue
            diff = s[opt_key] - s[base_key]
            if abs(diff) < 1e-9:
                ties += 1
            elif diff > 0:
                wins += 1
            else:
                losses += 1
        return {"wins": wins, "ties": ties, "losses": losses}

    opt_mean = _mean("optimizer_actual")
    greed_mean = _mean("greedy_actual")
    rand_mean = _mean("random_actual_mean")
    summary = {
        "n_slates": len(slates),
        "n_skipped_slates": skipped,
        "optimizer_mean_actual": round(opt_mean, 2),
        "greedy_mean_actual": (round(greed_mean, 2)
                               if greed_mean is not None else None),
        "random_mean_actual": (round(rand_mean, 2)
                               if rand_mean is not None else None),
        "optimizer_minus_greedy": (
            round(opt_mean - greed_mean, 2)
            if greed_mean is not None else None),
        "optimizer_minus_random": (
            round(opt_mean - rand_mean, 2)
            if rand_mean is not None else None),
        "optimizer_vs_greedy": _record("optimizer_actual", "greedy_actual"),
        "optimizer_vs_random": _record("optimizer_actual",
                                       "random_actual_mean"),
        "slates": slates,
    }
    return summary, skipped


def evaluate_league(league: str, random_samples: int = 200) -> dict:
    """Compute the full out-of-sample projection + calibration + optimizer
    backtest record for one league (no writes)."""
    cfg = LEAGUE_CONFIG[league]
    df = ensure_features(league)
    model_path = os.path.join(MODELS_DIR, cfg["model"])
    model = predict.load_model(model_path)
    min_season = cfg["validation_season"]
    train_df = df[df["season"].astype(str) < min_season].copy()
    if train_df.empty:
        raise SystemExit(f"no training rows before {min_season} for {league}")

    # The play classifier is retrained deterministically on the same
    # chronological training split as the committed model, then scored on
    # every out-of-sample season (its probability output is the Brier target).
    X_train = train.prepare_x(train_df)
    play_clf = train.train_play_classifier(
        X_train, train_df[train.PLAYED_COLUMN])

    seasons_payload = {}
    eval_frames = {}
    for season in cfg["eval_seasons"]:
        sdf = df[df["season"].astype(str) == str(season)].copy()
        if sdf.empty:
            continue
        X = train.prepare_x(sdf)
        y = sdf["fantasy_points"].astype(float)
        pred = np.clip(model.predict(X), 0, None)
        eval_frames[season] = sdf.assign(projected_points=pred)
        naive = sdf["fantasy_points_avg_last_5"].fillna(0).clip(lower=0)
        model_metrics = calibration.error_metrics(pred, y)
        naive_metrics = calibration.error_metrics(naive, y)
        bands = calibration.projection_bands(pred, y)
        series_rows = pd.DataFrame({
            "date": sdf["date"].values,
            "projected": np.asarray(pred, dtype=float),
            "actual": np.asarray(y, dtype=float),
        }).to_dict("records")
        series = calibration.error_series_by_date(series_rows)
        play_proba = play_clf.predict_proba(X)[:, 1]
        brier = calibration.brier_score(play_proba,
                                        sdf[train.PLAYED_COLUMN].values)
        curve = calibration.calibration_curve(
            play_proba, sdf[train.PLAYED_COLUMN].values, n_bins=5)
        role = ("validation (chronological, never trained on)"
                if str(season) == str(cfg["validation_season"])
                else ("holdout (never trained on or tuned on)"
                      if str(season) == str(cfg["holdout_season"])
                      else "later out-of-sample season (never trained on)"))
        seasons_payload[str(season)] = {
            "role": role,
            "n": len(sdf),
            "model": {
                "mae": round(model_metrics["mae"], 3),
                "rmse": round(model_metrics["rmse"], 3),
                "bias": round(model_metrics["bias"], 3),
            },
            "naive": {
                "mae": round(naive_metrics["mae"], 3),
                "rmse": round(naive_metrics["rmse"], 3),
            },
            "mae_delta": round(
                model_metrics["mae"] - naive_metrics["mae"], 3),
            "bands": bands,
            "series": series,
            "brier": {
                "target": "played / availability P(plays)",
                "n": brier["n"],
                "brier": round(brier["brier"], 4),
                "reference_brier": round(brier["reference_brier"], 4),
                "skill_score": round(brier["skill_score"], 4),
                "base_rate": round(brier["base_rate"], 4),
                "bins": curve,
            },
        }

    optimizer_seasons = {}
    for season in cfg["eval_seasons"]:
        if season not in eval_frames:
            continue
        summary, _ = _optimizer_backtest_season(
            eval_frames[season], season, league,
            random_samples=random_samples)
        optimizer_seasons[str(season)] = summary

    metrics_path = os.path.join(MODELS_DIR, cfg["metrics"])
    metrics = {}
    if os.path.exists(metrics_path):
        with open(metrics_path, encoding="utf-8") as f:
            metrics = json.load(f)

    return {
        "league": league,
        "model": {
            "file": cfg["model"],
            "version": _file_version(model_path),
            "metrics_file": cfg["metrics"],
            "validation_season": cfg["validation_season"],
            "holdout_season": cfg["holdout_season"],
            "metrics_summary": {
                key: metrics.get(key) for key in
                ("single_stage", "naive_baseline", "two_stage")
            },
        },
        "evaluation": {
            "split": "chronological: trained only on seasons before "
                     f"{cfg['validation_season']}",
            "seasons": seasons_payload,
        },
        "optimizer_backtest": {
            "method": (
                "Each game date is one slate. Pools are pre-game projections "
                "from the leak-free feature table, restricted to players "
                "with a known G/F/C position and a real actual score. "
                "Lineups are 2 G / 2 F / 1 C / 2 UTIL, scored on actual "
                "fantasy_points. Baselines: greedy (best eligible remaining "
                "player per slot in listed order) and seeded random valid "
                "lineups."
            ),
            "slots": optimizer.DEFAULT_SLOTS,
            "random_samples_per_slate": int(random_samples),
            "seasons": optimizer_seasons,
            "caveats": CAVEATS,
        },
        "win_probability": WIN_PROBABILITY_STATEMENT,
        "clv": CLV_STATEMENT,
    }


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description="leak-free projection calibration + optimizer backtest")
    parser.add_argument("--league", nargs="+", default=["nba", "wnba"],
                        choices=["nba", "wnba", "both"])
    parser.add_argument("--out", default=os.path.join(
        DATA_DIR, "dashboard_backtest.json"))
    parser.add_argument("--random-samples", type=int, default=200)
    parser.add_argument("--merge", action="store_true",
                        help="update only the listed leagues in an existing "
                             "artifact instead of replacing it")
    args = parser.parse_args(argv)
    wanted = args.league
    if "both" in wanted:
        wanted = ["nba", "wnba"]
    existing = {}
    if args.merge and os.path.exists(args.out):
        with open(args.out, encoding="utf-8") as f:
            existing = json.load(f).get("leagues") or {}
    leagues_payload = dict(existing)
    for league in wanted:
        print(f"=== backtest: {league.upper()} ===")
        start = time.time()
        leagues_payload[league] = evaluate_league(
            league, random_samples=args.random_samples)
        print(f"  done in {time.time() - start:.1f}s")
    out = {
        "schema_version": "1.0",
        "_generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "local",
        "method": (
            "Out-of-sample seasons evaluated with the committed league model "
            "on leak-free features; optimizer lineups built from pre-game "
            "projections only and scored against real box-score finals."
        ),
        "leagues": leagues_payload,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"wrote {args.out}")
    for league, block in leagues_payload.items():
        seasons = block["evaluation"]["seasons"]
        opt = block["optimizer_backtest"]["seasons"]
        print(f"  {league.upper()}: " + ", ".join(
            f"{s} MAE {v['model']['mae']} vs naive {v['naive']['mae']}, "
            f"Brier {v['brier']['brier']} (n={v['brier']['n']})"
            for s, v in seasons.items()))
        print(f"  {league.upper()} optimizer slates: " + ", ".join(
            f"{s} n={v['n_slates']} opt={v['optimizer_mean_actual']} "
            f"greedy={v['greedy_mean_actual']} "
            f"random={v['random_mean_actual']}"
            for s, v in opt.items()))


if __name__ == "__main__":
    main()
