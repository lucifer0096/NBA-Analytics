"""Projection Accuracy — NBA + WNBA track record.

Shows backtest (out-of-sample, leak-free) and live settled ledger accuracy.
Backtest numbers are labelled as backtest and are never mixed with live
pre-game snapshot rows.
"""

import json
import os

import pandas as pd
import streamlit as st

import shared
import leagues

st.set_page_config(page_title="Projection Accuracy — NBA/WNBA Analytics", page_icon="🎯", layout="wide")
shared.inject_css()
st.title("🎯 Projection Accuracy")
st.caption(
    "Track record for player-game projections. Backtest = out-of-sample seasons scored "
    "from leak-free pre-game features (never training rows). Live = pre-game projection "
    "snapshots settled against real ESPN box scores after games finish."
)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _load_backtest(league: str) -> dict:
    path = os.path.join(ROOT, "data", "dashboard_backtest.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}
    return (data.get("leagues") or {}).get(league, {})


def _load_projection_payload(league: str) -> dict:
    return shared._read_fallback("dashboard_projections.json", league) or {}


tabs = st.tabs(["NBA", "WNBA"])
for tab, league in zip(tabs, ["nba", "wnba"]):
    with tab:
        st.subheader(f"{leagues.display(league)} projection track record")
        backtest = _load_backtest(league)
        if not backtest:
            shared.render_empty_state(
                "No committed backtest artifact",
                "Run: `python src/model/backtest.py`.",
            )
        else:
            st.markdown("### Backtest (out-of-sample, labelled)")
            st.caption(
                "These rows are backtest results from finished seasons using only pre-game "
                "(leak-free) features. They are separate from the live pre-game snapshot ledger."
            )
            # Data nests seasons under evaluation.seasons (backtest.py contract).
            evaluation = backtest.get("evaluation") or {}
            seasons = evaluation.get("seasons") or backtest.get("seasons") or {}
            rows = []
            for season, s in seasons.items():
                model = s.get("model") or s.get("overall") or {}
                naive = s.get("naive") or {}
                rows.append({
                    "Season": season,
                    "Kind": "Backtest",
                    "n": s.get("n", model.get("n")),
                    "Model MAE": model.get("mae"),
                    "Naive MAE": naive.get("mae", model.get("naive_mae")),
                    "Bias": model.get("bias"),
                    "RMSE": model.get("rmse"),
                })
            if rows:
                st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

            # Brier lives per-season under evaluation.seasons[*].brier (not top-level).
            brier_rows = []
            for season, s in seasons.items():
                b = s.get("brier") or {}
                if b:
                    brier_rows.append({
                        "Season": season,
                        "n": b.get("n"),
                        "Brier": b.get("brier"),
                        "Base-rate Brier": b.get("reference_brier"),
                        "Skill vs base rate": b.get("skill_score"),
                        "Observed play rate": b.get("base_rate"),
                    })
            # fallback to legacy top-level key if present
            if not brier_rows:
                b = backtest.get("brier_availability") or {}
                if b:
                    brier_rows.append({"Season": "overall", "n": b.get("n"), "Brier": b.get("brier"), "Base-rate Brier": b.get("reference_brier"), "Skill vs base rate": b.get("skill_score"), "Observed play rate": b.get("base_rate")})
            if brier_rows:
                st.markdown("#### Availability probability calibration (Brier)")
                st.caption(
                    "There is no win-probability/moneyline model in this repo. Brier score is reported "
                    "for the model's P(plays) availability classifier (a real probability output). "
                    "Closing-line value (CLV) is unavailable: no legitimate closing-line source is integrated."
                )
                st.dataframe(pd.DataFrame(brier_rows), use_container_width=True, hide_index=True)
                cal = pd.DataFrame(brier.get("calibration_curve") or [])
                if not cal.empty:
                    st.markdown("##### Reliability curve (P(plays))")
                    st.dataframe(cal, use_container_width=True, hide_index=True)

            # projection error by band over time (from first eval season available)
            for season, s in seasons.items():
                bands = pd.DataFrame(s.get("bands") or [])
                if not bands.empty:
                    st.markdown(f"#### Calibration by projection band — {season} (backtest)")
                    st.dataframe(bands, use_container_width=True, hide_index=True)
                series = pd.DataFrame(s.get("error_over_time") or [])
                if not series.empty:
                    st.markdown(f"#### Error over time — {season} (backtest)")
                    st.line_chart(series.set_index("date")[["mae", "rolling_mae", "bias"]])
                misses = pd.DataFrame(s.get("biggest_misses") or [])
                if not misses.empty:
                    st.markdown(f"#### Biggest misses — {season} (backtest)")
                    st.dataframe(misses, use_container_width=True, hide_index=True)
                break

            opt = backtest.get("optimizer_backtest", {})
            if opt:
                st.markdown("### Lineup optimizer backtest (pre-game projections only)")
                st.caption(
                    "Lineups built from pre-game projections only and scored against actual fantasy points. "
                    "No salary cap / no team-count constraint in this optimizer; optimizer and greedy can tie "
                    "when they pick the same eligible top players."
                )
                orows = []
                for season, s in opt.get("seasons", {}).items():
                    orows.append({
                        "Season": season,
                        "Slates": s.get("slates_scored"),
                        "Skipped slates": s.get("slates_skipped"),
                        "Optimizer avg": s.get("optimizer_avg"),
                        "Greedy avg": s.get("greedy_avg"),
                        "Random avg": s.get("random_avg"),
                        "Optimizer - Greedy": s.get("optimizer_minus_greedy"),
                        "Optimizer - Random": s.get("optimizer_minus_random"),
                    })
                if orows:
                    st.dataframe(pd.DataFrame(orows), use_container_width=True, hide_index=True)
                st.info(opt.get("caveat", ""))

        st.markdown("### Live settled ledger (pre-game snapshots)")
        buckets, meta, note = shared.load_projection_accuracy(shared.current_season_label(league) if hasattr(shared, 'current_season_label') else ("2026-27" if league=="nba" else "2026"), league)
        st.caption(note)
        if buckets:
            st.dataframe(pd.DataFrame(buckets), use_container_width=True, hide_index=True)
            st.caption(f"Scored: {meta.get('scored',0)} · Pending: {meta.get('pending',0)} · No player row: {meta.get('no_player_row',0)}")
        else:
            shared.render_empty_state(
                "No live settled rows yet for this season",
                "Pre-game snapshots will accumulate as the collector runs "
                "before games and settles after finals.",
            )

        # Horizon calibration + error decomposition (Muse #16) from the
        # settled projection accuracy payload.
        acc_payload = shared._read_fallback("dashboard_projection_accuracy.json", league) or {}
        calib = acc_payload.get("horizon_calibration") or {}
        decomp = acc_payload.get("decomposition") or {}
        if calib.get("buckets"):
            st.markdown("#### Horizon calibration (settled rows, before/after)")
            st.caption(
                "Per horizon bucket: MAE before, the applied constant shift correction "
                "(corrected = projected - shift, shipped only where it improves MAE), "
                "and MAE after. Where at least 50 settled rows also have naive baselines, "
                "the naive-anchored shrinkage (corrected = naive + f * (projected - naive)) "
                "is reported as correction_factor."
            )
            cal_rows = [{
                "Bucket": c["bucket"],
                "n": c["n"],
                "MAE before": c["mae_before"],
                "Bias before": c["bias_before"],
                "Shift": c["shift"],
                "MAE after": c["mae_after"],
                "Improved": c["improved"],
            } for c in calib["buckets"]]
            st.dataframe(pd.DataFrame(cal_rows), use_container_width=True, hide_index=True)

            # Muse #17: calibration chart (predicted vs actual by horizon
            # bin) from the committed per-row ledger, plus a bias-by-horizon
            # bar chart visualising the horizon calibration shipped in #16.
            ledger = shared.load_accuracy_ledger_rows()
            bin_rows = []
            if not ledger.empty:
                work = ledger.copy()
                work["projected"] = pd.to_numeric(work["projected"], errors="coerce")
                work["actual"] = pd.to_numeric(work["actual"], errors="coerce")
                work = work[work["projected"].notna() & work["actual"].notna()]
                for bucket, g in work.groupby("bucket"):
                    bin_rows.append({
                        "Bucket": bucket,
                        "n": int(len(g)),
                        "Mean projected": round(float(g["projected"].mean()), 2),
                        "Mean actual": round(float(g["actual"].mean()), 2),
                    })
            if bin_rows:
                st.markdown("#### Calibration by horizon bin (predicted vs actual)")
                st.caption(
                    "Per horizon bucket: the mean projected points and the "
                    "mean actual points over the settled rows in that "
                    "bucket (n = rows with a settled actual)."
                )
                chart_df = pd.DataFrame(bin_rows).set_index("Bucket")[
                    ["Mean projected", "Mean actual"]]
                st.bar_chart(chart_df, use_container_width=True)
            else:
                st.caption(
                    "No committed per-bin projection ledger rows for this "
                    "league yet."
                )
            bias_df = pd.DataFrame([{
                "Bucket": c["bucket"],
                "Bias before": round(float(c["bias_before"]), 2),
                "Bias after": round(float(c["bias_after"]), 2),
            } for c in calib["buckets"]])
            st.markdown("#### Bias by horizon (before vs after)")
            st.caption(
                "Per horizon bucket: bias (actual - projected) before and "
                "after the applied correction shift."
            )
            st.bar_chart(bias_df.set_index("Bucket")[["Bias before", "Bias after"]],
                          use_container_width=True)
        if decomp.get("by_position"):
            st.markdown("#### Error decomposition by position (settled rows)")
            st.dataframe(pd.DataFrame([{
                "Position": k,
                "n": v["n"],
                "MAE": v["mae"],
                "Bias": v["bias"],
            } for k, v in decomp["by_position"].items()]), use_container_width=True, hide_index=True)
        if acc_payload.get("data_blocked"):
            st.info("Data-blocked: " + "; ".join(d["id"] for d in acc_payload["data_blocked"]))

        proj = _load_projection_payload(league)
        if proj:
            st.markdown("### Latest projection snapshot")
            st.caption(f"Season: {proj.get('season')} · Generated: {proj.get('_generated_utc')} · Games in window: {proj.get('games')} · Window days: {proj.get('window_days')}")
            rows = (proj.get("projections") or [])[:50]
            if rows:
                st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        st.caption("CLV (closing-line value): unavailable — no legitimate closing-line source is integrated; no odds sites are scraped.")

# Muse #17 shared footer (GitHub repo + AI Lounge).
shared.render_footer()
