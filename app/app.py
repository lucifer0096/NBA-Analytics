"""NBA + WNBA Analytics dashboard -- Home page.

Run: streamlit run app/app.py

Dual-league NBA | WNBA analytics (WNBA 2010 -> present, NBA 2010-11 ->
present) sharing one collector, model pipeline and dashboard. Two league
tabs (NBA | WNBA); inside each league tab the five sections nest as
sub-tabs. Standings, Schedule and Injuries are live-first from ESPN's
free APIs with committed offline fallbacks (see shared.py for the
contract), while the
Awards Ladder and Court View are computed locally from the collected box
scores and follow that league's season selector (NBA 2010-11 -> upcoming;
WNBA 2010 -> upcoming):

- **Standings**        -- conference tables for the selected season; a
                          season that hasn't started shows an honest empty
                          state, never another season's table under its label
- **Schedule & Scores** -- today's games live (scoreboard) + the selected
                          season's schedule from the committed MULTI-SEASON
                          envelope: every completed game with its final score
                          (finished seasons render the full table)
- **Injuries**         -- ESPN's CURRENT injury report (live-first, committed
                          data/dashboard_injuries.json fallback): Out-first
                          table with the report note and its timestamp on the
                          viewer's clock; a past season says the report has
                          no per-season history instead of wearing today's
                          rows under its header
- **Awards Ladder**    -- MVP / ROY / DPOY / 6th Man / MIP races plus per-game
                          stat leaders incl. 3PM and shooting splits
                          (src/collector/awards.py, committed as
                          data/dashboard_awards.json): transparent homegrown
                          metrics, explicitly NOT official league voting --
                          every race prints its exact formula as its caption;
                          a season with no collected games shows an empty
                          state
- **Court View**       -- the selected stat's leaders on a CSS-only hardwood
                          court: 2 G / 2 F / 1 C filled in rank order by each
                          player's real position, everyone else on a bench
                          strip, hover a card for the full per-game line

Deep links: ?league=wnba reorders the league tabs (the requested league
renders first -- st.tabs has no programmatic selection), ?tab=Awards Ladder
reorders the section sub-tabs inside BOTH leagues, and ?season=2026
preselects whichever season selector carries that label -- the two label
shapes never collide ('2025-26' is NBA-only, '2026' WNBA-only).

The sidebar carries one season selector per league, both leagues' games
inventory and a one-line Model & History mention (validation headline;
full numbers in models/metrics.json -- the model is NBA-trained, so the
WNBA tab runs no projections). Left-nav pages carry the rest:
- pages/2_All-Time_Stats.py    -- career boards across the collected window
- pages/3_GOAT_Rankings.py     -- the all-history GOAT ladder (both leagues)
- pages/4_Player_Profile.py    -- careers, official accolades, progression chart
- pages/5_Track_Record_and_Methods.py -- track record, calibration, backtest (both leagues);
  the optional Kelly calculator lives in its Methods expander (opt-in), not the nav

Presentation: shared.inject_css() owns the theme CSS (accent-gradient title,
hero strip, metric cards, accent tabs) -- all CSS-only, built on Streamlit's
own theme tokens from .streamlit/config.toml so it survives theme changes,
and reduced-motion safe. Player headshots/team logos use the CSS-only
fallback (shared.headshot_html) -- no JS, a 404 just shows the team logo.
"""

import pandas as pd
import streamlit as st

import shared
from shared import _UTC_STAMP

import leagues

import awards

st.set_page_config(page_title="NBA + WNBA Analytics", page_icon="🏀",
                   layout="wide")

shared.inject_css()
st.title("🏀 NBA + WNBA Analytics")
st.caption(
    "Dual-league basketball analytics: WNBA (2010 → present) and NBA "
    "(2010-11 → present) through one pipeline, with player projections, a "
    "measured track record, daily projection snapshots and a lineup "
    "optimizer. Every page switches league with its NBA | WNBA tabs."
)
# Muse #17 hero proof strip: the model's real track record (same-day MAE,
# settled ledger n, WNBA coverage) plus the data-freshness badge.
shared.render_proof_strip()
# (WNBA banner callout removed per Muse #20: the league tabs carry that story.)

# ---------------------------------------------------------------------------
# Sidebar: one season selector per league + both inventories + freshness
# ---------------------------------------------------------------------------

with st.sidebar:
    st.markdown("### Settings")
    # ?season= deep link: preselect it in the selector whose label set
    # contains it; the other league falls back to its default (the newest
    # season with collected games) instead of crashing or inventing a year.
    deep_season = st.query_params.get("season") or ""
    seasons: dict = {}
    season_options: dict = {}
    for league in ("nba", "wnba"):
        options = shared.season_options(league)
        season_options[league] = options
        index = (options.index(deep_season) if deep_season in options
                 else (shared.default_season_index(options, league)
                       if options else None))
        newest = options[0] if options else "?"
        oldest = options[-1] if options else "?"
        seasons[league] = st.selectbox(
            f"Season ({leagues.display(league)})", options,
            index=index, key=f"season_{league}",
            help=f"Leads with the newest season that has collected games; "
                 f"every season from {oldest} through {newest} is selectable. "
                 f"Deep link: ?season={newest}&league={league}.",
        )
    # The reader's local 'today' line lives in the hero strip, not here:
    # it is page context, not a setting, and the sidebar burying it made
    # "what's on today" easy to miss.
    st.markdown("---")
    shared.sidebar_inventory([
        (league, shared.load_games_by_season(league), season_options[league])
        for league in ("nba", "wnba")
    ])
    with st.expander("📈 Model & History"):
        _shown = False
        for _lg in ("wnba", "nba"):
            _m = shared.load_metrics(_lg)
            _single, _naive = (_m.get("single_stage", {}),
                               _m.get("naive_baseline", {}))
            if _single and _naive:
                _shown = True
                _beats = "beats" if (_single.get("mae", 1)
                                     < _naive.get("mae", 0)) else "trails"
                st.caption(
                    f"{leagues.display(_lg)} — "
                    f"{_m.get('validation_season', '—')}: model "
                    f"{_single.get('mae', float('nan')):.3f} MAE vs naive "
                    f"{_naive.get('mae', float('nan')):.3f}: model {_beats} "
                    "the baseline (trained on that league's box scores; full "
                    f"validation: models/{'metrics.json' if _lg == 'nba' else 'metrics_wnba.json'})."
                )
        if _shown:
            st.caption(
                "Projection caveat: an availability signal (games played "
                "in the last 5, read only from PRIOR box scores) feeds "
                "every projection, so a player ramping up or missing "
                "games carries that context instead of his old form "
                "unchecked."
            )
            st.caption(
                "Both leagues carry their own projection model and share the "
                "same snapshot/track-record pipeline; see the Projection "
                "Accuracy page for live settled results, calibration and "
                "backtests."
            )
        else:
            st.caption("Model not trained yet: run `python "
                       "src/model/features.py && python "
                       "src/model/train.py` (add `--league wnba` for the WNBA).")


# ---------------------------------------------------------------------------
# One league's whole page: KPI strip + hero + the four section sub-tabs.
# Both league tabs call this with their own season; every widget key is
# league-suffixed because Streamlit renders BOTH tabs' content in one run.
# ---------------------------------------------------------------------------

def _render_league(league: str, season: str, tab_labels: list) -> None:
    display = leagues.display(league)
    # The viewer's zone, resolved once per render: every game time below
    # (today's slate, Date columns, fixture labels, the tip-off split)
    # converts into it, so a reader in New Zealand reads their own clock.
    tz = shared.viewer_tz()
    # Muse #17 home-load skeleton: on the first run for this league, show
    # skeleton bars while the page's data loads; latch so later reruns
    # (any widget interaction re-runs the script) don't repeat it.
    if not st.session_state.get(f"nba_home_loaded_{league}"):
        shared.render_skeleton(rows=3, label="Loading dashboard data…")
    awards_json = leagues.named_path("", "dashboard_awards.json", league)
    refresh_cmd = ("python src/collector/refresh_dashboard_fallbacks.py"
                   + ("" if league == "nba" else f" --league {league}"))
    snapshot_cmd = ("python src/collector/snapshot.py"
                    + ("" if league == "nba" else f" --league {league}")
                    + f" --season {season}")

    teams, teams_note = shared.load_teams(league)

    # -------------------------------------------------------------------------
    # Page data (feeds the hero line and the KPI strip)
    # -------------------------------------------------------------------------

    games, sched_note = shared.load_schedule(season, league)
    awards_payload, awards_note = shared.load_awards(season, league)
    games_counts = shared.load_games_by_season(league)

    # -------------------------------------------------------------------------
    # Hero line: the page's CONTEXT -- season pill, the reader's own 'today'
    # pill, and the consolidated data freshness -- rendered above the KPI
    # strip it frames, so the numbers below are never read unmoored from the
    # season and the clock they describe.
    # -------------------------------------------------------------------------

    # Build a consolidated freshness note that always carries a stamp
    # so the hero strip shows an age (e.g. "(2 h ago)") even when
    # serving committed fallback data.
    _freshness_notes = [
        f"Teams: {teams_note}",
        f"Schedule: {sched_note}",
        f"Awards: {awards_note}",
    ]
    _freshness_line = shared.freshness_line(*_freshness_notes)
    # Ensure there's always a parseable UTC stamp in the line for aging.
    # If the consolidated line has no stamp, prepend a stamp from the
    # most-recently-loaded committed file (dashboard_standings.json carries
    # _generated_utc).  This guarantees the hero strip shows an age
    # ("(1 d ago)") rather than an empty blank.
    if not _UTC_STAMP.search(_freshness_line):
        # Fall back to the standings stamp if available; otherwise use
        # "Now" so the age pill renders without arithmetic errors.
        _standings_payload = shared._read_fallback(
            "dashboard_standings.json", league
        )
        _standings_stamp = _standings_payload.get("_generated_utc")
        if _standings_stamp:
            _freshness_line = f"Computed {_standings_stamp}" + " · " + _freshness_line
        else:
            _freshness_line = "Computed now" + " · " + _freshness_line

    shared.hero(
        season,
        _freshness_line,
        extra=f"Today ({shared.tz_label(tz)}): {shared.local_today(tz)}",
    )
    # The first-run skeleton has served its purpose: data is loaded.
    st.session_state[f"nba_home_loaded_{league}"] = True

    # -------------------------------------------------------------------------
    # KPI strip: decision numbers only (#20)
    # -------------------------------------------------------------------------

    if not games.empty:
        finals = games[games["status"] == "STATUS_FINAL"].sort_values("date")
        rest = games[games["status"] != "STATUS_FINAL"]
        # The split follows the READER's calendar day, not the server's
        # UTC one: a 23:30Z tip is tomorrow in Auckland, and filing rows
        # by the UTC date pushed today's fixtures into the postponed bucket.
        _today = shared.local_today(tz)
        _local_day = shared.local_dates(rest["date"], tz)
        upcoming = rest[_local_day >= _today].sort_values("date")
        stale = rest[_local_day < _today]  # postponed etc.
    else:
        finals = upcoming = stale = games  # empty frames (no columns to touch)

    # KPI strip (#20 revamp): only decision-relevant numbers survive --
    # next tip-off and how many of today's games are still to come. The
    # games-collected inventory and season scoring leader tiles (vanity
    # KPIs) are cut from home; the sidebar expander still carries the
    # inventory for anyone who wants it.
    kpi_next = (shared.local_stamp(upcoming.iloc[0]["date"], tz)
                if not upcoming.empty else "—")
    next_help = ("First unplayed game of this season's schedule, on your "
                 "local clock."
                 if not upcoming.empty else
                 "No unplayed games left in this season.")
    _today_str = shared.local_today(tz)
    _today_count = 0
    if not upcoming.empty:
        _today_count = int((shared.local_dates(upcoming["date"], tz) == _today_str).sum())

    col1, col2 = st.columns(2)
    col1.metric("Next tip-off", kpi_next, help=next_help)
    col2.metric("Today's games to come", _today_count,
                help="Unplayed games on your local calendar day -- tonight's slate. "
                     "Projections and the lineup optimizer live on the Track Record / "
                     "home projection views, not the awards museum.")

    # Today's projections (#20 revamp): snapshot time + slate selector +
    # optimal lineup (optimizer.best_lineup) + projection table on HOME.
    # #21 applies expanding-window horizon bias correction to projections.
    # #24 adds 80% conformal intervals by league/horizon (walk-forward, settled rows).
    _proj_payload = shared._read_fallback("dashboard_projections.json", league) or {}
    _proj_rows = _proj_payload.get("projections") or []
    if _proj_rows:
        _gen = _proj_payload.get("_generated_utc", "?")
        with st.expander(f"🏀 Today's projections — snapshot {_gen}", expanded=True):
            # Freshness / stale-data warning (Muse #22).
            shared.source_caption(_gen)
            try:
                _age_days = (pd.Timestamp.now("UTC") - pd.to_datetime(_gen, utc=True, errors="coerce")).days
                if pd.notna(_age_days) and int(_age_days) >= 2:
                    st.warning(f"Projection snapshot is {int(_age_days)} days old (stale-data warning). Re-run the collector refresh to update.")
            except Exception:
                pass
            _bias_meta = _proj_payload.get("bias_correction") or {}
            if _bias_meta.get("applied"):
                st.caption("Projections include expanding-window horizon bias correction (out-of-sample, per horizon bucket; #21).")
            # Injury/availability flags (Muse #22) — best-effort name match.
            _inj = shared._read_fallback("dashboard_injuries.json", league) or {}
            _inj_rows = _inj.get("injuries") or []
            _inj_as_of = _inj.get("as_of") or _inj.get("_generated_utc") or "unknown"
            _inj_map = {}
            for _ir in _inj_rows:
                _nm = str(_ir.get("player_name") or "").strip().lower()
                if _nm:
                    _inj_map[_nm] = _ir
            _pdf = pd.DataFrame(_proj_rows)
            if _inj_map and "player_name" in _pdf.columns:
                def _inj_flag(name):
                    ir = _inj_map.get(str(name or "").strip().lower())
                    if not ir:
                        return "available/unknown"
                    status = ir.get("status") or ir.get("injury_status") or "flagged"
                    return str(status)
                _pdf["availability_flag"] = _pdf["player_name"].map(_inj_flag)
                st.caption(f"Injury/availability flags: source dashboard_injuries.json (as-of {_inj_as_of}); matched by player name (best-effort). Stale-data warning applies if snapshot is old.")
            else:
                _pdf["availability_flag"] = "unknown"
            _pdf["_date_only"] = pd.to_datetime(_pdf["date"], errors="coerce").dt.date
            _dates = sorted(d for d in _pdf["_date_only"].dropna().unique())
            _default_idx = 0
            _today_d = pd.Timestamp.now(tz="UTC").date()
            for _i, _d in enumerate(_dates):
                if _d >= _today_d:
                    _default_idx = _i
                    break
            _slate = st.selectbox(
                "Slate (game date, UTC)", _dates, index=_default_idx,
                key=f"proj_slate_{league}",
            ) if _dates else None
            if _slate is not None:
                _slate_df = _pdf[_pdf["_date_only"] == _slate].copy()
                _slate_df["delta_vs_naive"] = (
                    pd.to_numeric(_slate_df["projected_points"], errors="coerce")
                    - pd.to_numeric(_slate_df.get("naive_points"), errors="coerce")
                )
                # 80% conformal interval by horizon bucket (Muse #24).
                _acc = shared._read_fallback("dashboard_projection_accuracy.json", league) or {}
                _conf = _acc.get("conformal_intervals") or {}
                _q_by_bucket = _conf.get("latest_quantiles") or {}
                def _add_interval(frame: pd.DataFrame) -> pd.DataFrame:
                    los, his, labels = [], [], []
                    for _, r in frame.iterrows():
                        bucket = r.get("horizon_bucket")
                        if not bucket:
                            try:
                                gdate = pd.to_datetime(r.get("date"), utc=True).date()
                                days = (gdate - pd.Timestamp.now("UTC").date()).days
                                bucket = shared._projection_bucket(days)
                            except Exception:
                                bucket = None
                        q = _q_by_bucket.get(bucket) if bucket else None
                        p = float(pd.to_numeric(r.get("projected_points"), errors="coerce") or 0.0)
                        if q:
                            lo = max(0.0, p + float(q["q_lo"]))
                            hi = max(0.0, p + float(q["q_hi"]))
                            los.append(round(lo, 2))
                            his.append(round(hi, 2))
                            labels.append(f"{lo:.1f}-{hi:.1f}")
                        else:
                            los.append(None)
                            his.append(None)
                            labels.append(None)
                    frame = frame.copy()
                    frame["interval_80"] = labels
                    frame["interval_lo"] = los
                    frame["interval_hi"] = his
                    return frame
                _slate_df = _add_interval(_slate_df)
                # Optimal lineup from the model optimizer (2G/2F/1C/2UTIL).
                try:
                    import os as _os
                    import sys as _sys
                    _model_dir = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "src", "model")
                    if _model_dir not in _sys.path:
                        _sys.path.insert(0, _model_dir)
                    import optimizer as _optimizer
                    _pool = (_slate_df.dropna(subset=["projected_points"])
                             .drop_duplicates(subset=["player_id"], keep="first"))
                    _lineup = _optimizer.best_lineup(_pool)
                    st.markdown("**Optimal lineup (model optimizer)**")
                    st.dataframe(_lineup[["slot", "player_name", "position",
                                          "projected_points", "naive_points",
                                          "delta_vs_naive"]],
                                 hide_index=True, width="stretch")
                except Exception as _exc:  # honest empty state, never fake a lineup
                    st.caption(f"Optimal lineup unavailable for this slate ({_exc}).")
                st.markdown("**Projection table (this slate)**")
                _cov = _conf.get("overall_coverage")
                _cov_txt = f" walk-forward coverage {float(_cov):.1%} (target {float(_conf.get('target_coverage',0.8)):.0%}, n={_conf.get('n_scored')})" if _cov is not None else ""
                st.caption(
                    "80% interval = conformal residual interval by horizon bucket (expanding window, settled rows only; clipped at 0; not a guarantee)."
                    + _cov_txt + ". Typical error = live settled MAE by horizon bucket (error scale)."
                )
                _show = (_slate_df.sort_values("projected_points", ascending=False)
                         .head(25))
                _cols = ["player_name", "position", "is_home", "projected_points", "interval_80", "naive_points", "delta_vs_naive", "availability_flag"]
                st.dataframe(
                    _show[[c for c in _cols if c in _show.columns]],
                    hide_index=True, width="stretch")

    # Section sub-tabs: the caller owns the ?tab= reordering so both league
    # tabs show the requested section first (labels are identical).
    tabs = dict(zip(
        tab_labels,
        st.tabs([f"{TAB_ICONS.get(label, '')} {label}".strip()
                 for label in tab_labels]),
    ))

    # -------------------------------------------------------------------------
    # Standings
    # -------------------------------------------------------------------------

    with tabs["Standings"]:
        standings, note = shared.load_standings(season, league)
        shared.source_caption(note)
        if standings.empty:
            shared.render_empty_state(
                "No standings available",
                f"{season} has no collected games yet: no table for this season.",
            )
        else:
            played = any((r or 0) > 0
                         for r in standings.get("wins", pd.Series(dtype=int)))

            def _zone(seed):
                """Playoff / play-in / lottery glyph -- only meaningful with
                real records, so preseason (all-zero) tables get no zone
                marks. WNBA: a straight top-8 playoff field (15 franchises),
                no play-in rows."""
                if not played or pd.isna(seed):
                    return ""
                seed = int(seed)
                if league == "wnba":
                    return "🟢 " if seed <= 8 else ""
                if seed <= 6:
                    return "🟢 "
                if seed <= 10:
                    return "🟡 "
                return ""

            # Row decoration for the WHOLE table at once: both conference views
            # and the CSV export draw the same columns, so nothing can drift.
            full = standings.copy()
            full["record"] = (
                full["wins"].astype("Int64").astype(str)
                + "-"
                + full["losses"].astype("Int64").astype(str)
            )
            full["zone"] = full["playoff_seed"].map(_zone)
            # Team +/- (per-game point differential) and last-ten form:
            # signed text for the differential, blanks when ESPN omitted the
            # stat -- never a fabricated zero.
            if "differential" in full.columns:
                full["+/-"] = full["differential"].map(
                    lambda v: "" if v is None or pd.isna(v) else f"{v:+.1f}")
            if "last_ten" in full.columns:
                full["L10"] = full["last_ten"].map(
                    lambda v: "" if v is None or pd.isna(v) else str(v))
            renames = {
                "team": "Team", "win_percent": "Win%", "playoff_seed": "Seed",
                "streak": "Streak", "avg_points_for": "PF/g",
                "avg_points_against": "PA/g", "games_behind": "GB",
            }

            for conference in ("Eastern Conference", "Western Conference"):
                table = full[full["conference"] == conference].copy()
                if table.empty:
                    continue
                shared.section(f"📊 {conference}")
                table = table.sort_values(
                    "playoff_seed", na_position="last"
                ).reset_index(drop=True)
                table.index = table.index + 1
                display_table = table.rename(columns=renames)
                keep = ["zone", "Team", "record", "Win%", "GB", "Seed",
                        "Streak", "PF/g", "PA/g", "+/-", "L10"]
                display_table = display_table[
                    [c for c in keep if c in display_table.columns]]
                # GB and Win% render as NUMBERS: right-aligned next to the
                # other numeric columns, and a header click sorts
                # numerically ('12.5' after '2.5', never before it). ESPN's
                # '-' leader mark becomes the 0.0 it means; the CSV export
                # keeps the raw strings.
                if "GB" in display_table.columns:
                    display_table["GB"] = pd.to_numeric(
                        display_table["GB"].replace("-", 0.0),
                        errors="coerce").astype("Float64")
                if "Win%" in display_table.columns:
                    display_table["Win%"] = pd.to_numeric(
                        display_table["Win%"], errors="coerce").astype(
                            "Float64")
                st.dataframe(
                    display_table,
                    width="stretch",
                    column_config={
                        "zone": st.column_config.TextColumn("", width="small"),
                        "Team": st.column_config.TextColumn("Team",
                                                            width="large"),
                        "record": st.column_config.TextColumn("W-L",
                                                              width="small"),
                    },
                )
            if league == "wnba":
                st.caption("🟢 playoff field (top-8 of 15) · "
                           "+/- point differential per game · "
                           "L10 last ten games")
            else:
                st.caption("🟢 top-6 (playoff) · 🟡 play-in (7–10) · "
                           "+/- point differential per game · L10 last ten games")
            # CSV of both conferences: the same decorated columns the tables
            # show (Conference kept so a spreadsheet can filter), blanks where
            # ESPN omitted a stat -- exactly what is on screen, never zeros.
            csv = full.rename(columns=renames).rename(
                columns={"conference": "Conference"})
            csv_cols = ["Conference", "Team", "record", "Win%", "Seed", "GB",
                        "Streak", "PF/g", "PA/g", "+/-", "L10"]
            csv = csv[[c for c in csv_cols if c in csv.columns]]
            st.download_button(
                "Download standings CSV", csv.to_csv(index=False).encode("utf-8"),
                file_name=f"standings_{season}.csv", mime="text/csv",
                key=f"standings_csv_{league}",
                help="Both conferences with the columns shown above.",
            )

    # -------------------------------------------------------------------------
    # Injuries: ESPN's CURRENT report -- live-first (600s cache) with the
    # committed data/dashboard[_wnba]_injuries.json as the offline fallback.
    # The endpoint has no per-season history, so a past season says exactly
    # that instead of wearing the current report under its header.
    # -------------------------------------------------------------------------

    with tabs["Injuries"]:
        current = shared.current_season_label(league)
        if season != current:
            st.info(
                "ESPN's injury report is current-state only -- no "
                "per-season history exists, so it can't be scoped to "
                f"{season} (ESPN's current season label is {current}). "
                "This tab shows nothing rather than wearing today's "
                "rows under a past season's header."
            )
        else:
            inj, inj_note = shared.load_injuries(league)
            shared.source_caption(inj_note)
            if inj.empty:
                st.info(
                    f"No players on ESPN's current {display} injury "
                    "report -- it answers empty between seasons."
                    if inj_note.startswith("Live")
                    else "The live injury report is unreachable and no "
                         "committed report exists yet (see the source "
                         "line above)."
                )
            else:
                table = inj.copy()
                # Severity order -- Out first, then the rarer statuses,
                # then team/player inside each -- with unknown status text
                # kept and sorted last, never dropped.
                _severity = {"Out": 0, "Doubtful": 1, "Questionable": 2,
                             "Day-To-Day": 3}
                table["_order"] = (
                    table["status"].map(
                        lambda s: _severity.get(str(s), 4))
                    if "status" in table.columns else 4
                )
                table = (
                    table.sort_values(["_order", "team", "player_name"],
                                      na_position="last")
                    .drop(columns="_order").reset_index(drop=True)
                )
                table.index = table.index + 1
                # ESPN's report timestamp on the viewer's clock (the page's
                # time rule), blank when the field is missing.
                table["Updated"] = table["date"].map(
                    lambda d: shared.local_stamp(d, tz))
                out_n = int((table["status"].astype(str) == "Out").sum())
                st.dataframe(
                    table.rename(columns={
                        "player_name": "Player", "team": "Team",
                        "status": "Status", "detail": "Detail",
                    })[["Status", "Player", "Team", "Detail", "Updated"]],
                    width="stretch", hide_index=True,
                )
                st.caption(
                    f"{len(table)} players on the report ({out_n} out) · "
                    "Out first, then by status, team and player · Detail "
                    "is ESPN's report note; Updated is its timestamp on "
                    "your clock."
                )

    # -------------------------------------------------------------------------
    # Schedule & Scores: today live + the selected season's results w/ scores
    # -------------------------------------------------------------------------

    with tabs["Schedule & Scores"]:
        # 'Today' is the READER's day: the loader pulls the ESPN buckets
        # covering it and keeps the tips inside it, so a viewer in New
        # Zealand sees the slate playing on their clock (their evening is
        # the US's PREVIOUS date) instead of tomorrow's games or nothing.
        today = shared.local_today(tz)
        scoreboard, sb_note = shared.load_today_scoreboard(league, str(tz))
        shared.section("🏀 Today's games")
        if scoreboard.empty:
            off_note = (
                "The NBA offseason runs Jun–Oct; historical results and the "
                "full upcoming schedule are below." if league == "nba" else
                "The WNBA offseason runs Nov–Apr; historical results and the "
                "full upcoming schedule are below.")
            # Info block, like every other empty state on the page: during
            # the offseason this line IS the answer to "what's on today",
            # and quiet small print reads like a broken section.
            st.info(f"No games on {today}: {sb_note}. {off_note}")
        else:
            # game_id/raw UTC date are internal: the reader gets the local
            # tip-off column (zoned in the header) in their place; the
            # Status cell shows a live game's REAL period and clock
            # ('Q3 4:32') and human words otherwise (the raw STATUS_* enum
            # stays in the CSV exports -- data, not display); scores
            # render as numbers, so the columns right-align and sort
            # numerically -- blanks stay blank, never a fabricated 0.
            _slate = scoreboard.drop(columns=["game_id", "date"],
                                     errors="ignore").copy()
            for _col in ("status_period", "status_clock"):
                if _col not in _slate.columns:
                    _slate[_col] = None
            _slate["status"] = [
                shared.status_detail(s, p, c) for s, p, c in zip(
                    _slate["status"], _slate["status_period"],
                    _slate["status_clock"])]
            for _col in ("away_score", "home_score"):
                _slate[_col] = pd.to_numeric(
                    _slate[_col], errors="coerce").astype("Int64")
            _tip = f"Tip-off ({shared.tz_label(tz)})"
            st.dataframe(
                _slate.rename(columns={
                        "time": _tip, "away": "Away",
                        "home": "Home",
                        "away_score": "Away pts",
                        "home_score": "Home pts",
                        "status": "Status",
                    })[[
                        _tip, "Status", "Away", "Away pts",
                        "Home", "Home pts",
                    ]],
                width="stretch", hide_index=True,
            )
            shared.source_caption(sb_note)

        shared.section(f"📅 {season} schedule & results")
        if games.empty:
            shared.render_empty_state(
                "No collected schedule",
                f"{season} has no collected games yet: run the collector "
                f"(`{snapshot_cmd}`) to collect some.",
            )
        else:
            shared.source_caption(sched_note)
            # Toolbar: team + venue filters plus a CSV of whatever they pick.
            # Venue options depend on the team (home/away only mean something
            # relative to one), so the two selectboxes use separate keys --
            # each keeps a valid option list when the team flips back and
            # forth instead of stranding a stale value.
            f_team_c, f_venue_c, f_csv_c = st.columns([2, 2, 2])
            team_pool = set()
            for col in ("home_abbrev", "away_abbrev"):
                if col in games.columns:
                    team_pool |= set(games[col].dropna().astype(str))
            team_pick = f_team_c.selectbox(
                "Team", ["All teams"] + sorted(team_pool),
                key=f"sched_team_{league}",
                help="Shows only that team's fixtures (home or away).")
            if team_pick == "All teams":
                venue_pick = f_venue_c.selectbox(
                    "Venue", ["All", "Neutral"], key=f"sched_venue_all_{league}",
                    help="Neutral-site games only (international / relocated "
                         "arenas). Pick a team first for home/away filters.")
            else:
                venue_pick = f_venue_c.selectbox(
                    "Venue", ["All", "Home", "Away", "Neutral"],
                    key=f"sched_venue_team_{league}",
                    help=f"Relative to {team_pick}: his home games, away "
                         "games, or neutral-site games.")
            view = shared.filter_schedule_games(games, team_pick, venue_pick)
            # The filters scope the results, fixtures and the game-detail
            # picker below (same three frames, re-derived); the KPI strip
            # above already took its numbers from the unfiltered ones.
            finals = view[view["status"] == "STATUS_FINAL"].sort_values("date")
            _rest_view = view[view["status"] != "STATUS_FINAL"]
            _view_day = shared.local_dates(_rest_view["date"], tz)
            upcoming = _rest_view[_view_day >= _today].sort_values("date")
            stale = _rest_view[_view_day < _today]
            _venue_words = {"Home": "home", "Away": "away",
                            "Neutral": "neutral-site"}
            _filter_bits = ([] if team_pick == "All teams" else [team_pick]) + (
                [] if venue_pick == "All"
                else [f"{_venue_words[venue_pick]} games"])
            filter_desc = " · ".join(_filter_bits)
            if filter_desc:
                st.caption(f"{len(view):,} of {len(games):,} games · "
                           f"{filter_desc}")
            export = view.rename(columns={
                "date": "Date", "status": "Status", "neutral": "Neutral",
                "away_abbrev": "Away", "away_score": "Away pts",
                "home_abbrev": "Home", "home_score": "Home pts",
            })
            export_cols = ["Date", "Status", "Neutral", "Away", "Away pts",
                           "Home", "Home pts"]
            export = export[[c for c in export_cols if c in export.columns]]
            f_csv_c.download_button(
                "Download schedule CSV", export.to_csv(index=False).encode("utf-8"),
                file_name=f"{season}_schedule.csv", mime="text/csv",
                key=f"schedule_csv_{league}",
                help="Every fixture the filters above select, with its status.",
            )
            if not upcoming.empty:
                # Season in progress (or not started): scores of what's played
                # plus the next fixtures. Historical leftovers (postponed rows
                # never replayed) are counted in the caption, not listed.
                if not finals.empty:
                    recent = finals.sort_values(
                        "date", ascending=False).head(15).copy()
                    recent["day"] = shared.local_dates(recent["date"], tz)
                    recent["matchup"] = (
                        recent["away_abbrev"] + " @ " + recent["home_abbrev"]
                        + " · " + recent["away_score"].astype(str)
                        + ":" + recent["home_score"].astype(str)
                    )
                    st.markdown("**Most recent results**")
                    st.dataframe(
                        recent[["day", "matchup"]].rename(
                            columns={"day": "Date",
                                     "matchup": "Matchup (away : home)"}
                        ),
                        width="stretch", hide_index=True,
                    )
                nxt = upcoming.head(25).copy()
                # Upcoming rows carry the TIP time, not just the day: what
                # a reader needs is when it starts on their clock.
                nxt["day"] = shared.local_dates(nxt["date"], tz, with_time=True)
                nxt["matchup"] = nxt["away_abbrev"] + " @ " + nxt["home_abbrev"]
                st.markdown("**Upcoming**")
                st.dataframe(
                    nxt[["day", "matchup"]].rename(
                        columns={"day": f"Tip-off ({shared.tz_label(tz)})",
                                 "matchup": "Matchup"}
                    ),
                    width="stretch", hide_index=True,
                )
                extra = (f" · {len(stale):,} postponed/canceled rows"
                         if not stale.empty else "")
                st.caption(
                    f"{len(finals):,} final · {len(upcoming):,} upcoming "
                    f"({view['game_id'].nunique():,} total){extra}: showing the "
                    "15 most recent results and the next 25 fixtures."
                )
            elif not finals.empty:
                # Finished season: the full schedule, every completed game with
                # its score (chronological; the dataframe header sorts too --
                # numerically, now that the scores are numbers on screen).
                table = finals.copy()
                table["Date"] = shared.local_dates(table["date"], tz)
                for _col in ("away_score", "home_score"):
                    table[_col] = pd.to_numeric(
                        table[_col], errors="coerce").astype("Int64")
                table = table.rename(columns={
                    "away_abbrev": "Away", "away_score": "Away pts",
                    "home_abbrev": "Home", "home_score": "Home pts",
                })
                st.markdown("**Final scores (every completed game)**")
                st.dataframe(
                    table[["Date", "Away", "Away pts", "Home", "Home pts"]],
                    width="stretch", hide_index=True,
                )
                extra = (f" · {len(stale):,} postponed/canceled rows excluded"
                         if not stale.empty else "")
                st.caption(
                    f"{len(finals):,} games, all final ({season} complete)"
                    f"{extra}: chronological; click a column header to sort."
                )
            elif filter_desc:
                st.caption(f"No games match {filter_desc} in {season}.")
            else:
                st.caption(
                    f"No completed or upcoming games in {season}"
                    + (f": {len(stale):,} postponed/canceled rows only."
                       if not stale.empty else "."))

            # -----------------------------------------------------------------
            # Postseason: playoffs + play-in, clearly labeled and sourced from
            # data/postseason*/ (its OWN tree, separate from schedules/) so
            # standings, leaders, GOAT and the model stay regular-season-only.
            # Same team/venue filters as the results above, its own CSV, and
            # an honest empty state for a bracket that doesn't exist yet.
            # -----------------------------------------------------------------
            shared.section(f"🏆 {season} postseason")
            post, post_note = shared.load_postseason_schedule(season, league)
            post_view = shared.filter_schedule_games(post, team_pick,
                                                     venue_pick)
            post_finals = (post_view[post_view["status"] == "STATUS_FINAL"]
                           if not post_view.empty else post_view)
            post_upcoming = (post_view[post_view["status"] != "STATUS_FINAL"]
                             if not post_view.empty else post_view)
            if post.empty:
                st.caption(
                    f"No postseason schedule for {season}: the bracket does "
                    "not exist until the regular season ends, or it has not "
                    f"been collected yet (`{snapshot_cmd}`).")
            elif post_view.empty:
                st.caption(f"No postseason games match {filter_desc} "
                           f"in {season}.")
            else:
                shared.source_caption(post_note)
                table = post_view.copy().sort_values("date")
                table["Date"] = shared.local_dates(table["date"], tz)
                table["Status"] = table["status"].map(shared.status_label)
                for _col in ("away_score", "home_score"):
                    table[_col] = pd.to_numeric(
                        table[_col], errors="coerce").astype("Int64")
                table = table.rename(columns={
                    "away_abbrev": "Away", "away_score": "Away pts",
                    "home_abbrev": "Home", "home_score": "Home pts",
                })
                _cols = ["Date", "Status", "Away", "Away pts",
                         "Home", "Home pts"]
                _groups = shared.postseason_round_groups(table)
                if _groups is None:
                    st.dataframe(table[_cols], width="stretch",
                                 hide_index=True)
                else:
                    # Bracket order: each round its own labeled table --
                    # rows keep their date order inside the group, and a
                    # round the collector could not label stays visibly
                    # unassigned instead of merging into another round.
                    for _round_label, _sub in _groups:
                        st.markdown(f"**{_round_label}**")
                        st.dataframe(_sub[_cols], width="stretch",
                                     hide_index=True)
                post_export = post_view.rename(columns={
                    "date": "Date", "status": "Status", "neutral": "Neutral",
                    "round": "Round",
                    "away_abbrev": "Away", "away_score": "Away pts",
                    "home_abbrev": "Home", "home_score": "Home pts",
                })
                post_export = post_export[[
                    c for c in ("Date", "Status", "Round", "Neutral", "Away",
                                "Away pts", "Home", "Home pts")
                    if c in post_export.columns]]
                st.download_button(
                    "Download postseason CSV",
                    post_export.to_csv(index=False).encode("utf-8"),
                    file_name=f"{season}_postseason.csv", mime="text/csv",
                    key=f"postseason_csv_{league}",
                    help="Playoffs and play-in fixtures the filters above "
                         "select, with their round, scores and status.",
                )
                st.caption(
                    f"{len(post_finals):,} final · {len(post_upcoming):,} "
                    f"upcoming ({post_view['game_id'].nunique():,} total) · "
                    "playoffs + play-in: not part of standings, leaders, "
                    "GOAT or the projection model, which stay "
                    "regular-season-only.")

            # NBA-app-style fixture detail: pick ANY game of the season
            # (regular or postseason, final or upcoming) for its box score +
            # full play-by-play, or the tip-off/TV/venue of a game not played
            # yet -- fetched live from ESPN's summary endpoint (cached 15
            # min), because the committed schedule carries scores but not
            # per-player lines or PBP. Postseason labels carry a (PO) mark.
            shared.section("📋 Game detail: box score & play-by-play")
            labels: list = []
            game_ids: list = []
            seen: set = set()
            detail_frames = ((finals, True, False),
                             (post_finals, True, True),
                             (upcoming, False, False),
                             (post_upcoming, False, True))
            for frame, is_final, is_post in detail_frames:
                if frame.empty:  # also skips a season with no postseason file
                    continue
                for row in frame.sort_values(
                        "date", ascending=not is_final).itertuples():
                    if is_final:
                        day = shared.local_stamp(row.date, tz, "%Y-%m-%d")
                        label = (f"{day} · {row.away_abbrev} {row.away_score}"
                                 f" @ {row.home_abbrev} {row.home_score}")
                    else:
                        when = shared.local_stamp(row.date, tz)
                        label = (f"{when} · {row.away_abbrev} "
                                 f"@ {row.home_abbrev}")
                    if is_post:
                        label += " (PO)"
                    if label in seen:
                        label = f"{label} · {row.game_id}"
                    seen.add(label)
                    labels.append(label)
                    game_ids.append(str(row.game_id))
            if not labels:
                st.caption(f"No fixtures match {filter_desc} for {season}."
                           if filter_desc else
                           "No fixtures listed for this season yet.")
            else:
                pick = st.selectbox(
                    "Fixture", labels, index=0, key=f"fixture_{league}",
                    help="Box score and play-by-play (final or in progress), "
                         "tip-off, TV and venue (upcoming). Live from ESPN, "
                         "cached 15 minutes.")
                meta, box_rows, plays, note = shared.load_game_summary(
                    game_ids[labels.index(pick)], league)
                shared.source_caption(note)
                if meta:
                    away = meta.get("away_abbrev") or "?"
                    home = meta.get("home_abbrev") or "?"
                    if box_rows:
                        # Whichever state the game is in: the summary
                        # endpoint ships the box score + PBP for finals
                        # AND games in progress, so a live game renders its
                        # live box -- the status word rides the matchup
                        # line so a half-played game never reads final.
                        header = (f"**{away} "
                                  f"{shared.fmt_score(meta.get('away_score'))}"
                                  f" @ {home} "
                                  f"{shared.fmt_score(meta.get('home_score'))}"
                                  "**")
                        if meta.get("status") != "STATUS_FINAL":
                            header += (f" · {shared.status_label(meta.get('status'))}")
                        st.markdown(header)
                        shared.render_box_sides(pd.DataFrame(box_rows), meta)
                        shared.render_play_by_play(plays, league)
                    else:
                        when = shared.local_stamp(meta.get("date"), tz)
                        status = shared.status_label(meta.get("status"))
                        parts = [f"**{away} @ {home}**", when, status]
                        if meta.get("venue"):
                            parts.append(str(meta["venue"]))
                        parts.extend(meta.get("airings") or [])
                        st.markdown(" · ".join(p for p in parts if p))
                        st.caption("No box score until this game is played: "
                                   "the collector stores it as a final result.")

    # -------------------------------------------------------------------------
    # Rest & back-to-back edge: season-level scheduling context at the END
    # of the Schedule tab (the per-game views above stay first). The sample
    # selector exists because one mid-season stretch of back-to-backs is far
    # too thin to read anything into.
    # -------------------------------------------------------------------------

    with tabs["Schedule & Scores"]:
        shared.section("😴 Rest & back-to-back edge")
        _seasons = shared.schedule_seasons(league)
        if len(_seasons) < 2:
            st.caption(
                "Not enough committed schedules to measure rest yet -- a "
                "rest interval needs the team's own previous game to "
                "compare against.")
        else:
            _ranges = {
                "Current season": _seasons[-1:],
                "Last 3 seasons": _seasons[-3:],
                "Last 5 seasons": _seasons[-5:],
                "All seasons": _seasons,
            }
            _pick = st.radio(
                "Sample", list(_ranges), horizontal=True,
                key=f"rest_range_{league}",
                help="Days off are measured between a team's own "
                     "consecutive games inside each season; every number "
                     "is a real final from the schedule files.")
            rest_df, rest_note = shared.rest_edge(
                tuple(_ranges[_pick]), league)
            st.caption(
                "Team win rate and average point margin by days off between "
                "a team's own consecutive games (calendar days from the "
                "schedule's UTC kickoff stamps; the first game of each "
                "season is excluded -- there is no prior game to measure "
                "rest against). Back-to-back means 0 days off. "
                "Regular-season finals only. This is an observed "
                "association across the stated sample, NOT causation and "
                "NOT a prediction for any specific game: schedule "
                "strength, load management and tanking all move these "
                "numbers. " + rest_note)
            if not rest_df.empty:
                st.dataframe(
                    rest_df.rename(columns={
                        "rest": "Rest", "team_games": "Team-games",
                        "win_rate": "Win %", "avg_margin": "Avg margin"}),
                    width="stretch", hide_index=True)

        # Projection accuracy: the ledger settles each stored projection
        # against the real final once the box score exists, so the model's
        # error is measured here instead of assumed. Same section pattern
        # as above -- and the weights are read from the file, never
        # restated from memory.
        shared.section("🎯 Projection accuracy (projected vs final)")
        proj_rows, proj_meta, proj_note = shared.load_projection_accuracy(
            season, league)
        _weights = proj_meta.get("weights") or {}
        _weight_text = " ".join(
            f"{v:+g}·{k}" for k, v in _weights.items()) or "—"
        st.caption(
            "How good the near-term projections actually are, measured "
            "instead of assumed: every stored projection is settled "
            "against the real final once its game's box score exists, "
            "grouped by how many days before the game it was made. The "
            "target is fantasy points under the default points-league "
            f"line ({_weight_text}); a did-not-play row scores its real "
            "0. Bias = mean(actual − projected), so a negative bias means "
            "the model under-projects on average; MAE and RMSE are in "
            "points. Players projected but absent from the box score are "
            "counted, never scored as 0. " + proj_note)
        if proj_rows:
            _proj_df = pd.DataFrame(proj_rows).rename(columns={
                "bucket": "Days before the game", "n": "Settled games",
                "mae": "MAE", "bias": "Bias", "rmse": "RMSE"})
            st.dataframe(_proj_df, width="stretch", hide_index=True)
            st.caption(
                f"{proj_meta['scored']} settled player-game(s) · "
                f"{proj_meta['dnp_zero']} did-not-play zero(s) · "
                f"{proj_meta['no_player_row']} projected player(s) with no "
                f"box-score row (excluded) · {proj_meta['pending']} "
                "projection(s) still pending. Every row is a real final "
                "from the collected box scores -- an empty cell means no "
                "projection has settled in that horizon yet, never a 0.")
        else:
            st.caption(
                "No settled projections yet -- the ledger records each "
                "day's projections and fills in as games finish and their "
                "box scores are collected.")

    # -------------------------------------------------------------------------
    # Awards Ladder: MVP / ROY / DPOY / 6th Man / MIP races + season stat
    # leaders
    # -------------------------------------------------------------------------

    with tabs["Awards Ladder"]:
        shared.source_caption(awards_note)

        # Season headline: the SELECTED season's official awards off
        # ESPN's award index -- MVP, then Rookie of the Year, then Finals
        # MVP -- so the page opens on who actually won, not on a scoring
        # leader. Unconditional (an unannounced season renders honest
        # pending rows), and the stat leaders stay below the races where
        # they were.
        shared.section("🏆 Official season awards")
        official_top = shared.load_official_winners(season, league)
        st.markdown(
            shared.season_award_row_html(
                "MVP", (official_top.get("mvp") or [None])[0]),
            unsafe_allow_html=True)
        st.markdown(
            shared.season_award_row_html(
                "ROY", (official_top.get("roy") or [None])[0]),
            unsafe_allow_html=True)
        finals_top = next((r for r in shared.load_finals_mvp(league)[0]
                           if r.get("season") == season), None)
        st.markdown(shared.season_award_row_html("Finals MVP", finals_top),
                    unsafe_allow_html=True)
        st.caption(
            "Official winners from ESPN's award index for the selected "
            "season. A dash means the award isn't announced yet."
        )

        # Live in-season MVP race: only while the selected season is the
        # one being played -- a finished season's race is the committed
        # one further down (never re-fetched), and this is the page's most
        # expensive read (leaderboards + one totals call per candidate),
        # hence the 10 min cache. Movement arrows come from the committed
        # daily snapshots; the MVP trend chart below already covers the
        # trend, so it is never drawn twice.
        if season == shared.current_season_label(league):
            shared.section("👑 MVP progress tracker -- ESPN, live")
            live_rows, live_note = shared.load_live_mvp_race(season, league)
            if live_rows:
                snapshots, _ = shared.load_race_history(season, league)
                moves = shared.race_movement(snapshots, "mvp")
                for row in live_rows[:shared.LIVE_MVP_SHOW]:
                    row["player_name"] = shared.live_athlete_name(
                        int(row["player_id"]), league)
                    st.markdown(shared.race_row_html(
                        row, "mvp",
                        moves.get(int(row["player_id"]), 0), league),
                        unsafe_allow_html=True)
            else:
                st.info(live_note)
            st.caption(
                f"MVP race is homegrown math, not official {display} "
                f"voting: {awards.RACE_FORMULAS['mvp']} · {live_note}")

            # Live in-season ROY race: the same gate and look as the MVP
            # tracker above, and the same movement arrows off the committed
            # snapshots (the ROY trend chart below covers the trend, so it
            # is never drawn twice). Each candidate's profile decides the
            # draft class (one cached call that also names the row); no
            # standings call -- the ROY formula scales by nothing but the
            # games the rookie played.
            shared.section("⭐ ROY progress tracker -- ESPN, live")
            roy_rows, roy_note = shared.load_live_rookie_race(season, league)
            if roy_rows:
                snapshots, _ = shared.load_race_history(season, league)
                moves = shared.race_movement(snapshots, "roy")
                for row in roy_rows[:shared.LIVE_ROY_SHOW]:
                    st.markdown(shared.race_row_html(
                        row, "roy",
                        moves.get(int(row["player_id"]), 0), league),
                        unsafe_allow_html=True)
            else:
                st.info(roy_note)
            st.caption(
                f"{awards.RACE_LABELS['roy']} is homegrown math, not "
                f"official {display} voting: {awards.RACE_FORMULAS['roy']}"
                f" · {roy_note}")

        # Finals MVP calculator: the season MVP formula on the selected
        # season's Finals series, beside the same official winner the
        # headline just showed -- formula vs award, one glance. Live ESPN
        # box scores (15 min cache), so it also tracks the series WHILE it
        # is played (the series block names the Finals mid-series); an
        # honest info row when the Finals isn't in the record yet or ESPN
        # is unreachable, never a guess.
        shared.section("🏆 Finals MVP calculator -- official vs formula")
        fmvp_rows, fmvp_info, fmvp_note = shared.load_finals_series(
            season, league)
        if fmvp_rows:
            official = ([finals_top]
                        if (finals_top or {}).get("player_name") else [])
            st.markdown(shared.official_vs_algo_row_html(
                "finals_mvp", official, fmvp_rows[0]),
                unsafe_allow_html=True)
            for row in fmvp_rows[:shared.FINALS_MVP_FORMULA_SHOW]:
                st.markdown(shared.race_row_html(
                    row, "finals_mvp", league=league),
                    unsafe_allow_html=True)
        else:
            st.info(fmvp_note)
        st.caption(
            f"Formula (homegrown math, not official voting): "
            f"{awards.FINALS_MVP_FORMULA}")
        if fmvp_rows:
            st.caption(
                f"Series: {fmvp_info['standings']} · Qualifier: appeared in "
                f"at least {fmvp_info['min_gp']} of the series' "
                f"{fmvp_info['games']} games · "
                f"Source: {shared.localize_note(fmvp_note)}"
                f"{shared.freshness_age(fmvp_note)}")

        if not awards_payload.get("races"):
            if int(games_counts.get(season) or 0):
                st.info(
                    "No award data yet: the races are computed from collected "
                    f"box scores (`{refresh_cmd}`) "
                    f"and committed as data/{awards_json}."
                )
            else:
                st.info(
                    f"{season} has no collected games yet: the races and stat "
                    "leaders appear once the season starts."
                )
        else:
            races = awards_payload.get("races") or {}
            # Daily race snapshots feed the ladders' movement arrows (rank
            # delta between the last two snapshots) and the MVP trend below.
            snapshots, race_note = shared.load_race_history(season, league)
            moves = {key: shared.race_movement(snapshots, key) for key in races}
            # The ESPN-vs-app split, named: the live ESPN trackers sit at
            # the top of the tab; everything under this header is computed
            # HERE from collected box scores (the five race ladders below).
            shared.section("🧮 Calculated races -- the app's own math")
            col_l, col_r = st.columns(2)

            def _race(key: str) -> None:
                """One race block: section header, top rows, formula caption."""
                shared.section(f"{awards.RACE_EMOJI.get(key, '')} "
                               f"{awards.RACE_LABELS.get(key, key)}")
                rows = races.get(key) or []
                if not rows:
                    if key == "roy" and key not in races:
                        # Only the ROY race can be absent from a payload
                        # (rookie identities need the all-history index):
                        # it says what is missing instead of pretending a
                        # qualifier gap.
                        st.caption(
                            "No ROY race in this build: rookie identities "
                            "come from the all-history index (ESPN debut "
                            "records), which no refresh has landed yet -- "
                            "the box scores alone can't say who a rookie is."
                        )
                    elif key == "mip":
                        season_label = str(awards_payload.get("season", ""))
                        prev = (awards_payload.get("prev_season")
                                or awards.previous_season(season_label, league))
                        st.caption(
                            f"No MIP race yet: it compares against {prev}, "
                            "whose box scores this refresh didn't collect "
                            "(the daily run gathers the current season)."
                        )
                    else:
                        st.caption(
                            f"No qualifiers yet: needs ≥"
                            f"{awards_payload.get('min_games', '?')} GP."
                        )
                for row in rows:
                    pid = int(row.get("player_id") or 0)
                    st.markdown(
                        shared.race_row_html(
                            row, key, (moves.get(key) or {}).get(pid, 0),
                            league),
                        unsafe_allow_html=True)
                st.caption(
                    f"{awards.RACE_LABELS.get(key, key)} is homegrown math, "
                    f"not official {display} voting: "
                    f"{awards.RACE_FORMULAS.get(key, '')}"
                )
                if key == "roy" and key in races:
                    # The score's math is the formula above; WHO counts as
                    # a rookie is a data question, so it gets its own line:
                    # the committed race reads ESPN debut records, and the
                    # live tracker confirms with ESPN's draft class.
                    st.caption(
                        "Rookie identity: first season in the league per "
                        "ESPN career debut records (the live tracker above "
                        "confirms with ESPN's draft class). A rookie not "
                        "yet in the all-history index joins the race once "
                        "he is."
                    )

            with col_l:
                _race("mvp")
                _race("sixth_man")
                _race("roy")
            with col_r:
                _race("dpoy")
                _race("mip")

            # Score-over-time for ANY of the five races behind one
            # selector: the daily snapshots carry every race, so the
            # trend you want is a click away instead of two hardcoded
            # charts (MVP + ROY only). With fewer than two snapshots
            # carrying the SELECTED race there is no line to draw --
            # the caption says what is missing instead of a one-point
            # chart (never a fabricated flat line).
            shared.section("📈 Race trend")
            trend_key = st.radio(
                "Race", ["mvp", "dpoy", "sixth_man", "mip", "roy"],
                horizontal=True, key=f"trend_race_{league}",
                format_func=lambda k: (
                    f"{awards.RACE_EMOJI.get(k, '')} "
                    f"{awards.RACE_LABELS.get(k, k).removesuffix(' race')}"
                ).strip(),
            )
            trend_label = awards.RACE_LABELS.get(
                trend_key, trend_key).removesuffix(" race")
            trend = (shared.race_trend_figure(snapshots, trend_key)
                     if trend_key in races else None)
            if trend is not None and trend.data:
                st.plotly_chart(trend, width="stretch",
                                config=shared.CHART_CONFIG)
                st.caption(
                    f"{trend_label} score across {race_note}: the top "
                    f"{shared.RACE_TREND_TOP} of the latest snapshot, and the "
                    "ladder arrows compare its last two. "
                    "refresh_dashboard_fallbacks.py records one snapshot per "
                    "daily run.")
            elif trend is None:
                st.caption(
                    f"No {trend_label} trend: this build carries no "
                    f"{trend_label} race -- the ladder above says what is "
                    "missing.")
            else:
                st.caption(
                    f"{trend_label} race trend: {race_note} -- a line and "
                    "the ladders' rank arrows need at least two snapshots.")

            # Official vs algorithm: each race's homegrown #1 next to the
            # season's ACTUAL award winner from ESPN's award index -- a
            # transparent scorecard, not official voting on either side.
            shared.section("⚖️ Official vs algorithm winners")
            official_here = shared.load_official_winners(season, league)
            for race_key in ("mvp", "dpoy", "sixth_man", "mip", "roy"):
                st.markdown(
                    shared.official_vs_algo_row_html(
                        race_key, official_here.get(race_key) or [],
                        (races.get(race_key) or [None])[0]),
                    unsafe_allow_html=True)
            st.caption(
                "Official winner: ESPN's award index; algorithm winner: "
                "the homegrown race's #1 above (transparent formula, "
                "not official voting). ✓ same player, ✗ different, "
                "dash not announced yet."
            )

            shared.section("📈 Season stat leaders")
            leaders_by_stat = awards_payload.get("leaders") or {}
            stat_keys = [k for k in awards.STAT_CATEGORIES
                         if k in leaders_by_stat] or list(leaders_by_stat)
            if not stat_keys:
                st.caption(
                    f"No qualified leaders yet: needs ≥"
                    f"{awards_payload.get('min_games', '?')} GP."
                )
            else:
                stat = st.radio(
                    "Category", stat_keys, horizontal=True,
                    key=f"awards_stat_cat_{league}",
                    format_func=lambda k: (f"{awards.STAT_LABELS.get(k, k)} "
                                           f"({awards.STAT_ABBR.get(k, k)})"),
                )
                stat_rows = leaders_by_stat.get(stat) or []
                if not stat_rows:
                    st.caption(
                        f"No qualified {awards.STAT_LABELS.get(stat, stat).lower()} "
                        f"leaders yet: needs ≥{awards_payload.get('min_games', '?')} "
                        "GP."
                    )
                for row in stat_rows:
                    st.markdown(shared.leader_row_html(row, stat, league),
                                unsafe_allow_html=True)
                st.caption(
                    "Per-game rate (the fair cross-pace comparison) among players "
                    f"with ≥{awards_payload.get('min_games', '?')} GP · "
                    f"{awards_payload.get('season', '—')}. Totals shown for context; "
                    "FG/3P splits + FG% come straight from the collected box scores."
                )

        # Who's hot: each player's RECENT Game Score against his OWN
        # season mean. Committed by refresh_dashboard_fallbacks.py (the
        # app cannot scan ~2,000 raw box-score files), so every number
        # and threshold below comes from the file -- nothing hardcoded
        # that could drift from the collector's math.
        hot_rows, hot_meta, hot_note = shared.load_hotform(season, league)
        hot_season = str(hot_meta.get("season") or "")
        if hot_season and hot_season != str(season):
            # Honest shortfall: the board exists but tracks another
            # season (the selector is on a finished one). Never show
            # it under this label.
            st.caption(hot_note)
        elif not hot_rows:
            shared.section("🔥 Hot form (recent vs season)")
            st.caption(
                f"{hot_note} — nobody has met the sample floor yet "
                f"(≥{hot_meta.get('min_gp', '?')} games played and "
                f"≥{hot_meta.get('min_window', '?')} inside the "
                f"{hot_meta.get('window', '?')}-game window)."
            )
        else:
            shared.section("🔥 Hot form (recent vs season)")
            for i, row in enumerate(hot_rows, start=1):
                st.markdown(shared.hotform_row_html(
                    {**row, "rank": i}, league),
                    unsafe_allow_html=True)
            window = hot_meta.get("window", "?")
            st.caption(
                f"Mean Game Score over each player's last up-to-{window} "
                f"games vs his own season mean (the ▲/▼ is that "
                "self-difference, not a league ranking) · "
                f"≥{hot_meta.get('min_gp', '?')} GP and "
                f"≥{hot_meta.get('min_window', '?')} games in the window "
                f"to qualify · top {hot_meta.get('top', '?')} shown · "
                f"{hot_meta.get('formula', 'Game Score')} · {hot_note}"
            )

        # Official Finals MVP tracker: ESPN's own award index (official
        # history, unlike the homegrown races above) -- current season
        # first, one row per season the award exists, pending until the
        # winner is announced.
        shared.section("🏆 Finals MVP")
        finals_rows, finals_note = shared.load_finals_mvp(league)
        if not [r for r in finals_rows if not r.get("pending")]:
            shared.render_empty_state(
                "No Finals MVP seasons in the committed index yet",
                f"regenerate it with `{refresh_cmd}`.",
            )
        # The headline above already carries the SELECTED season's row --
        # the index covers the seasons around it, never the same fact
        # twice in one tab.
        others = [r for r in finals_rows
                  if str(r.get("season")) != str(season)]
        for row in others[:shared.FINAL_MVP_SHOW]:
            st.markdown(shared.finals_mvp_row_html(row, league),
                        unsafe_allow_html=True)
        if len(others) > shared.FINAL_MVP_SHOW:
            st.caption(f"Showing the {shared.FINAL_MVP_SHOW} most recent "
                       f"of {len(finals_rows)} seasons ({season} itself "
                       "is in the headline above): the award index "
                       "carries the full history.")
        st.caption(finals_note)

    # -------------------------------------------------------------------------
    # Court View: the stat race's leaders on a real court formation
    # -------------------------------------------------------------------------

    with tabs["Court View"]:
        shared.source_caption(awards_note)
        if not awards_payload.get("leaders"):
            if int(games_counts.get(season) or 0):
                shared.render_empty_state(
                    "No committed leader data yet",
                    f"run `{refresh_cmd}` where collected box scores exist.",
                )
            else:
                shared.render_empty_state(
                    f"{season} has no collected games yet",
                    "Court View needs leaders from a played season.",
                )
        else:
            leaders_by_stat = awards_payload.get("leaders") or {}
            stat_keys = [k for k in awards.STAT_CATEGORIES
                         if k in leaders_by_stat] or list(leaders_by_stat)
            stat = st.radio(
                "Category", stat_keys, horizontal=True,
                key=f"court_stat_{league}",
                format_func=lambda k: (f"{awards.STAT_LABELS.get(k, k)} "
                                       f"({awards.STAT_ABBR.get(k, k)})"),
            )
            rows = leaders_by_stat.get(stat) or []
            if not rows:
                st.caption(
                    f"No qualified {awards.STAT_LABELS.get(stat, stat).lower()} "
                    f"leaders yet: needs ≥{awards_payload.get('min_games', '?')} "
                    "GP."
                )
            else:
                shared.render_court(
                    rows,
                    shared.load_positions(league),
                    stat,
                    int(awards_payload.get("min_games") or 8),
                    str(awards_payload.get("season", "—")),
                    league,
                )
            st.caption(
                "Formation 2 G · 2 F · 1 C mirrors a traditional starting "
                "lineup (the backend optimizer lives in "
                "src/model/optimizer.py and runs on both leagues' "
                "projections); PG/SG land in G and SF/PF in F.")


# ?league= deep link: shared.league_tabs() renders the requested league
# FIRST (st.tabs has no programmatic selection; the other keeps its
# pinned position) -- same pattern as the ?tab= section reorder below.
league_tabs = shared.league_tabs()

# ?tab= deep link: the section labels are identical inside both league tabs,
# so one reorder serves both (requested section first, pinned default after).
# The landing section is today's slate: Schedule & Scores leads, then the
# standings, the injuries, the ladder and the court (?tab= reorders either
# way).
tab_labels = ["Schedule & Scores", "Standings", "Injuries",
              "Awards Ladder", "Court View"]
# Icons are DISPLAY-only: the ?tab= deep link and the tabs dict inside
# _render_league both keep matching the PLAIN names, so ?tab=Court View
# still works after the labels gain an emoji.
TAB_ICONS = {"Schedule & Scores": "📅", "Standings": "📊",
             "Injuries": "🩹", "Awards Ladder": "🏆", "Court View": "🏟️"}
deep_tab = st.query_params.get("tab") or ""
if deep_tab in tab_labels:
    tab_labels = [deep_tab] + [label for label in tab_labels
                               if label != deep_tab]

with league_tabs["NBA"]:
    _render_league("nba", seasons["nba"], tab_labels)

with league_tabs["WNBA"]:
    _render_league("wnba", seasons["wnba"], tab_labels)

# Corrupt-fallback warnings ride at the very END: all content first, then
# at most one warning per broken file (a clean run shows none -- the app's
# only st.warning()s, collected while the page rendered).
shared.render_fallback_warnings()

# Muse #17 shared footer (GitHub repo + AI Lounge).
shared.render_footer()
