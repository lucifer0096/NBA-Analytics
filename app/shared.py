"""Shared data loading for every dashboard page: LIVE-first from ESPN's free
APIs, falling back to the committed data/dashboard_*.json copies exactly when
the API is unreachable (Streamlit Cloud, offline dev, ESPN outage) -- the same
60s-cache + fallback contract as FPL-Analytics' shared.py.

Why the fallbacks exist at all: data/raw/ is gitignored (it's ~20k regenerable
files) and Streamlit Cloud can't run the collector, so refresh_dashboard_
fallbacks.py commits the small stable copies the tabs actually read. Every
fallback carries its own _generated_utc, which this module surfaces via
data_age_note() so the UI can say "live" vs "as of <time>" honestly instead
of implying freshness it doesn't have.
"""

import html
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
PROCESSED_DIR = DATA_DIR / "processed"

sys.path.insert(0, str(REPO_ROOT / "src" / "collector"))
sys.path.insert(0, str(REPO_ROOT / "src" / "model"))

import espn_api  # noqa: E402
import leagues  # noqa: E402

# --- Live-fetch circuit breaker (dashboard process only) -------------------
# First paint used to stack every loader's ESPN timeout serially: with a
# hanging network each live-first loader burned the full 20s urlopen timeout
# before falling back (16 calls on the home page measured 2026-12-28 -- at a
# real 20s timeout that is a 120s+ hang, issue #15). The dashboard now caps
# each live attempt at 10s and, after the first TIMEOUT, skips further live
# attempts for 120s so the remaining loaders fall back to the committed
# snapshots immediately. Only timeouts trip it: instant failures (offline
# deploy, DNS) already fall back fast, and a slow-but-successful ESPN is
# never penalised. The collector never imports this module (it calls
# espn_api directly in its own process), so collector cadence/timeouts are
# untouched. Tests that monkeypatch espn_api._get_json replace this wrapper
# outright, which is exactly the instant-failure path they intend.
_LIVE_CIRCUIT_OPEN_UNTIL = 0.0
_DASHBOARD_LIVE_TIMEOUT = 10
_LIVE_CIRCUIT_SECONDS = 120
_original_get_json = espn_api._get_json


def _get_json_with_circuit(url: str, timeout: int = 20) -> dict:
    # (see the idempotent-wrap note below the definition)
    global _LIVE_CIRCUIT_OPEN_UNTIL
    if time.monotonic() < _LIVE_CIRCUIT_OPEN_UNTIL:
        raise OSError(
            "ESPN live fetch skipped after a recent timeout; "
            "serving committed snapshot data"
        )
    try:
        return _original_get_json(
            url, timeout=min(timeout, _DASHBOARD_LIVE_TIMEOUT)
        )
    except TimeoutError:
        _LIVE_CIRCUIT_OPEN_UNTIL = time.monotonic() + _LIVE_CIRCUIT_SECONDS
        raise
    except URLError as exc:
        # urlopen surfaces connect/read timeouts both bare and wrapped.
        if isinstance(getattr(exc, "reason", None), TimeoutError):
            _LIVE_CIRCUIT_OPEN_UNTIL = (
                time.monotonic() + _LIVE_CIRCUIT_SECONDS
            )
        raise


_get_json_with_circuit._dashboard_circuit = True  # type: ignore[attr-defined]
# Idempotent wrap: Streamlit/AppTest can re-execute module imports in one
# process. Without the guard, a reload would capture the previous wrapper
# (or a test stub) as _original_get_json and stack stale circuit state.
if not getattr(espn_api._get_json, "_dashboard_circuit", False):
    espn_api._get_json = _get_json_with_circuit

# Award display constants (STAT_LABELS/RACE_FORMULAS/...) come from the module
# that computes them, so the UI can never show a label/formula that disagrees
# with the math actually run.
import awards  # noqa: E402

# ---------------------------------------------------------------------------
# Theme + presentation helpers (the "UI pass")
#
# All CSS-only and built on Streamlit's CSS variables (primary/background/
# text colors from .streamlit/config.toml), so it stays correct if the theme
# changes, and every transition/animation is disabled under
# prefers-reduced-motion (same discipline as FPL-Analytics' UI pass).
# ---------------------------------------------------------------------------

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Manrope:wght@400;600;700;800&family=Sora:wght@600;700;800&display=swap');

:root {
  --na-gold: #F5C542;
  /* Basketball orange: the accent reads 'court', not 'generic alert red'.
     Hardwood is the arena's second mark, used only as a warm wash. */
  --na-accent: var(--primary-color, #F58426);
  --na-hardwood: #C68642;
  --na-card: color-mix(in srgb, var(--secondary-background-color) 70%, transparent);
  --na-border: color-mix(in srgb, var(--text-color) 14%, transparent);
}

html, body, [class*="css"] { font-family: "Manrope", "Segoe UI", "Roboto", sans-serif; }
h1, h2, h3, h4 { font-family: "Sora", "Segoe UI", "Roboto", sans-serif; letter-spacing: -0.01em; }

/* Gradient title: accent -> gold, theme-token based */
[data-testid="stTitle"] h1 {
  background: linear-gradient(90deg, var(--na-accent), var(--na-gold));
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  letter-spacing: -0.01em;
}

/* Hero strip under the title: season pill + source note live inside it */
.na-hero {
  display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
  padding: 12px 16px; margin: 4px 0 14px;
  border: 1px solid var(--na-border); border-radius: 14px;
  position: relative; overflow: hidden;
  background: linear-gradient(120deg,
    color-mix(in srgb, var(--na-accent) 14%, transparent),
    color-mix(in srgb, var(--na-hardwood) 7%, transparent) 45%,
    transparent 70%),
    var(--na-card);
}
/* Court markings, pure CSS, right side of the hero: hardwood plank lines,
   the three-point arc (a huge ring centred off-canvas so only its left arc
   shows), free-throw circle, lane lines, backboard and hoop. All at low
   opacity so the pills stay the reading focus. */
.na-hero::before {
  content: "";
  position: absolute; inset: 0; pointer-events: none;
  background-image:
    radial-gradient(circle, color-mix(in srgb, var(--na-accent) 45%, transparent) 4px, transparent 5px),
    linear-gradient(color-mix(in srgb, var(--text-color) 22%, transparent),
                    color-mix(in srgb, var(--text-color) 22%, transparent)),
    radial-gradient(circle, transparent 34px,
        color-mix(in srgb, var(--text-color) 11%, transparent) 35px,
        color-mix(in srgb, var(--text-color) 11%, transparent) 37px, transparent 38px),
    radial-gradient(circle, transparent 198px,
        color-mix(in srgb, var(--text-color) 9%, transparent) 199px,
        color-mix(in srgb, var(--text-color) 9%, transparent) 201px, transparent 202px),
    linear-gradient(color-mix(in srgb, var(--text-color) 9%, transparent),
                    color-mix(in srgb, var(--text-color) 9%, transparent)),
    linear-gradient(color-mix(in srgb, var(--text-color) 9%, transparent),
                    color-mix(in srgb, var(--text-color) 9%, transparent)),
    repeating-linear-gradient(0deg,
        color-mix(in srgb, var(--na-hardwood) 6%, transparent) 0 1px,
        transparent 1px 22px);
  background-repeat: no-repeat;
  background-position:
    calc(100% - 24px) 50%,
    calc(100% - 12px) 50%,
    calc(100% - 190px) 50%,
    calc(100% - 232px) 50%,
    calc(100% - 152px) calc(50% - 36px),
    calc(100% - 152px) calc(50% + 34px),
    0 0;
  background-size:
    12px 12px,
    2px 34px,
    76px 76px,
    400px 400px,
    152px 2px,
    152px 2px,
    100% 100%;
}
.na-pill {
  display: inline-block; padding: 3px 12px; border-radius: 999px;
  font-size: 0.78rem; font-weight: 700; letter-spacing: 0.06em;
  background: color-mix(in srgb, var(--na-accent) 22%, transparent);
  color: var(--text-color);
  border: 1px solid color-mix(in srgb, var(--na-accent) 45%, transparent);
}
.na-pill--gold {
  background: color-mix(in srgb, var(--na-gold) 20%, transparent);
  border-color: color-mix(in srgb, var(--na-gold) 55%, transparent);
}
.na-sub { opacity: 0.75; font-size: 0.9rem; }

/* Uppercase section labels: accent bar + air, so a long tab (the Awards
   Ladder carries 11 of them) reads as one hierarchy instead of a wall of
   equally-weighted headers. */
.na-section {
  margin: 26px 0 10px; padding-left: 10px;
  border-left: 3px solid var(--na-accent);
  font-size: 0.76rem; font-weight: 800;
  text-transform: uppercase; letter-spacing: 0.14em; opacity: 0.75;
}

/* Metric tiles: quiet fill, no boxed-card noise (the KPI row sits right
   under the hero; boxed tiles doubled the frame count on every page) */
div[data-testid="stMetric"] {
  background: color-mix(in srgb, var(--na-card) 55%, transparent);
  border: none; border-radius: 12px; padding: 12px 14px;
}

/* Tabs: accent underline on the active tab, quieter inactive ones */
[data-baseweb="tab-list"] { gap: 4px; }
[data-baseweb="tab"] {
  padding-left: 12px; padding-right: 12px;
  font-size: 0.92rem; opacity: 0.72;
}
[data-baseweb="tab"][aria-selected="true"] {
  background: transparent;
  border-bottom: 2px solid var(--na-accent);
  color: var(--text-color);
  opacity: 1;
}

/* Lineup slot chips */
.na-slot {
  display: inline-block; padding: 2px 10px; border-radius: 999px;
  font-size: 0.72rem; font-weight: 800; letter-spacing: 0.08em;
  border: 1px solid var(--na-border); background: var(--na-card);
}
.na-slot--G { color: #7EA8FF; border-color: #3B6FE0; }
.na-slot--F { color: #7FE0A8; border-color: #2E9E63; }
.na-slot--C { color: #FFB37F; border-color: #E07A2E; }
.na-slot--UTIL { color: var(--na-gold); border-color: color-mix(in srgb, var(--na-gold) 60%, transparent); }

/* Award-race + stat-leader rows (Awards Ladder, official awards, verdict
   rows -- every ladder on the page): a calm divider list instead of one
   boxed card per row (stacked bordered cards were the single loudest
   source of clutter); hover restores the card fill so the row under the
   cursor stays findable. */
.na-race-row {
  display: flex; align-items: center; gap: 10px;
  padding: 7px 10px; border-radius: 9px; margin-bottom: 1px;
  border: 1px solid transparent;
  border-bottom-color: color-mix(in srgb, var(--text-color) 10%, transparent);
  transition: background 120ms ease, border-color 120ms ease;
}
.na-race-row:hover {
  background: var(--na-card);
  border-color: var(--na-border);
}
.na-race-row .na-rank {
  width: 34px; flex: none; text-align: center;
  font-weight: 800; opacity: 0.75;
}
.na-race-row .na-rbody { flex: 1; min-width: 0; }
.na-race-row .na-rname {
  font-weight: 700; display: flex; align-items: center; gap: 6px;
}
.na-race-row .na-rmeta {
  opacity: 0.7; font-size: 0.8rem; margin-top: 2px;
}
.na-race-row .na-rmeta.na-rlead {
  opacity: 0.92; font-size: 0.85rem; font-weight: 600;
}
.na-race-row .na-rscore {
  margin-left: auto; font-weight: 800; font-size: 1.05rem;
  color: var(--na-gold); white-space: nowrap;
}
.na-race-row .na-mv {
  display: block; font-size: 0.68rem; font-weight: 700;
}
.na-race-row .na-up { color: #7FE0A8; }
.na-race-row .na-down { color: #FF4B2B; }

/* Player Profile: 2K/WWE-style collectible card -- dark card with a gold
   frame, centred portrait, position + number in the top-left corner and
   the career's teams top-right, uppercase name banner, the big OVR (the
   GOAT score on its documented 0-100 scale), a tale-of-the-tape spec
   panel and a stats footer. Fixed dark palette on purpose (a collectible
   card looks like one in any theme), theme tokens where they still
   apply. */
.na-pcard {
  position: relative; overflow: hidden; padding: 14px 18px 12px;
  border: 2px solid var(--na-gold); border-radius: 14px;
  background: linear-gradient(165deg, #23232f 0%, #101016 58%, #1c1408 100%);
  color: #F2F2F5; box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}
.na-pcorner {
  position: absolute; z-index: 1; text-align: center;
  font-weight: 800; font-size: 0.78rem; line-height: 1.15;
  letter-spacing: 0.04em; color: var(--na-gold);
}
.na-pcorner--tl { top: 8px; left: 10px; }
.na-pcorner--tr { top: 8px; right: 10px; max-width: 45%; }
.na-phead { display: flex; justify-content: center; padding-top: 22px; }
.na-pname {
  display: flex; flex-wrap: wrap; align-items: center;
  justify-content: center; gap: 8px;
  font-weight: 800; font-size: 1.05rem; text-transform: uppercase;
  letter-spacing: 0.05em;
  background: linear-gradient(90deg, #7d1524, var(--na-accent) 45%, #7d1524);
  border-top: 1px solid rgba(255, 255, 255, 0.28);
  border-bottom: 1px solid rgba(255, 255, 255, 0.28);
  padding: 5px 10px; margin: 8px -18px 6px; text-align: center;
}
.na-pmeta { text-align: center; font-size: 0.76rem; opacity: 0.72; }
.na-povr {
  display: flex; align-items: baseline; justify-content: center;
  gap: 7px; margin-top: 8px;
}
.na-povr b {
  font-size: 2rem; font-weight: 800; line-height: 1; color: var(--na-gold);
}
.na-povr em { font-style: normal; font-size: 0.88rem; opacity: 0.7; }
.na-povr span {
  font-size: 0.66rem; font-weight: 700; letter-spacing: 0.14em;
  text-transform: uppercase; opacity: 0.8;
}
.na-pspec {
  display: grid; gap: 6px;
  grid-template-columns: repeat(auto-fit, minmax(84px, 1fr));
  margin-top: 10px; padding-top: 9px;
  border-top: 1px dashed rgba(245, 197, 66, 0.45);
}
.na-pspec div {
  text-align: center; min-width: 0; padding: 4px 2px;
  border: 1px solid rgba(245, 197, 66, 0.28); border-radius: 8px;
  background: rgba(255, 255, 255, 0.03);
}
.na-pspec span {
  display: block; font-size: 0.6rem; letter-spacing: 0.1em;
  text-transform: uppercase; opacity: 0.66;
}
.na-pspec b { display: block; font-size: 0.98rem; font-weight: 800; }
.na-pfoot {
  text-align: center; font-size: 0.74rem; opacity: 0.85; margin-top: 9px;
}

/* Real photos: headshot <img> over a team-logo CSS background. The fallback
   shows through when the CDN 404s -- no JS (Streamlit sanitizes onerror
   away), no broken-image icon (no alt attribute), no cropped heads
   (object-fit: contain). */
.na-shot {
  position: relative; display: inline-block; overflow: hidden;
  vertical-align: middle; flex: none;
  background-size: 78%; background-repeat: no-repeat;
  background-position: center; background-color: rgba(255, 255, 255, 0.06);
}
.na-shot img {
  display: block; width: 100%; height: 100%; object-fit: contain;
}
.na-logo {
  display: inline-block; vertical-align: middle; flex: none;
  background-size: contain; background-repeat: no-repeat;
  background-position: center;
}

/* Court View: CSS-only hardwood, slot rows, hover stat tooltips */
.na-court {
  position: relative; border-radius: 12px; padding: 16px 12px;
  border: 2px solid rgba(255, 255, 255, 0.3);
}
.na-court-head {
  position: relative; z-index: 1; text-align: center; color: #fff;
  font-size: 12px; font-weight: 700; letter-spacing: 0.06em;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.35); margin-bottom: 6px;
}
.na-court-row {
  position: relative; z-index: 1; display: flex; justify-content: center;
  gap: 14px; margin: 14px 0; flex-wrap: wrap;
}
.na-court-card {
  position: relative; width: 104px; padding: 8px 6px; text-align: center;
  background: rgba(18, 14, 10, 0.86);
  border: 1px solid rgba(255, 255, 255, 0.25); border-radius: 10px;
}
.na-court-card .na-cname {
  font-weight: 700; font-size: 0.78rem; line-height: 1.15; margin-top: 4px;
}
.na-court-card .na-cteam {
  display: flex; align-items: center; justify-content: center; gap: 4px;
  font-size: 0.7rem; opacity: 0.8; margin-top: 3px;
}
.na-court-card .na-cstat {
  font-weight: 800; color: var(--na-gold);
  font-size: 0.92rem; margin-top: 3px;
}
.na-bench-label {
  text-align: center; font-size: 11px; font-weight: 700;
  letter-spacing: 0.08em; opacity: 0.7; margin-top: 12px;
}
.na-bench {
  display: flex; justify-content: center; gap: 14px; flex-wrap: wrap;
  margin-top: 8px; padding-top: 10px;
  border-top: 1px dashed var(--na-border);
}
.na-tip {
  display: none; position: absolute; bottom: calc(100% + 8px); left: 50%;
  transform: translateX(-50%); z-index: 30;
  background: rgba(15, 15, 15, 0.97); color: #f0f0f0;
  border: 1px solid rgba(255, 255, 255, 0.15); border-radius: 8px;
  padding: 8px 10px; font-size: 10.5px; line-height: 1.5;
  text-align: left; white-space: normal; max-width: 250px;
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.4);
}
.na-tip::after {
  content: ""; position: absolute; top: 100%; left: 50%;
  transform: translateX(-50%); border: 6px solid transparent;
  border-top-color: rgba(15, 15, 15, 0.97);
}
.na-court-card:hover .na-tip { display: block; }
.na-court-link { display: contents; color: inherit; text-decoration: none; }
.na-court-card:hover .na-cname { text-decoration: underline; }

/* Captions: muted small print that GROUPS instead of stacking line after
   line at full weight -- consecutive captions pull together so a section's
   formula + source + disclaimer read as one footnote block. */
[data-testid="stCaptionContainer"] {
  opacity: 0.66; font-size: 0.78rem; line-height: 1.55;
}
[data-testid="stCaptionContainer"] + [data-testid="stCaptionContainer"] {
  margin-top: -6px;
}

/* Info/warning notes: tighter, calmer blocks */
[data-testid="stAlertContainer"] {
  padding: 10px 14px; border-radius: 10px; font-size: 0.85rem;
}

/* Tables + charts + sidebar expanders: rounded frames, no raw grid edges */
[data-testid="stDataFrame"] { border-radius: 10px; overflow: hidden; }
[data-testid="stPlotlyChart"] { border-radius: 10px; }
[data-testid="stExpander"] details { border-radius: 10px; }

/* Small screens (the responsive pass): the grids and strips already
   adapt on their own (auto-fit, flex-wrap), so this only trims fixed
   paddings and the shot-chart card width for one-column comfort.
   Audited in code, not on a device -- real-phone QA stays open. */
@media (max-width: 640px) {
  .na-hero { padding: 10px 12px; gap: 8px; }
  .na-section { margin: 20px 0 8px; }
  .na-court-card { width: 92px; }
  [data-testid="stMetric"] { padding: 10px 12px; }
  .na-race-row { padding: 6px 8px; }
}

@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; animation: none !important; }
}

/* ---- Muse UI kit (NBA #17): proof strip, freshness badge,
       friendly empty states, skeletons, shared footer ---- */
:focus-visible { outline: 3px solid var(--na-accent) !important; outline-offset: 2px; }
.na-proof-strip { display: flex; flex-wrap: wrap; gap: 10px; margin: 4px 0 16px 0; }
.na-proof-chip { border: 1px solid var(--na-border); border-radius: 999px; padding: 7px 14px; font-size: 0.82rem; font-weight: 600; background: var(--na-card); }
.na-proof-chip .na-proof-label { opacity: 0.72; font-weight: 700; text-transform: uppercase; font-size: 0.68rem; letter-spacing: 0.04em; margin-right: 6px; }
.na-fresh-badge { border-radius: 999px; padding: 7px 14px; font-size: 0.82rem; font-weight: 700; border: 1px solid color-mix(in srgb, #2E9E63 55%, transparent); background: color-mix(in srgb, #2E9E63 16%, transparent); display: inline-flex; align-items: center; gap: 7px; }
.na-fresh-badge.is-stale { border-color: rgba(181,137,0,0.7); background: rgba(181,137,0,0.20); }
.na-fresh-badge .na-fresh-dot { width: 9px; height: 9px; border-radius: 50%; background: #2E9E63; display: inline-block; }
.na-fresh-badge.is-stale .na-fresh-dot { background: #b58900; }
.na-empty-state { border: 1.5px dashed var(--na-border); border-radius: 14px; padding: 22px 18px; text-align: center; margin: 10px 0; }
.na-empty-state .na-empty-title { font-weight: 800; font-size: 1.02rem; margin-bottom: 4px; }
.na-empty-state .na-empty-hint { opacity: 0.78; font-size: 0.9rem; }
.na-skeleton-bar { height: 18px; border-radius: 8px; margin: 8px 0; background: linear-gradient(90deg, rgba(127,127,127,0.12) 25%, rgba(127,127,127,0.28) 50%, rgba(127,127,127,0.12) 75%); background-size: 200% 100%; animation: na-skeleton-shimmer 1.4s linear infinite; }
@keyframes na-skeleton-shimmer { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }
.na-footer { margin-top: 26px; padding-top: 14px; border-top: 1px solid var(--na-border); font-size: 0.82rem; opacity: 0.85; display: flex; flex-wrap: wrap; gap: 6px 18px; }
.na-footer a { font-weight: 700; }
/* WNBA prominence callout: the WNBA is the differentiator, so the
   home page calls it out next to the league tabs (which keep their
   pinned NBA-first order; ?league=wnba still reorders). */
.na-wnba-callout {
  border: 1px solid color-mix(in srgb, var(--na-gold) 55%, transparent);
  background: color-mix(in srgb, var(--na-gold) 10%, transparent);
  border-radius: 14px;
  padding: 12px 16px;
  margin: 4px 0 16px 0;
  font-size: 0.9rem;
}
@media (max-width: 640px) {
  [data-baseweb="tab"] { min-height: 44px; }
  .stButton > button, .stDownloadButton > button { min-height: 44px; }
  .na-proof-chip, .na-fresh-badge { font-size: 0.78rem; padding: 9px 12px; }
}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def hero(season_label: str, source_note: str, extra: str = "") -> None:
    """Accent strip below the title: season pill, gold data-age pill, note.
    The note's UTC stamps render on the viewer's clock here (localize_note)
    because freshness notes are cached with the data they describe -- and
    the note ends with its age (freshness_age, render-time only), so the
    glance answers 'how old is this' without arithmetic."""
    extra_html = f'<span class="na-pill na-pill--gold">{extra}</span>' if extra else ""
    st.markdown(
        f'<div class="na-hero">'
        f'<span class="na-pill">🏀 {season_label}</span>'
        f"{extra_html}"
        f'<span class="na-sub">{localize_note(source_note)}'
        f"{freshness_age(source_note)}</span>"
        f"</div>",
        unsafe_allow_html=True,
    )


def freshness_line(*notes: str) -> str:
    """One consolidated hero freshness line from the page's source notes:
    empties drop, duplicates collapse, joined with ' . Each tab keeps
    its OWN Source caption (the per-tab honesty contract and its tests
    depend on them); this line is the at-a-glance cross-source freshness
    under the title."""
    seen = []
    for note in notes:
        text = str(note or "").strip()
        if text and text not in seen:
            seen.append(text)
    return " · ".join(seen)


# Quiet chart chrome: the trend lines are static reading, so the floating
# Plotly modebar (camera/download/icons on hover) and the Plotly logo are
# noise -- one shared config for every chart the app renders.
CHART_CONFIG = {"displayModeBar": False, "displaylogo": False}


def section(title: str) -> None:
    st.markdown(f'<div class="na-section">{title}</div>', unsafe_allow_html=True)


def league_tabs() -> dict:
    """The two-league switch every page carries: {label: tab} for
    st.tabs(["NBA", "WNBA"]), with ?league=NAME rendering that league's
    tab FIRST -- st.tabs has no programmatic selection, so the reorder is
    the deep link's whole trick (labels as keys keep the caller's order
    independent of the display order)."""
    labels = ["NBA", "WNBA"]
    deep = (st.query_params.get("league") or "").lower()
    if deep in ("nba", "wnba"):
        first = deep.upper()
        labels = [first] + [label for label in labels if label != first]
    return dict(zip(labels, st.tabs(labels)))


def slot_chip(slot: str) -> str:
    """HTML span for a lineup slot chip (G/F/C/UTIL colored distinctly)."""
    return f'<span class="na-slot na-slot--{slot}">{slot}</span>'


def team_logo_url(abbrev: str, league: str = "nba") -> str:
    """ESPN CDN team logo (verified 200 for upper/lowercase abbrevs on the
    NBA; the WNBA's logo files are lowercased -- LV -> lv.png, verified live
    Sep 2026). Empty when the abbrev is missing so callers render nothing
    instead of a URL that is guaranteed to fail."""
    if not abbrev:
        return ""
    slug = leagues.validate(league)
    if slug == "wnba":
        return f"https://a.espncdn.com/i/teamlogos/wnba/500/{abbrev.lower()}.png"
    return f"https://a.espncdn.com/i/teamlogos/nba/500/{abbrev}.png"


def headshot_url(player_id, league: str = "nba") -> str:
    """ESPN CDN player headshot (200 for real ids, 404 for fabricated ones --
    which is exactly why headshot_html wraps it in the CSS below). Both
    leagues share the /headshots/{league}/players/full/ shape."""
    if player_id is None or player_id == "":
        return ""
    return (f"https://a.espncdn.com/i/headshots/{leagues.validate(league)}"
            f"/players/full/{player_id}.png")


def team_logo_html(abbrev: str, size: int = 18, league: str = "nba") -> str:
    """Team logo as a CSS background-image span, deliberately NOT an <img>:
    a 404 then just paints nothing -- no broken-image icon, no alt-text
    oddities. Single logical line (see race_row_html's docstring)."""
    url = team_logo_url(abbrev, league)
    if not url:
        return ""
    return (f'<span class="na-logo" style="width: {size}px; height: {size}px; '
            f'background-image: url({url});"></span>')


def headshot_html(player_id, team_abbrev: str, size: int = 44,
                  league: str = "nba") -> str:
    """Player headshot with FPL-Analytics' proven CSS-only fallback: the
    <img> sits over the team logo drawn as the wrapper's background-image,
    object-fit: contain, and deliberately carries NO alt attribute.

    Why this shape: Streamlit sanitizes st.markdown(unsafe_allow_html=True),
    so an onerror JS handler never fires reliably (broken-image icons showed
    through in FPL-Analytics), and `alt` would print alt text over the
    fallback. A failed <img> has no visible content of its own, so the
    team-logo background shows through instead -- no JS anywhere, and the
    fallback is the player's real team, not a generic gray box."""
    src = headshot_url(player_id, league)
    bg = (f"background-image: url({team_logo_url(team_abbrev, league)}); "
          if team_abbrev else "")
    if not src:
        return (f'<span class="na-shot" style="width: {size}px; '
                f'height: {size}px; {bg}"></span>')
    return (f'<span class="na-shot" style="width: {size}px; height: {size}px; {bg}">'
            f'<img src="{src}" '
            f'style="width: 100%; height: 100%; object-fit: contain;" '
            f'loading="lazy"></span>')


def race_meta(race: str, row: dict) -> str:
    """Race-specific stat line under a player's name (single logical line).

    Each branch shows only fields the race's row actually carries, so a
    missing record (traded player, unmatched abbrev) drops the fragment
    instead of printing None."""
    team = str(row.get("team_abbrev") or "—")
    gp = row.get("gp", 0)
    if race == "mvp":
        rec = (f" · {row['wins']}-{row['losses']} ({row['win_pct']:.3f})"
               if row.get("wins") is not None else "")
        fg = (f" · {row['fgp']}% FG" if row.get("fgp") is not None else "")
        return (f"{team} · {gp} GP · {row.get('ppg', 0)} PPG · "
                f"{row.get('rpg', 0)} RPG · {row.get('apg', 0)} APG{rec}{fg}")
    if race == "roy":
        # Same counting line as MVP, minus the record: the ROY formula has
        # no win-percentage scaling, so the row carries no W-L either.
        fg = (f" · {row['fgp']}% FG" if row.get("fgp") is not None else "")
        return (f"{team} · {gp} GP · {row.get('ppg', 0)} PPG · "
                f"{row.get('rpg', 0)} RPG · {row.get('apg', 0)} APG{fg}")
    if race == "dpoy":
        opp = (f" · {row['opp_pg']} opp pts/g"
               if row.get("opp_pg") is not None else "")
        return (f"{team} · {gp} GP · {row.get('stocks_pg', 0)} stocks "
                f"({row.get('spg', 0)} STL · {row.get('bpg', 0)} BLK){opp}")
    if race == "sixth_man":
        start_pct = 100 * float(row.get("start_pct") or 0)
        return (f"{team} · {gp} GP · {row.get('starts', 0)} starts "
                f"({start_pct:.0f}%) · {row.get('ppg', 0)} PPG · "
                f"{row.get('apg', 0)} APG")
    if race == "finals_mvp":
        rec = (f" · {row['wins']}-{row['losses']} in the series"
               if row.get("wins") is not None else "")
        return (f"{team} · {gp} GP · {row.get('ppg', 0)} PPG · "
                f"{row.get('rpg', 0)} RPG · {row.get('apg', 0)} APG{rec}")
    return (f"{team} · {gp} GP · {row.get('ppg_prev', 0)} → "
            f"{row.get('ppg', 0)} PPG ({row.get('delta_ppg', 0):+.1f}) · "
            f"{row.get('gp_prev', 0)} GP last season")


def race_row_html(row: dict, race: str, move: int = 0,
                  league: str = "nba") -> str:
    """One award-race ladder row: medal/rank, real headshot (team-logo CSS
    fallback behind it), name + team logo, the race's stat line, the score
    with the rank movement under it when the caller has one (`move` = rank
    delta between the last two daily snapshots: >0 climbed (green ▲), <0
    fell (red ▼), 0/None no arrow -- nothing invented for players absent
    from the earlier snapshot).

    IMPORTANT: single logical line, no leading indentation anywhere in the
    string -- this goes through st.markdown(unsafe_allow_html=True), which
    parses Markdown BEFORE HTML, and Markdown renders a newline followed by
    4+ spaces as a visible code block (the exact trap FPL-Analytics' cards
    hit). The adjacent f-string literals below concatenate into ONE line at
    runtime; the Python source's indentation is not part of the string."""
    rank = int(row.get("rank") or 0)
    medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, str(rank))
    name = html.escape(str(row.get("player_name") or "Unknown"))
    team = str(row.get("team_abbrev") or "")
    score = float(row.get("score") or 0)
    score_text = f"{score:+.1f}" if race == "mip" else f"{score:.1f}"
    move_html = ""
    if move:
        move_html = (f'<span class="na-mv '
                     f'{"na-up" if int(move) > 0 else "na-down"}">'
                     f'{"▲" if int(move) > 0 else "▼"}'
                     f'{abs(int(move))}</span>')
    return (f'<div class="na-race-row">'
            f'<div class="na-rank">{medal}</div>'
            f'{headshot_html(row.get("player_id"), team, 44, league)}'
            f'<div class="na-rbody">'
            f'<div class="na-rname">{name}{team_logo_html(team, 16, league)}</div>'
            f'<div class="na-rmeta">{race_meta(race, row)}</div>'
            f'</div>'
            f'<div class="na-rscore">{score_text}{move_html}</div>'
            f'</div>')


def finals_mvp_row_html(row: dict, league: str = "nba") -> str:
    """One official Finals MVP tracker row (same race-row look): trophy
    slot, the winner's real headshot over a team-logo CSS fallback, name +
    logo, the season and franchise in the meta line, 'Finals MVP' in the
    score slot -- or the current season's honest pending row (clock, a
    'not awarded yet' meta, a dash) until ESPN announces a winner.
    Single logical line, no leading indentation anywhere: see
    race_row_html's Markdown trap."""
    season = html.escape(str(row.get("season") or "?"))
    if row.get("pending"):
        return (f'<div class="na-race-row">'
                f'<div class="na-rank">⏳</div>'
                f'<div class="na-rbody">'
                f'<div class="na-rname">{season}</div>'
                f'<div class="na-rmeta">Not awarded yet: no winner on the '
                f'award index while the season is still being decided.</div>'
                f'</div>'
                f'<div class="na-rscore">—</div>'
                f'</div>')
    name = html.escape(str(row.get("player_name") or "—"))
    team_abbrev = str(row.get("team_abbrev") or "")
    team_name = html.escape(str(row.get("team_name") or ""))
    meta = f"{season} · {team_name}" if team_name else season
    return (f'<div class="na-race-row">'
            f'<div class="na-rank">🏆</div>'
            f'{headshot_html(row.get("player_id"), team_abbrev, 44, league)}'
            f'<div class="na-rbody">'
            f'<div class="na-rname">{name}'
            f'{team_logo_html(team_abbrev, 16, league) if team_abbrev else ""}'
            f'</div>'
            f'<div class="na-rmeta">{meta}</div>'
            f'</div>'
            f'<div class="na-rscore">Finals MVP</div>'
            f'</div>')


def official_vs_algo_row_html(race: str, official: list,
                              algo_row: dict) -> str:
    """One official-vs-algorithm verdict row (Awards Ladder): the race
    emoji in the rank slot, the race label, both winners on the meta line
    (official winner from ESPN's award index; algorithm winner = the
    race's #1 above) and the verdict slot -- a green ✓ when both name the
    same player, a red ✗ when they differ, a dash while ESPN hasn't
    announced the award. Neither side invents itself: a missing winner
    prints its honest gap text. Single logical line, no leading
    indentation anywhere: see race_row_html's Markdown trap."""
    emoji = awards.RACE_EMOJI.get(race, "")
    label = html.escape(str(awards.RACE_LABELS.get(race, race)))
    official_names = [w.get("player_name") for w in official or [] if
                      w.get("player_name")]
    algo_name = (algo_row or {}).get("player_name")
    if official_names:
        official_text = "Official: " + ", ".join(
            html.escape(str(n)) for n in official_names)
    else:
        official_text = ("Official winner not announced yet (no entry on "
                         "the award index for this season)")
    if algo_name:
        algo_text = f"Algorithm #1: {html.escape(str(algo_name))}"
    else:
        algo_text = "Algorithm #1: no qualified race in this build"
    if official_names and algo_name:
        agree = algo_name in set(official_names)
        verdict = ('<span class="na-mv na-up">✓ agree</span>' if agree
                   else '<span class="na-mv na-down">✗ differs</span>')
    else:
        verdict = "—"
    meta = f"{official_text} · {algo_text}"
    return (f'<div class="na-race-row">'
            f'<div class="na-rank">{emoji}</div>'
            f'<div class="na-rbody">'
            f'<div class="na-rname">{label}</div>'
            f'<div class="na-rmeta">{meta}</div>'
            f'</div>'
            f'<div class="na-rscore">{verdict}</div>'
            f'</div>')


def season_award_row_html(award: str, winner: dict) -> str:
    """One season-headline row (Awards Ladder top): the SELECTED season's
    official winner of `award` off ESPN's award index -- trophy slot, the
    winner's name, the award + index provenance in the meta line (and the
    champion franchise when the caller resolved one), the award's short
    label in the score slot -- or an honest pending row (clock slot, dash
    score) while ESPN hasn't announced the award for this season. Text-only
    on purpose: these award types carry no team ref in the index, so no
    headshot or franchise is invented for them.
    Single logical line, no leading indentation anywhere: see
    race_row_html's Markdown trap."""
    label = html.escape(str(award))
    if not winner or not winner.get("player_name"):
        return (f'<div class="na-race-row">'
                f'<div class="na-rank">⏳</div>'
                f'<div class="na-rbody">'
                f'<div class="na-rname">{label}</div>'
                f'<div class="na-rmeta">Not awarded yet: no winner on '
                f"ESPN's award index for this season.</div>"
                f'</div>'
                f'<div class="na-rscore">—</div>'
                f'</div>')
    name = html.escape(str(winner["player_name"]))
    team = html.escape(str(winner.get("team_name") or ""))
    meta = f"{label} · official winner, ESPN's award index"
    if team:
        meta = f"{meta} · {team}"
    return (f'<div class="na-race-row">'
            f'<div class="na-rank">🏆</div>'
            f'<div class="na-rbody">'
            f'<div class="na-rname">{name}</div>'
            f'<div class="na-rmeta">{meta}</div>'
            f'</div>'
            f'<div class="na-rscore">{label}</div>'
            f'</div>')


def _shooting_fragments(row: dict) -> str:
    """' · 712-1580 FG (45.1%) · 268-702 3P (38.2%)' fragments for a leader
    row's meta line, empty when the box scores carry no attempts (older
    fixtures / DNP-heavy rows), so nothing prints as '0-0'."""
    bits = []
    if row.get("fga"):
        bits.append(f" · {row.get('fgm', 0)}-{row['fga']} FG "
                    f"({row.get('fgp')}%)")
    if row.get("fg3a"):
        bits.append(f" · {row.get('fg3m', 0)}-{row['fg3a']} 3P "
                    f"({row.get('fg3p')}%)")
    return "".join(bits)


def _total_text(stat: str, value) -> str:
    """Season/career total for the dashboard: thousands-separated, always
    signed for +/- (the stat's convention); -0 folds to 0."""
    number = (value if value is not None else 0) + 0.0
    if stat == "plus_minus":
        return f"{int(round(number)):+,}"
    return f"{int(number):,}"


def _rate_text(stat: str, value) -> str:
    """Per-game headline: signed for +/-, plain otherwise; -0.0 folds to 0."""
    number = (value if value is not None else 0) + 0.0
    if stat == "plus_minus":
        return f"{number:+g}"
    return f"{number}"


def leader_row_html(row: dict, stat: str, league: str = "nba") -> str:
    """One stat-leader row: rank, headshot, name + team logo, games + season
    total for context + the shooting splits, headline per-game rate on the
    right. Same single-logical-line rule as race_row_html."""
    rank = int(row.get("rank") or 0)
    medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, str(rank))
    name = html.escape(str(row.get("player_name") or "Unknown"))
    team = str(row.get("team_abbrev") or "")
    label = awards.STAT_LABELS.get(stat, stat)
    abbr = awards.STAT_ABBR.get(stat, stat.upper())
    meta = (f"{team} · {row.get('gp', 0)} GP · "
            f"{_total_text(stat, row.get('total'))} {label.lower()} "
            f"(season total){_shooting_fragments(row)}")
    return (f'<div class="na-race-row">'
            f'<div class="na-rank">{medal}</div>'
            f'{headshot_html(row.get("player_id"), team, 44, league)}'
            f'<div class="na-rbody">'
            f'<div class="na-rname">{name}{team_logo_html(team, 16, league)}</div>'
            f'<div class="na-rmeta">{meta}</div>'
            f'</div>'
            f'<div class="na-rscore">{_rate_text(stat, row.get("per_game"))} {abbr}</div>'
            f'</div>')


def hotform_row_html(row: dict, league: str = "nba") -> str:
    """One who's-hot board row (same look as the race/leader rows): medal,
    headshot, name + team logo, the season baseline + window size as the
    meta line, the rolling-window Game Score as the headline with the
    delta against the player's OWN season mean under it (green ▲ hotter
    than his norm, red ▼ colder -- always a self-comparison, never a
    league-wide one).

    IMPORTANT: single logical line, no leading indentation anywhere in the
    string (the Markdown-before-HTML trap documented on race_row_html):
    the adjacent f-string literals concatenate into ONE line at runtime."""
    rank = int(row.get("rank") or 0)
    medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, str(rank))
    name = html.escape(str(row.get("player_name") or "Unknown"))
    team = str(row.get("team_abbrev") or "")
    window_gmsc = float(row.get("window_gmsc") or 0)
    season_gmsc = float(row.get("season_gmsc") or 0)
    delta = float(row.get("delta") or 0)
    window = int(row.get("window") or 0)
    gp = int(row.get("gp") or 0)
    delta_html = (f'<span class="na-mv '
                  f'{"na-up" if delta > 0 else "na-down"}">'
                  f'{"▲" if delta > 0 else "▼"}'
                  f'{abs(delta):.1f}</span>')
    meta = (f"season {season_gmsc:.1f} GmSc · last {window} games · "
            f"{gp} GP")
    return (f'<div class="na-race-row">'
            f'<div class="na-rank">{medal}</div>'
            f'{headshot_html(row.get("player_id"), team, 44, league)}'
            f'<div class="na-rbody">'
            f'<div class="na-rname">{name}{team_logo_html(team, 16, league)}</div>'
            f'<div class="na-rmeta">{meta}</div>'
            f'</div>'
            f'<div class="na-rscore">{window_gmsc:.1f}{delta_html}</div>'
            f'</div>')


def court_card_html(row: dict, bucket: str, stat: str,
                    league: str = "nba") -> str:
    """One Court View player card: headshot over team-logo fallback, name,
    team logo + position chip, headline per-game rate, and a CSS-only hover
    tooltip (.na-tip) with the player's full per-game line, shooting splits
    and season total. The whole card is an anchor to the relative
    ./4_Player_Profile?player=NAME deep link (URL-quoted), so a leader is
    one click from his career page.

    Single logical line -- see race_row_html's docstring."""
    name = html.escape(str(row.get("player_name") or "Unknown"))
    team = str(row.get("team_abbrev") or "")
    chip = slot_chip(bucket) if bucket else ""
    total_label = awards.STAT_LABELS.get(stat, stat).lower()
    tip = (f"{row.get('gp', 0)} GP · {row.get('mpg', 0)} MIN · "
           f"{row.get('ppg', 0)} PTS · {row.get('rpg', 0)} REB · "
           f"{row.get('apg', 0)} AST · {row.get('spg', 0)} STL · "
           f"{row.get('bpg', 0)} BLK{_shooting_fragments(row)} · "
           f"{_total_text(stat, row.get('total'))} {total_label} total")
    abbr = awards.STAT_ABBR.get(stat, stat.upper())
    profile = ("./4_Player_Profile?player="
               + quote(str(row.get("player_name") or ""), safe="")
               + f"&league={quote(league, safe='')}")
    return (f'<a class="na-court-link" href="{profile}" title="Open {name} profile">'
            f'<div class="na-court-card">'
            f'<div class="na-tip">{tip}</div>'
            f'{headshot_html(row.get("player_id"), team, 56, league)}'
            f'<div class="na-cname">{name}</div>'
            f'<div class="na-cteam">{team_logo_html(team, 14, league)}{team}{chip}</div>'
            f'<div class="na-cstat">{_rate_text(stat, row.get("per_game"))} {abbr}</div>'
            f'</div></a>')


def _court_bucket(raw_pos: str) -> str:
    """ESPN's coarse roster position -> lineup bucket: PG/SG -> G, SF/PF -> F,
    C -> C. Anything else (UNK, missing) -> '' so the player sits on the
    bench strip rather than being forced into a slot he doesn't play."""
    pos = (raw_pos or "").strip().upper()
    if pos in ("PG", "SG", "G"):
        return "G"
    if pos in ("SF", "PF", "F"):
        return "F"
    if pos == "C":
        return "C"
    return ""


def goat_row_html(row: dict, league: str = "nba") -> str:
    """One GOAT-ladder row: rank/medal, real headshot (team-logo CSS
    fallback), career line, official-honour chips (heaviest first, the order
    the formula weights them), championship count, the four component
    scores (a dropped component prints as `—` with its gap named) and the
    headline GOAT score on the right. `league` picks the honours table
    (20 NBA award names vs the WNBA's 15) and the CDN art paths.

    Single logical line -- see race_row_html's docstring."""
    rank = int(row.get("rank") or 0)
    medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(rank, str(rank))
    name = html.escape(str(row.get("player_name") or "Unknown"))
    team = str(row.get("team_abbrev") or "")
    honours = row.get("honours") or {}
    honour_labels = awards.honour_labels(league)
    honour_weights = awards.honours_weights(league)
    chips = [f"{html.escape(honour_labels.get(k, k))}×{int(v)}"
             for k, v in sorted(
                 honours.items(),
                 key=lambda kv: (-honour_weights.get(kv[0], 0.0),
                                 kv[0])) if v]
    if chips:
        honours_text = " · ".join(chips[:5])
        if len(chips) > 5:
            honours_text += f" · +{len(chips) - 5} more"
    elif row.get("titles"):
        # Legacy window-only rows carried this repo's race titles instead of
        # official honours -- keep them readable rather than blanking them.
        bits = [f"{awards.RACE_EMOJI.get(race, '')}×{count}"
                for race, count in (row.get("titles") or {}).items() if count]
        honours_text = " · ".join(bits) if bits else "no race titles"
    else:
        honours_text = "no official honours"
    rings = row.get("championships")
    rings_text = "🏆 —" if rings is None else f"🏆×{int(rings)}"
    seasons = row.get("seasons")
    seasons_text = "—" if seasons is None else str(int(seasons))
    gaps = row.get("data_gaps") or []
    gap_text = ""
    if gaps:
        labels = {"pts": "PTS", "reb": "REB", "ast": "AST",
                  "stl": "STL", "blk": "BLK", "fg3m": "3PM",
                  "plus_minus": "+/-",
                  "honours": "honours", "peak": "peak",
                  "championships": "titles"}
        gap_text = " · no data: " + ", ".join(
            labels.get(g, g.upper()) for g in gaps)
    hscore = row.get("honours_score", row.get("awards_score"))
    pscore = row.get("peak_score")
    tscore = row.get("championships_score")
    # Window-only career +/-: shown when the collected box scores cover the
    # career (a missing one is already disclosed in the gaps line).
    plus_minus = row.get("plus_minus")
    pm_text = ("" if plus_minus is None
               else f" · +/- {int(round(plus_minus)):+,}")
    meta = (f"{team} · {seasons_text} seasons · {row.get('gp', 0)} GP · "
            f"{row.get('pts', 0):,} PTS · {row.get('ppg', 0)} PPG{pm_text} · "
            f"{rings_text} · {honours_text}")
    components = (f"prod {row.get('production', 0)} · "
                  f"honours {hscore if hscore is not None else '—'} · "
                  f"peak {pscore if pscore is not None else '—'} · "
                  f"titles {tscore if tscore is not None else '—'}{gap_text}")
    return (f'<div class="na-race-row">'
            f'<div class="na-rank">{medal}</div>'
            f'{headshot_html(row.get("player_id"), team, 44, league)}'
            f'<div class="na-rbody">'
            f'<div class="na-rname">{name}{team_logo_html(team, 16, league)}</div>'
            f'<div class="na-rmeta">{meta}</div>'
            f'<div class="na-rmeta">{components}</div>'
            f'</div>'
            f'<div class="na-rscore">{row.get("score", 0)}</div>'
            f'</div>')


def profile_card_html(p: dict, league: str = "nba") -> str:
    """Player Profile career card as a 2K/WWE hybrid collectible.

    2K-style corners -- position + jersey number top-left, every team of
    the career top-right (chronological from seasons_log's own team
    column, capped at three + "+N" so a journeyman's list can't run into
    the portrait) -- over a CENTRED portrait (team-logo CSS fallback) and
    an uppercase name banner, then the headline OVR: the GOAT score
    rounded onto its documented scale -- each formula component
    normalizes 0-100 against the pool's best and the weights sum to
    100, so round(score) already IS the /100 rating (no invented math;
    only the ladder's top-25 at >=82 career GP carry one, everyone else
    gets an honest dash + why instead of a fabricated number).

    The wrestling card's tale-of-the-tape follows: RANK (GOAT rank),
    FIGHTS (career games), MVPs (official MVP wins from the honours
    map), TITLES (championships), PTS and the window-only +/-, each an
    honest dash when the index carries nothing -- plus a REB/AST/honours
    footer. Same fields as before plus position/jersey that history.py's
    identity fetch already reads -- a restyle, not a recomputation.
    Single logical line -- see race_row_html's."""
    name = html.escape(str(p.get("player_name") or "Unknown"))
    team = str(p.get("team_abbrev") or "")
    rank = p.get("goat_rank")
    score = p.get("goat_score")
    if score is None:
        ovr, ovr_note = "—", "not in the GOAT top 25"
    else:
        ovr = str(int(round(float(score))))
        ovr_note = f"GOAT #{int(rank)}" if rank else "GOAT score"
    # 2K corners: position + number left, career teams right (only what
    # the data actually knows -- a missing half drops, both missing is a
    # dash).
    position = str(p.get("position") or "").strip()
    jersey = str(p.get("jersey") or "").strip()
    tl_corner = " ".join(v for v in (position, jersey) if v) or "—"
    teams: list = []
    for row in p.get("seasons_log") or []:
        abbrev = str(row.get("team") or "")
        if abbrev and abbrev not in teams:
            teams.append(abbrev)
    if not teams and team:
        teams = [team]
    if len(teams) > 3:
        tr_corner = " · ".join(teams[:3]) + f" +{len(teams) - 3}"
    else:
        tr_corner = " · ".join(teams) or "—"
    # Meta as joined parts: a missing record drops its fragment instead of
    # printing "None seasons" or a dangling separator (the team lives in
    # the corner now, so it stays out of here).
    meta_parts = []
    if p.get("seasons") is not None:
        meta_parts.append(f"{int(p['seasons'])} seasons")
    if p.get("debut"):
        meta_parts.append(f"debut {p['debut']}")
    meta = html.escape(" · ".join(meta_parts)) or "—"
    # Career +/- exists only where collected box scores do (ESPN's career
    # statistics carry none): a real number, or an honest dash.
    plus_minus = p.get("plus_minus")
    pm_text = ("—" if plus_minus is None
               else f"{int(round(plus_minus)):+,}")
    rings = p.get("championships")
    rings_text = "—" if rings is None else f"🏆×{int(rings)}"
    honours = p.get("honours")
    if honours is None:
        mvp_text, honour_count, honours_text = "—", 0, "no official honours"
    else:
        mvp_text = str(int(honours.get("MVP", 0)))
        honour_count = int(sum(honours.values()))
        honours_text = (f"{honour_count} official honours "
                        f"({p.get('honour_points', 0)} pts)" if honour_count
                        else "no official honours")
    gp = int(p.get("gp") or 0)
    # Tale of the tape: label above value, six slots in the card's order.
    spec = "".join(
        f"<div><span>{label}</span><b>{value}</b></div>"
        for label, value in (("RANK", f"#{int(rank)}" if rank else "—"),
                             ("FIGHTS", f"{gp:,}"),
                             ("MVPs", mvp_text),
                             ("TITLES", rings_text),
                             ("PTS", f"{int(p.get('pts') or 0):,}"),
                             ("+/-", pm_text)))
    footer = (f"{int(p.get('reb') or 0):,} REB · "
              f"{int(p.get('ast') or 0):,} AST · {honours_text}")
    return (f'<div class="na-pcard">'
            f'<div class="na-pcorner na-pcorner--tl">{tl_corner}</div>'
            f'<div class="na-pcorner na-pcorner--tr">{tr_corner}</div>'
            f'<div class="na-phead">'
            f'{headshot_html(p.get("player_id"), team, 120, league)}</div>'
            f'<div class="na-pname">{name}'
            f'{team_logo_html(team, 18, league)}</div>'
            f'<div class="na-pmeta">{meta}</div>'
            f'<div class="na-povr"><b>{ovr}</b><em>/100</em>'
            f'<span>{ovr_note}</span></div>'
            f'<div class="na-pspec">{spec}</div>'
            f'<div class="na-pfoot">{footer}</div>'
            f'</div>')


# Career-progression metrics -> display labels (keys are seasons_log fields;
# STAT_LABELS keys differ for the % metrics and lack minutes, so the chart
# keeps its own map rather than borrowing a mismatched one).
PROGRESSION_METRICS = {"pts": "Points", "reb": "Rebounds", "ast": "Assists",
                       "stl": "Steals", "blk": "Blocks", "min": "Minutes",
                       "fg_pct": "FG%", "fg3_pct": "3P%"}
PROGRESSION_PCT = ("fg_pct", "fg3_pct")


def progression_figure(series: dict, metric: str, mode: str,
                       height: int = 430, axis: str = "Season") -> go.Figure:
    """Interactive career-progression chart: one line per player across his
    seasons (x = season label, y = the chosen metric), hover carrying the
    season, team, GP and exact value, legend toggling players on/off, zoom/
    pan native to plotly.

    The x-axis is forced to a CATEGORICAL axis: plotly otherwise parses
    '2003-04' as a date and ticks every 3 months instead of once per
    season. `axis` picks that grid: "Season" (default) is the calendar
    season label in chronological string order, so every player's arc
    lines up on the same season grid; "Career year" numbers each player's
    seasons 1, 2, 3 ... from his first (rows sorted chronologically, only
    plottable rows counted), so careers from different eras compare on one
    grid instead of sitting in non-overlapping calendar decades. The
    category array matches the mode: seasons, or 1..longest career shown.

    `series` maps player name -> seasons_log rows (history.py's per-season
    ESPN averages); `mode` is "Per game" or "Totals" -- totals multiply the
    average by that season's GP (seasons without GP are skipped honestly);
    % metrics ignore the toggle (percentages don't sum)."""
    fig = go.Figure()
    pct = metric in PROGRESSION_PCT
    career = axis == "Career year"
    seasons = set()
    career_max = 0
    for name, rows in series.items():
        xs, ys, hover = [], [], []
        kept = [r for r in (rows or []) if r.get(metric) is not None
                and r.get("season")]
        if career:
            kept = sorted(kept, key=lambda r: str(r.get("season")))
        career_i = 0
        for r in kept:
            value = r.get(metric)
            season = str(r.get("season"))
            if mode == "Totals" and not pct:
                gp = r.get("gp")
                if not gp:
                    continue  # skipped rows never burn a career index
                value = round(value * gp)
            if career:
                career_i += 1
                xs.append(str(career_i))
                career_max = max(career_max, career_i)
                where = f"{season} · "
            else:
                xs.append(season)
                seasons.add(season)
                where = ""
            ys.append(value)
            hover.append(f"{where}{r.get('team') or ''} · "
                         f"{r.get('gp', 0)} GP")
        if not xs:
            continue
        fmt = "%{y:.1f}%" if pct else "%{y:,.1f}"
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="lines+markers", name=name, text=hover,
            hovertemplate=(f"%{{x}}<br>%{{text}}<br>{fmt}"
                           f"<extra>{html.escape(name)}</extra>")))
    label = PROGRESSION_METRICS.get(metric, metric)
    ytitle = label if pct else f"{label} ({'totals' if mode == 'Totals' else 'per game'})"
    fig.update_layout(
        xaxis_title=("Career year" if career else "Season"),
        yaxis_title=ytitle, hovermode="x unified",
        margin=dict(l=10, r=10, t=24, b=10), height=height,
        legend_title_text="")
    fig.update_xaxes(
        type="category", categoryorder="array",
        categoryarray=(sorted(seasons) if not career
                       else [str(n) for n in range(1, career_max + 1)]),
        tickangle=-45)
    return fig


def render_court(leaders: list, positions, stat: str, min_games: int,
                 season: str, league: str = "nba") -> None:
    """Draw a stat race's top players on a real hardwood court: rank order
    fills a 2 G / 2 F / 1 C formation from the committed roster map (C row
    first -- the basket is at the top), and everyone else -- formation full,
    or position unmapped -- lands on the bench strip below the court, never
    forced into a slot. Hovering a card shows the full per-game line (CSS
    only). Missing/empty leaders render nothing (the caller says why).

    Every HTML string here is a single logical line -- see race_row_html's
    docstring on why (Markdown-then-HTML via st.markdown)."""
    if not leaders:
        return

    pos_by_id = {}
    if positions is not None and not getattr(positions, "empty", True):
        if "position" in positions.columns:
            pos_by_id = dict(zip(positions["player_id"], positions["position"]))

    capacity = {"G": 2, "F": 2, "C": 1}
    slots = {"G": [], "F": [], "C": []}
    bench = []
    for row in leaders:
        bucket = _court_bucket(str(pos_by_id.get(row.get("player_id"), "") or ""))
        if bucket and len(slots[bucket]) < capacity[bucket]:
            slots[bucket].append(row)
        else:
            bench.append((row, bucket))

    rows_html = ""
    for bucket in ("C", "F", "G"):
        if not slots[bucket]:
            continue
        cards = "".join(court_card_html(r, bucket, stat, league)
                        for r in slots[bucket])
        rows_html += f'<div class="na-court-row">{cards}</div>'

    # Court markings, entirely CSS gradients layered under the wood grain
    # (no extra DOM, so the court stays one logical line -- see above): a
    # center circle, a half-court line, the boundary, and both painted keys.
    markings = (
        "radial-gradient(circle at 50% 50%, transparent 40px, "
        "rgba(255,255,255,0.45) 41px, rgba(255,255,255,0.45) 43px, transparent 44px), "
        "linear-gradient(rgba(255,255,255,0.45), rgba(255,255,255,0.45)) 0 50% / 100% 2px no-repeat, "
        "linear-gradient(rgba(255,255,255,0.4), rgba(255,255,255,0.4)) 0 0 / 100% 3px no-repeat, "
        "linear-gradient(rgba(255,255,255,0.4), rgba(255,255,255,0.4)) 0 100% / 100% 3px no-repeat, "
        "linear-gradient(rgba(255,255,255,0.4), rgba(255,255,255,0.4)) 0 0 / 3px 100% no-repeat, "
        "linear-gradient(rgba(255,255,255,0.4), rgba(255,255,255,0.4)) 100% 0 / 3px 100% no-repeat, "
        "linear-gradient(rgba(255,255,255,0.3), rgba(255,255,255,0.3)) 33% 0 / 34% 72px no-repeat, "
        "linear-gradient(rgba(255,255,255,0.3), rgba(255,255,255,0.3)) 33% 100% / 34% 72px no-repeat"
    )
    label = awards.STAT_LABELS.get(stat, stat).upper()
    court = (f'<div class="na-court" style="background: {markings}, '
             f'repeating-linear-gradient(90deg, #b57a3c 0 46px, #ab7136 46px 92px);">'
             f'<div class="na-court-head">🏀 {season} · {label} LEADERS · '
             f'2 G · 2 F · 1 C</div>{rows_html}</div>')
    st.markdown(court, unsafe_allow_html=True)

    if bench:
        bench_cards = "".join(court_card_html(r, b, stat, league)
                              for r, b in bench)
        st.markdown(
            f'<div class="na-bench-label">🪑 BENCH · {len(bench)} not slotted '
            f'(formation full or position unmapped)</div>'
            f'<div class="na-bench">{bench_cards}</div>',
            unsafe_allow_html=True,
        )
    st.caption(
        f"Top {len(leaders)} in {awards.STAT_LABELS.get(stat, stat).lower()} "
        f"per game, qualified at ≥{min_games} GP ({season}); positions from "
        f"the committed roster map (coarse G/F/C). Hover a card for the "
        f"player's full per-game line."
    )


# Corrupt fallback files noticed while this script ran. MISSING files are a
# normal honest state (empty tables, 'train first' notes) and never warn;
# only UNREADABLE ones do. Collected module-level so every page can render
# ONE warning block at the very end via render_fallback_warnings() -- after
# all content, deduped, instead of scattering warnings through render order.
_FALLBACK_ERRORS: list = []


def _record_fallback_error(message: str) -> None:
    if message not in _FALLBACK_ERRORS:
        _FALLBACK_ERRORS.append(message)


def render_fallback_warnings() -> None:
    """Emit every corrupt-fallback warning collected this run (deduped, in
    discovery order). Called once, late, at the end of each page script; a
    clean run renders nothing, and these are the ONLY st.warning()s the app
    ever shows -- the honest-empty paths deliberately use captions/info."""
    for message in list(_FALLBACK_ERRORS):
        st.warning(message)


def _league_sub(sub: str, league: str) -> Path:
    """`data/{sub}` for the NBA, `data/{sub}_{league}` for other leagues --
    built on THIS module's DATA_DIR (repointable by tests/deployments)
    while leagues.validate keeps the one validation point."""
    slug = leagues.validate(league)
    return DATA_DIR / (sub if slug == "nba" else f"{sub}_{slug}")


def _read_fallback(name: str, league: str = "nba") -> dict:
    """One committed dashboard file for `league`: the NBA keeps the
    historical name, the WNBA's carry '_wnba' right after 'dashboard_'
    (leagues.named_path is the single naming rule, shared with the
    collector that writes these). Reads this module's DATA_DIR so tests and
    deployments that repoint it keep working."""
    path = Path(leagues.named_path(str(DATA_DIR), name, league))
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        _record_fallback_error(
            f"{path.name} is unreadable on disk: showing an honest empty state "
            "(regenerate with `python src/collector/"
            "refresh_dashboard_fallbacks.py`)."
        )
        return {}


def data_age_note(payload: dict, live: bool) -> str:
    """Honest freshness label for the UI: 'Live (60s cache)' when the API
    answered, otherwise the fallback file's own generation timestamp."""
    if live:
        return "Live (60s cache)"
    generated = payload.get("_generated_utc")
    if generated:
        return f"Offline fallback: data as of {generated}"
    return "Offline fallback"


def standings_have_results(df: pd.DataFrame) -> bool:
    """Whether a standings table has at least one completed REGULAR-season
    game.

    ESPN returns 30 structurally valid all-zero rows for a season before
    the regular season tips, and its default totals otherwise fold
    preseason scores into the record (that is why espn_api.get_standings
    pins seasontype=2 -- without it, October preseason results passed
    this guard and printed as standings). Treating an all-zero table as a
    live 0-0 one is misleading, so both the live loader and the committed
    fallback use this same guard.
    """
    if df.empty or "wins" not in df.columns or "losses" not in df.columns:
        return False
    wins = pd.to_numeric(df["wins"], errors="coerce").fillna(0)
    losses = pd.to_numeric(df["losses"], errors="coerce").fillna(0)
    return bool((wins + losses).sum() > 0)


@st.cache_data(ttl=60, show_spinner=False)
def load_teams(league: str = "nba") -> tuple:
    """(teams DataFrame, note). Live teams endpoint, else committed copy."""
    try:
        import parsing

        raw = espn_api.get_teams(league)
        rows = parsing.parse_teams(raw)
        if rows:
            return (pd.DataFrame(rows), data_age_note({}, True))
    except Exception:
        pass
    payload = _read_fallback("dashboard_teams.json", league)
    return (pd.DataFrame(payload.get("teams", [])), data_age_note(payload, False))


@st.cache_data(ttl=60, show_spinner=False)
def load_standings(season: str, league: str = "nba") -> tuple:
    """(standings DataFrame, note) for one season label ('2025-26' NBA,
    '2026' WNBA).

    Honest empty states: a season the live API answers with all-zero rows
    (not started yet) or a fetch failure over a committed copy that carries a
    DIFFERENT season returns NO rows -- showing another season's table under
    this header is exactly the kind of quiet substitution the app refuses."""
    live_rows = None
    try:
        import parsing

        raw = espn_api.get_standings(
            espn_api.season_param(season, league), league)
        rows = parsing.parse_standings(raw)
        if rows:
            live_rows = pd.DataFrame(rows)
        if live_rows is not None and standings_have_results(live_rows):
            return (live_rows, data_age_note({}, True))
    except Exception:
        pass
    payload = _read_fallback("dashboard_standings.json", league)
    rows = payload.get("standings", [])
    if rows and payload.get("season") == season:
        committed = pd.DataFrame(rows)
        if standings_have_results(committed):
            return (committed, data_age_note(payload, False))
        return (pd.DataFrame(), f"{season} standings not started yet")
    if live_rows is not None:
        # Live answered structurally but every record is 0-0: not tipped off.
        return (pd.DataFrame(), f"{season} standings not started yet")
    return (pd.DataFrame(),
            f"Live standings fetch failed and the committed copy is "
            f"{payload.get('season') or 'empty'}: no table shown for "
            f"{season}")


@st.cache_data(ttl=600, show_spinner=False)
def load_injuries(league: str = "nba") -> tuple:
    """(injuries DataFrame, note) for the CURRENT season's report.

    Live-first from ESPN's /injuries endpoint (600s cache), committed
    data/dashboard[_wnba]_injuries.json as the offline fallback. The
    report is CURRENT-only -- ESPN publishes no per-season history there
    -- so rows never come from another season, and a structurally-valid
    live empty (the offseason answer: nobody hurt) is returned as the
    honest empty rather than being papered over with stale committed
    rows. A shape change RAISES out of the parser and falls back."""
    try:
        import parsing

        rows = parsing.parse_injuries(espn_api.get_injuries(league))
    except Exception:
        payload = _read_fallback("dashboard_injuries.json", league)
        committed = payload.get("injuries") or []
        if committed:
            return pd.DataFrame(committed), data_age_note(payload, False)
        return (pd.DataFrame(),
                "Live injury report fetch failed and no committed report "
                "exists (regenerate with `python src/collector/"
                "refresh_dashboard_fallbacks.py`)")
    return pd.DataFrame(rows), data_age_note({}, True)


@st.cache_data(ttl=300, show_spinner=False)
def load_schedule(season: str, league: str = "nba") -> tuple:
    """(games DataFrame, note). Local-first: the selected season's OWN file
    (data/schedules/{season}.json, final scores included -- the WNBA's live
    under data/schedules_wnba/) is parsed directly
    -- one season's rows instead of the legacy 4.5MB merged envelope, with
    the file's own generation stamp for an honest freshness caption. Legacy
    shapes still load (the merged multi-season envelope, then the original
    single-season file), and anything else is an honest empty."""
    schedule_dir = _league_sub("schedules", league)
    path = schedule_dir / f"{season}.json"
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
        except (json.JSONDecodeError, OSError):
            _record_fallback_error(
                f"{schedule_dir.name}/{season}.json is unreadable: falling "
                "back to the committed schedule index (regenerate with `python "
                "src/collector/refresh_dashboard_fallbacks.py`)."
            )
            payload = {}
        rows = payload.get("games") if isinstance(payload, dict) else None
        if isinstance(rows, list) and rows:
            return (pd.DataFrame(rows), data_age_note(payload, False))
    payload = _read_fallback("dashboard_schedule.json", league)
    seasons = payload.get("seasons")
    if seasons:
        entry = seasons.get(season)
        if isinstance(entry, list) and entry:
            return (pd.DataFrame(entry), data_age_note(payload, False))
        if isinstance(entry, dict):
            # The index knows the season but its per-season file is missing
            # or corrupt: say that instead of pretending no schedule exists.
            return (pd.DataFrame(),
                    f"{season} schedule file unreadable: the index says "
                    f"{int(entry.get('games') or 0):,} games")
        return (pd.DataFrame(),
                f"{season} schedule absent: the committed index covers "
                f"{len(seasons)} seasons")
    games = payload.get("games", [])
    if games and payload.get("season") == season:
        return (pd.DataFrame(games), data_age_note(payload, False))
    return (pd.DataFrame(), data_age_note(payload, False))


@st.cache_data(ttl=300, show_spinner=False)
def load_postseason_schedule(season: str, league: str = "nba") -> tuple:
    """(postseason games DataFrame, note) from the selected season's OWN
    committed file (data/postseason/{season}.json; the WNBA's under
    data/postseason_wnba/) -- playoffs + play-in rows that live in their
    own tree precisely so schedules/ (standings, leaders, GOAT, the model)
    stays regular-season-only. Local file like load_schedule, no live call:
    the collector workflow refreshes it daily in-season. Honest empty with
    the reason when the file is absent (the bracket doesn't exist yet, or
    the collector never reached this season) or unreadable."""
    post_dir = _league_sub("postseason", league)
    path = post_dir / f"{season}.json"
    if not path.exists():
        return (pd.DataFrame(),
                f"No postseason schedule committed for {season}")
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (json.JSONDecodeError, OSError):
        _record_fallback_error(
            f"{post_dir.name}/{season}.json is unreadable: showing an honest "
            "empty state (regenerate with `python src/collector/"
            "refresh_dashboard_fallbacks.py`)."
        )
        return (pd.DataFrame(), "")
    rows = payload.get("games") if isinstance(payload, dict) else None
    if isinstance(rows, list) and rows:
        return (pd.DataFrame(rows), data_age_note(payload, False))
    return (pd.DataFrame(),
            f"{season}'s postseason file carries no games")


def filter_schedule_games(games: pd.DataFrame, team: str,
                          venue: str) -> pd.DataFrame:
    """Schedule-tab row filter: the team first ('All teams' keeps every
    game), then the venue -- 'Home'/'Away' relative to that team (never
    offered without one, and a no-op with all teams anyway: every
    non-neutral game is home for somebody), 'Neutral' only neutral-site
    games (international / relocated arenas). The neutral flag comes back
    from JSON as the strings 'True'/'False', so it parses case-
    insensitively and a schedule without the column matches no neutral
    games rather than crashing. An empty result is the caller's honest
    empty state -- never zeros, never another team's rows."""
    view = games
    has_team_cols = {"home_abbrev", "away_abbrev"} <= set(view.columns)
    if team and team != "All teams" and has_team_cols:
        view = view[(view["home_abbrev"] == team)
                    | (view["away_abbrev"] == team)]
    if venue == "Neutral":
        if "neutral" in view.columns:
            view = view[view["neutral"].astype(str).str.lower() == "true"]
        else:
            view = view.iloc[0:0]
    elif venue == "Home" and team and team != "All teams" and has_team_cols:
        view = view[view["home_abbrev"] == team]
    elif venue == "Away" and team and team != "All teams" and has_team_cols:
        view = view[view["away_abbrev"] == team]
    return view


def schedule_seasons(league: str = "nba") -> list:
    """Season labels with a committed schedule file, oldest -> newest.
    Derived from the directory itself rather than a hardcoded list, so a
    newly collected season shows up without touching this function."""
    return sorted(p.stem for p in _league_sub("schedules", league).glob("*.json"))


@st.cache_data(ttl=300, show_spinner=False)
def rest_edge(seasons: tuple, league: str = "nba") -> tuple:
    """(DataFrame, note) -- team win rate and average point margin grouped
    by days off between games, across the given seasons.

    For every FINAL game in each season's schedule both teams get a row:
    days off = calendar days between this game and the SAME team's previous
    game in the SAME season (UTC dates from the schedule's own kickoff
    stamps, so no timezone conversion can move a game across midnight and
    invent or erase a back-to-back). Buckets: back-to-back (0 days off --
    any same-UTC-day oddity lands here too), 1 day off, 2 days off, 3+
    days off. The first game of each season is excluded: with no prior
    game there is no rest to measure.

    Honest by construction, and the caller's caption repeats each point:

    - Regular-season schedules only (postseason lives in its own files
      here), and only games with final scores -- an unfilled score cell
      is excluded, never read as a 0-0.
    - Observed association, NOT causation: schedule strength, which teams
      actually get back-to-backs, load management and tanking all move
      these numbers, so a rest edge is never a prediction for a specific
      game.
    - Fewer than two populated buckets (or no finals at all) -> honest
      note and an empty frame, never a fabricated table."""
    frames = []
    skipped = 0
    for season in seasons:
        games, _ = load_schedule(season, league)
        needed = {"date", "home_abbrev", "away_abbrev",
                  "home_score", "away_score"}
        if games.empty or not needed <= set(games.columns):
            skipped += 1
            continue
        g = games.copy()
        g["date"] = pd.to_datetime(g["date"], utc=True, errors="coerce")
        for col in ("home_score", "away_score"):
            # Unfilled score cells ('' / null) coerce to NaN: those games
            # have not been played, so they are dropped, never zeroed.
            g[col] = pd.to_numeric(g[col], errors="coerce")
        g = g.dropna(subset=["date", "home_score", "away_score"])
        if g.empty:
            skipped += 1
            continue
        home = pd.DataFrame({
            "season": season, "date": g["date"], "team": g["home_abbrev"],
            "opp": g["away_abbrev"], "scored": g["home_score"],
            "allowed": g["away_score"]})
        away = pd.DataFrame({
            "season": season, "date": g["date"], "team": g["away_abbrev"],
            "opp": g["home_abbrev"], "scored": g["away_score"],
            "allowed": g["home_score"]})
        frames.append(pd.concat([home, away], ignore_index=True))

    if not frames:
        return pd.DataFrame(), (
            f"No final games found in {len(seasons)} selected schedule "
            "file(s): a rest split would be invented rather than measured.")

    long = (pd.concat(frames, ignore_index=True)
            .sort_values(["season", "team", "date"]))
    # Previous game WITHIN the same season (grouping by season too, so a
    # season's first game is a first -- not a months-long "rest" gap off
    # the previous season's last game).
    prev = long.groupby(["season", "team"])["date"].shift(1)
    first_of_season = int(prev.isna().sum())
    gap_days = (long["date"].dt.normalize() - prev.dt.normalize()).dt.days
    off_days = gap_days - 1  # played yesterday -> 0 days off

    valid = long[prev.notna()].copy()
    if valid.empty:
        return pd.DataFrame(), (
            "Every selected game is a team's first of its season, so there "
            "is no rest to measure yet.")

    off = off_days[prev.notna()]
    # bins are right-closed: (-10000, 0] catches 0 days off AND the
    # negative off produced by two games on the same UTC date, so no row
    # can silently fall outside every bin.
    valid["rest"] = pd.cut(
        off, bins=[-10_000, 0, 1, 2, 10_000],
        labels=["Back-to-back", "1 day off", "2 days off",
                "3+ days off"]).astype(str)
    valid["margin"] = valid["scored"] - valid["allowed"]
    valid["win"] = (valid["margin"] > 0).astype(int)

    agg = (valid.groupby("rest", observed=False)
           .agg(team_games=("win", "size"), wins=("win", "sum"),
                avg_margin=("margin", "mean"))
           .reindex(["Back-to-back", "1 day off", "2 days off",
                     "3+ days off"])
           .dropna(subset=["team_games"])
           .reset_index())
    if agg.empty:
        return pd.DataFrame(), (
            "No rest interval could be measured between finals in the "
            "selected seasons.")
    agg["win_rate"] = (100 * agg["wins"] / agg["team_games"]).round(1)
    agg["avg_margin"] = agg["avg_margin"].round(1)
    agg = agg[["rest", "team_games", "win_rate", "avg_margin"]]
    agg["team_games"] = agg["team_games"].astype(int)

    span = (f"{seasons[0]} to {seasons[-1]}" if len(seasons) > 1
            else str(seasons[0]))
    note = (
        f"{int(agg['team_games'].sum())} team-games, {span} regular season "
        f"({len(seasons)} selected, {skipped} without usable finals); "
        f"{first_of_season} first-games-of-season excluded (no prior game "
        "to measure rest against). Days off are calendar days between a "
        "team's own consecutive games. Observed association only -- "
        "schedule strength, load management and tanking move these "
        "numbers, so this never predicts a specific game.")
    return agg, note


@st.cache_data(ttl=300, show_spinner=False)
def load_race_history(season: str, league: str = "nba") -> tuple:
    """(snapshot list, note) from data/races/{season}.json (the WNBA's
    under data/races_wnba/): the daily race
    snapshots the Awards Ladder's movement arrows and trend chart read
    (written by refresh_dashboard_fallbacks._record_race_history). An
    absent file is a normal, honest state (the season has never been
    snapshotted, or its races froze after one), never an error."""
    race_dir = _league_sub("races", league)
    path = race_dir / f"{season}.json"
    if not path.exists():
        return ([], f"No daily race snapshots yet for {season}: movement "
                    "and trend appear after refresh_dashboard_fallbacks.py "
                    "records them")
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (json.JSONDecodeError, OSError):
        _record_fallback_error(
            f"{race_dir.name}/{season}.json is unreadable: the ladder shows "
            "without movement until the next refresh rewrites it."
        )
        return ([], f"Race history for {season} is unreadable: the ladder "
                    "shows without movement")
    snapshots = payload.get("snapshots") if isinstance(payload, dict) else None
    if not isinstance(snapshots, list) or not snapshots:
        return ([], f"Race history for {season} is empty: the ladder shows "
                    "without movement")
    dates = [str(s.get("date")) for s in snapshots
             if isinstance(s, dict) and s.get("date")]
    note = f"{len(snapshots)} daily snapshot(s)"
    if dates:
        note += f", {dates[0]} to {dates[-1]}"
    return (snapshots, note)


RACE_TREND_TOP = 6  # players each race's trend figure tracks (latest top N)


def race_movement(snapshots: list, race: str) -> dict:
    """{player_id: rank delta} for one race between the LAST TWO daily
    snapshots -- positive = climbed, negative = fell. Fewer than two
    snapshots, or a race missing from the earlier one, yields {} so rows
    render plain: there is no movement to show, and inventing 'no change'
    would claim a comparison that never happened. A player absent from the
    earlier snapshot (new entrant) gets no arrow either."""
    if len(snapshots) < 2:
        return {}

    def _ranks(snapshot) -> dict:
        if not isinstance(snapshot, dict):
            return {}
        rows = ((snapshot.get("races") or {}).get(race) or [])
        return {int(r.get("player_id") or 0): int(r.get("rank") or 0)
                for r in rows if isinstance(r, dict) and r.get("player_id")}

    previous = _ranks(snapshots[-2])
    if not previous:
        return {}
    moves = {}
    for pid, rank in _ranks(snapshots[-1]).items():
        if pid in previous:
            moves[pid] = previous[pid] - rank
    return moves


def race_trend_figure(snapshots: list, race: str = "mvp",
                      top_n: int = RACE_TREND_TOP) -> go.Figure:
    """Score-over-time line chart for one award race: x = snapshot date,
    y = the race's score, one trace per player -- the top `top_n` names of
    the LATEST snapshot, so the chart follows whoever leads now rather
    than names that dropped out. A player missing from an earlier snapshot
    starts with a gap there (None), never a fabricated 0. Returns an empty
    figure when fewer than two snapshots carry the race; the caller says
    so with an honest caption instead of drawing a one-point line."""
    fig = go.Figure()
    usable = [s for s in snapshots if isinstance(s, dict)
              and ((s.get("races") or {}).get(race))]
    if len(usable) < 2:
        return fig
    latest = (usable[-1].get("races") or {}).get(race) or []
    names = [str(r.get("player_name") or "") for r in latest[:top_n]
             if isinstance(r, dict)]
    names = [n for n in names if n]
    if not names:
        return fig
    series = {name: [] for name in names}
    dates = []
    for snapshot in usable:
        rows = (snapshot.get("races") or {}).get(race) or []
        by_name = {str(r.get("player_name") or ""): r for r in rows}
        dates.append(str(snapshot.get("date") or ""))
        for name in names:
            row = by_name.get(name)
            score = row.get("score") if isinstance(row, dict) else None
            series[name].append(None if score is None
                                else round(float(score), 2))
    for name in names:
        fig.add_trace(go.Scatter(
            x=dates, y=series[name], mode="lines+markers", name=name,
            connectgaps=False,
            hovertemplate="%{x}<br>score %{y:.1f}"
                          f"<extra>{html.escape(name)}</extra>"))
    fig.update_layout(
        height=360, margin=dict(l=10, r=10, t=24, b=10),
        legend_title_text="", hovermode="x unified")
    fig.update_xaxes(title_text="Snapshot date")
    fig.update_yaxes(title_text=f"{race.upper()} score")
    return fig


# ---------------------------------------------------------------------------
# Viewer-local time: the browser's clock, never the server's
# ---------------------------------------------------------------------------

# A committed/live ISO stamp ('2026-10-23T19:18:59Z') inside a freshness note.
_UTC_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z")


def browser_timezone() -> str:
    """The IANA zone the browser reports (st.context.timezone, e.g.
    'Pacific/Auckland'), or '' when there is none -- AppTest, a first
    paint before the context lands, a client that strips headers. An
    absent zone means UTC below: never the server's zone, never a guess."""
    try:
        return str(st.context.timezone or "")
    except Exception:
        return ""


def viewer_tz(name: str | None = None):
    """The zone every displayed time converts into: the browser's IANA
    zone when it has one, else UTC. `name` overrides it for tests and for
    the scoreboard's cache key -- Streamlit's cache is shared across
    sessions, so a cached 'today' has to be keyed by zone, never by
    whichever viewer's browser filled it first."""
    if name is None:
        name = browser_timezone()
    try:
        return ZoneInfo(name) if name else timezone.utc
    except Exception:
        return timezone.utc


def tz_label(tz=None) -> str:
    """Short zone label for captions and column headers: the abbreviation
    the viewer's own clock shows right now ('NZDT', or 'UTC' when the
    browser told us nothing)."""
    tz = tz or viewer_tz()
    try:
        return datetime.now(tz).strftime("%Z") or str(tz)
    except Exception:
        return str(tz)


def local_today(tz=None) -> str:
    """'YYYY-MM-DD' of the VIEWER's current calendar day -- the day
    'Today's games' and the upcoming/postponed split follow, rather than
    the server's UTC one (which rolls over mid-evening for most of the
    world and files today's slate under the wrong date)."""
    tz = tz or viewer_tz()
    return datetime.now(tz).strftime("%Y-%m-%d")


def local_dates(series: pd.Series, tz=None, with_time: bool = False) -> pd.Series:
    """A schedule's UTC ISO stamps -> the viewer's local calendar date
    ('YYYY-MM-DD', plus the tip time when with_time). This is what every
    Date column and the upcoming/postponed split run on: a 23:30Z tip is
    the NEXT day for an Auckland reader, so filing it by the server's UTC
    date drops today's fixtures into the postponed bucket. Rows that don't
    parse keep their own leading characters instead of vanishing -- an
    honest gap beats a guessed day -- and format="ISO8601" matters because
    the committed schedules mix 'T23:00Z' and 'T23:30:00Z' spellings that
    pandas' inference coerces to NaT when they share a column."""
    tz = tz or viewer_tz()
    parsed = pd.to_datetime(series, utc=True, errors="coerce",
                            format="ISO8601")
    fmt = "%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d"
    converted = parsed.dt.tz_convert(tz).dt.strftime(fmt)
    raw = series.astype(str)
    return converted.where(parsed.notna(),
                           raw.str[:16] if with_time else raw.str[:10])


def local_stamp(value, tz=None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """One UTC ISO stamp -> the viewer's local time in `fmt`. Empty or
    unparseable gives '' / the raw text: a weird value shows itself,
    never an invented time."""
    tz = tz or viewer_tz()
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    try:
        parsed = pd.to_datetime(value, utc=True, errors="coerce",
                                format="ISO8601")
    except (TypeError, ValueError):
        parsed = pd.NaT
    if pd.isna(parsed):
        return str(value)
    return parsed.tz_convert(tz).strftime(fmt)


def localize_note(text, tz=None) -> str:
    """Rewrite the UTC stamps inside a freshness note ('... data as of
    2026-10-23T19:18:59Z') onto the viewer's clock. The notes are cached
    WITH the data they describe, so the conversion happens here, at
    render -- never inside a cache every session shares."""
    tz = tz or viewer_tz()

    def _swap(match) -> str:
        parsed = pd.to_datetime(match.group(0), utc=True, errors="coerce")
        if pd.isna(parsed):
            return match.group(0)
        return parsed.tz_convert(tz).strftime("%Y-%m-%d %H:%M %Z")

    return _UTC_STAMP.sub(_swap, str(text or ""))


def freshness_age(note, now=None) -> str:
    """' (2 h ago)' -- the age of the NEWEST UTC stamp inside a freshness
    note, computed at render from the same stamp localize_note displays
    (the suffix can never claim an age the caption doesn't back). '' when
    the note carries no parseable stamp -- a live 'Live (60s cache)' note
    has nothing to age. `now` exists for the tests."""
    stamps = _UTC_STAMP.findall(str(note or ""))
    if not stamps:
        return ""
    try:
        moment = datetime.fromisoformat(stamps[-1].replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = max(0, int(
        ((now or datetime.now(timezone.utc))
         - moment.astimezone(timezone.utc)).total_seconds()))
    if seconds < 60:
        return " (just now)"
    if seconds < 3600:
        return f" ({seconds // 60} min ago)"
    if seconds < 48 * 3600:
        return f" ({seconds // 3600} h ago)"
    return f" ({seconds // (24 * 3600)} d ago)"


def source_caption(note) -> None:
    """The one Source line every section ends with: the freshness note
    localized to the viewer's clock AND aged off the same stamp
    ('... 08:18 NZDT (2 h ago)') -- so the age rides every caption, not
    just the hero. Notes without a stamp (a live 'Live (60s cache)') age
    to nothing."""
    st.caption(f"Source: {localize_note(note)}{freshness_age(note)}")


def round_display(label) -> str:
    """Pretty bracket text for a round label: ESPN keeps old seasons
    shouting ('EASTERN CONFERENCE 1st ROUND') and new ones title case
    ('East 1st Round') -- both render title-cased with acronyms restored
    ('NBA Finals' never becomes 'Nba Finals'; '1st' never '1St')."""
    text = str(label).title()
    text = re.sub(r"(\d)(St|Nd|Rd|Th)\b",
                  lambda m: m.group(1) + m.group(2).lower(), text)
    for casing, acronym in (("Nba", "NBA"), ("Wnba", "WNBA")):
        text = re.sub(rf"\b{casing}\b", acronym, text)
    return text


def round_rank(label) -> int:
    """Bracket order for a round label: play-in first, the rounds
    ascending, the Finals last -- and anything unrecognized trails
    after everything: its own honest label, never dropped, never
    guessed into a round it is not.

    The label spellings span ESPN's eras, verified across every
    committed season: 'semifinals' checks BEFORE the finals family
    (the substring 'finals' hides inside it), a conference's finals
    ('Eastern Conference Finals', or the eras' bare 'East Finals' /
    'WEST FINALS') ranks below the league's, and the WNBA's four-round
    era ('First Round' -> 'Second Round' -> ...) keeps both opening
    rounds at one rank, sequenced by the label sort."""
    text = str(label or "").lower()
    if not text.strip():
        return 9
    if "play-in" in text or "play in" in text:
        return 0
    if "semifinal" in text or "semi-final" in text or "semis" in text:
        return 2
    if ("conference final" in text
            or ("finals" in text and ("east" in text or "west" in text))):
        return 3  # a conference's finals, never the league's
    if "finals" in text:
        return 4
    if any(part in text for part in ("1st round", "first round",
                                     "second round", "round of 16")):
        return 1
    return 9


def postseason_round_groups(frame: pd.DataFrame) -> list | None:
    """Bracket grouping for a postseason table: [(round text, subframe)]
    in bracket order, or None when the frame carries no round data at
    all (a season committed before the collector captured it) -- the
    caller then renders the one plain table it always has. Every row
    lands in exactly one group, groups keep the frame's existing (date)
    order, and rounds ESPN left blank group under 'Round not recorded':
    an honest gap on screen, not a guessed round."""
    if "round" not in frame.columns:
        return None
    raw = frame["round"]
    text = raw.astype(str).str.strip()
    present = raw.notna() & ~text.str.lower().isin(("", "nan", "none"))
    if not present.any():
        return None
    values = raw.tolist()
    oks = present.tolist()
    ranks = [round_rank(v) if ok else 9 for v, ok in zip(values, oks)]
    labels = [round_display(v) if ok else "Round not recorded"
              for v, ok in zip(values, oks)]
    groups = []
    for rank, label in sorted(set(zip(ranks, labels))):
        keep = [r == rank and lab == label
                for r, lab in zip(ranks, labels)]
        groups.append((label, frame[keep]))
    return groups


def scoreboard_buckets(day_start) -> list:
    """ESPN `dates=` buckets (YYYYMMDD) that can hold a game starting
    during the local day beginning at `day_start`.

    ESPN counts a game by a US calendar date (verified: dates=20261023
    returns tips from 20:00Z to 02:00Z the next day -- one US evening),
    and every US zone sits behind UTC, so a game's bucket is its UTC date
    or the day before. A local day therefore spans a UTC date plus its
    edges: three buckets -- the day before, the day, the day after --
    cover it for ANY viewer zone. The superset is deliberate, because the
    loader then keeps only tips inside the local day, which is what makes
    an Auckland reader's 'today' (almost entirely the PREVIOUS US date's
    slate) appear at all: the old single-UTC-date ask fetched tomorrow's
    slate instead and reported no games."""
    start = day_start.astimezone(timezone.utc)
    return sorted({(start - timedelta(days=1)).strftime("%Y%m%d"),
                   start.strftime("%Y%m%d"),
                   (start + timedelta(days=1)).strftime("%Y%m%d")})


def local_day_games(frame: pd.DataFrame, day_start, day_end, tz) -> pd.DataFrame:
    """Scoreboard rows tipping inside [day_start, day_end), de-duplicated
    by game (the covering buckets can overlap) and carrying a local
    `time` column -- the viewer's day, not the server's."""
    starts = pd.to_datetime(frame["date"], utc=True, errors="coerce",
                            format="ISO8601")
    keep = (starts >= pd.Timestamp(day_start)) & (starts < pd.Timestamp(day_end))
    out = frame[keep].copy()
    out["time"] = starts[keep].dt.tz_convert(tz).dt.strftime("%Y-%m-%d %H:%M")
    return out.drop_duplicates(subset="game_id").sort_values("date")


@st.cache_data(ttl=60, show_spinner=False)
def load_today_scoreboard(league: str = "nba", tz_key: str = "UTC") -> tuple:
    """(today's games DataFrame, note) for TODAY in the VIEWER's day.

    tz_key is the zone name and part of the cache key on purpose:
    Streamlit's cache is shared across sessions, so neither the day
    fetched nor the local tip-off column may leak one viewer's clock to
    another. The covering ESPN buckets are pulled (each itself 60s
    cached), then filtered to tips inside the local day -- which is why a
    reader in New Zealand finally sees their own slate: it lives under
    the PREVIOUS US date, never under the server's UTC date. Empty (not
    an error) when there are none, the normal offseason state either
    way."""
    tz = viewer_tz(tz_key)
    day_start = datetime.now(tz).replace(hour=0, minute=0, second=0,
                                         microsecond=0)
    day_end = day_start + timedelta(days=1)
    frames, notes = [], []
    for bucket in scoreboard_buckets(day_start):
        frame, note = load_scoreboard(bucket, league)
        if not frame.empty:
            frames.append(frame)
        notes.append(note)
    live = sum(1 for text in notes if str(text).startswith("Live"))
    if live == len(notes):
        note = "Live (60s cache)"
    elif not live:
        note = "Offline fallback"
    else:
        note = "Live (60s cache); one date-bucket unreachable"
    if not frames:
        return pd.DataFrame(), note
    return (local_day_games(pd.concat(frames, ignore_index=True),
                            day_start, day_end, tz), note)


def _score_display(raw) -> str | None:
    """A competitor's `score` as the string the table shows.

    ESPN ships two shapes -- parsing._score_value documents the split:
    schedule/summary payloads carry {'value': 105.0, 'displayValue':
    '105'} while the scoreboard's live answer is a bare '125' string.
    Calling .get('displayValue') on that string raised inside
    load_scoreboard's per-event loop, the exception was swallowed by its
    honest-empty handler, and 'Today's games' reported Offline fallback
    while ESPN was answering: the slate simply never appeared. A missing
    score (unplayed) stays None, never 0."""
    if isinstance(raw, dict):
        raw = raw.get("displayValue", raw.get("value"))
    if raw is None or raw == "":
        return None
    return str(raw)


def _game_started(status_type: dict) -> bool:
    """Whether a game's scores mean anything right now.

    ESPN's status type carries `state` ('pre' | 'in' | 'post'), and a
    'pre' game answers score '0' -- a placeholder, not a result. This
    repo's rule is blanks, never a fabricated zero (the committed
    schedule tables ship '' and the standings caption says the same),
    so the scoreboard blanks until tip. The STATUS_* name is the
    fallback if `state` ever goes missing: only a game that has started
    names itself FINAL or IN_PROGRESS, and a postponed/canceled game
    must not show a zero either."""
    state = status_type.get("state")
    if state:
        return state in ("in", "post")
    return status_type.get("name") in ("STATUS_FINAL", "STATUS_IN_PROGRESS")


def _period_label(period):
    """'Q3' / 'OT' for ESPN's scoreboard period, which ships in TWO shapes
    (verified live Oct 2026): the live scoreboard answers a bare int (0
    before tip, 3 in the third quarter, 5+ for overtime) while other
    payloads carry {'number': 3, 'displayValue': 'Q3'}. 0 is the
    pre-game placeholder: no quarter has started, so None -- the cell
    falls back to the status word, never a fake quarter."""
    number = None
    if isinstance(period, dict):
        text = period.get("displayValue")
        if isinstance(text, str) and text.strip():
            return text.strip()
        number = period.get("number")
    elif isinstance(period, (int, float)):
        number = period
    try:
        number = int(number)
    except (TypeError, ValueError):
        return None
    if number < 1:
        return None
    if number == 5:
        return "OT"
    if number > 5:
        return f"{number - 4}OT"
    return f"Q{number}"


@st.cache_data(ttl=60, show_spinner=False)
def load_scoreboard(dates: str, league: str = "nba") -> tuple:
    """(scoreboard events DataFrame, note) for a YYYYMMDD date -- genuinely
    live ESPN call, used for 'games today'; empty (not an error) when there
    are none, which is the normal offseason state (either league's)."""
    try:
        payload = espn_api.get_scoreboard(dates, league)
        events = payload.get("events") or []
        rows = []
        for event in events:
            comps = event.get("competitions") or []
            if not comps:
                continue
            comp = comps[0]
            sides = {c.get("homeAway"): c for c in comp.get("competitors", [])}
            status_body = comp.get("status") or {}
            status_type = status_body.get("type") or {}
            started = _game_started(status_type)
            display_clock = status_body.get("displayClock")
            rows.append({
                "game_id": event.get("id"),
                "date": event.get("date"),
                "status": status_type.get("name"),
                # Live period + clock, kept raw-ish for display:
                # status_detail() composes them into the Status cell
                # ('Q3 4:32'). displayClock arrives formatted ('4:32.5');
                # the raw clock is seconds remaining -- either normalizes.
                "status_period": _period_label(status_body.get("period")),
                "status_clock": (display_clock
                                 if isinstance(display_clock, str)
                                 and ":" in display_clock
                                 else status_body.get("clock")),
                "home": sides.get("home", {}).get("team", {}).get("abbreviation"),
                "away": sides.get("away", {}).get("team", {}).get("abbreviation"),
                "home_score": (_score_display(sides.get("home", {}).get("score"))
                               if started else None),
                "away_score": (_score_display(sides.get("away", {}).get("score"))
                               if started else None),
            })
        return (pd.DataFrame(rows), data_age_note({}, True))
    except Exception:
        return (pd.DataFrame(), "Offline fallback")


# ---------------------------------------------------------------------------
# Fixture game detail: box score + play-by-play (NBA-app-style), live
# ---------------------------------------------------------------------------

def _broadcast_lines(raw) -> list:
    """ESPN `broadcasts` -> ['National: ESPN', 'Home: BlazerVision']."""
    if not isinstance(raw, list):
        return []
    lines = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        station = entry.get("station")
        if not station and isinstance(entry.get("media"), dict):
            station = (entry["media"].get("callLetters")
                       or entry["media"].get("name"))
        if not station:
            continue
        market = entry.get("market")
        market = market.get("type") if isinstance(market, dict) else None
        lines.append(f"{market}: {station}" if market else str(station))
    return lines


def _parse_plays(raw) -> list:
    """ESPN summary `plays` -> flat play-by-play rows: period, clock, the
    description, the running away:home score and a scoring flag (the NBA
    app's play-by-play core). Malformed entries are skipped, never raised --
    this renders live third-party JSON straight to a table."""
    if not isinstance(raw, list):
        return []
    rows = []
    for play in raw:
        if not isinstance(play, dict):
            continue
        text = play.get("text") or play.get("shortDescription") or ""
        if not isinstance(text, str) or not text.strip():
            continue
        period = play.get("period")
        clock = play.get("clock")
        rows.append({
            "period": (period.get("displayValue")
                       if isinstance(period, dict) else None),
            "clock": (clock.get("displayValue")
                      if isinstance(clock, dict) else None),
            "description": text.strip(),
            "score": f"{play.get('awayScore', '')}:{play.get('homeScore', '')}",
            "scoring": bool(play.get("scoringPlay")),
        })
    return rows


def _fmt_split(made, att) -> str:
    """'10-20' for a shooting split; blank when nothing was recorded (a DNP
    row is blank, never an invented 0-0)."""
    if pd.isna(made) and pd.isna(att):
        return ""
    made = 0 if pd.isna(made) else int(float(made))
    att = 0 if pd.isna(att) else int(float(att))
    return f"{made}-{att}"


def fmt_score(value) -> str:
    """Final score for the matchup line: '110' for ESPN's 110.0, '' when
    genuinely missing -- a blank never pretends to be a zero."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


_STATUS_WORDS = {
    "SCHEDULED": "Scheduled",
    "IN_PROGRESS": "In progress",
    "FINAL": "Final",
    "POSTPONED": "Postponed",
    "CANCELED": "Canceled",
    "CANCELLED": "Canceled",
    "HALFTIME": "Halftime",
    "SUSPENDED": "Suspended",
    "DELAYED": "Delayed",
    "TBD": "TBD",
}


def status_label(raw) -> str:
    """Human words for an ESPN status enum: STATUS_SCHEDULED is API
    plumbing, not UI copy, so today's slate, the postseason table and the
    game-detail line all render this instead of the raw token (the CSV
    exports keep the enum -- data, not display). Unknown tokens lose only
    their enum casing; empties stay empty, never an invented status."""
    text = str(raw or "").strip()
    if text.lower() in ("", "nan", "<na>"):
        return ""
    bare = text[7:] if text.startswith("STATUS_") else text
    return _STATUS_WORDS.get(
        bare.upper(), bare.replace("_", " ").capitalize())


def _clock_text(clock) -> str:
    """'4:32' for ESPN's game clock (seconds remaining in the period,
    sometimes already formatted, tenths trimmed); '' when absent or
    unparseable -- never an invented time."""
    if clock is None or clock == "":
        return ""
    text = str(clock).strip()
    if ":" in text:
        return text.split(".")[0]  # '4:32.5' -> '4:32'
    try:
        seconds = int(float(text))
    except ValueError:
        return ""
    if seconds < 0:
        return ""
    return f"{seconds // 60}:{seconds % 60:02d}"


def status_detail(status, period=None, clock=None) -> str:
    """The Status cell for a scoreboard row: the REAL period and clock for
    a game in progress ('Q3 4:32' -- what a viewer watching the score
    wants, refreshed with the slate's 60s cache), the human word for every
    other state (Scheduled / Halftime / Final / ...). A missing period or
    clock falls back to the word: the cell never invents a time."""
    word = status_label(status)
    if str(status or "").strip() != "STATUS_IN_PROGRESS":
        return word
    parts = [str(period).strip()] if period else []
    clock_text = _clock_text(clock)
    if clock_text:
        parts.append(clock_text)
    return " ".join(parts) or word


def render_box_sides(rows: pd.DataFrame, meta: dict) -> None:
    """Both teams' box-score lines side by side (the NBA app's two-column
    game box): starters then bench in ESPN's order, splits as made-attempted,
    DNP rows kept with a (DNP) marker -- absence is a real outcome."""
    if rows is None or rows.empty or "team_id" not in rows.columns:
        st.caption("No player lines in the summary payload for this game.")
        return
    left, right = st.columns(2)
    sides = ((left, meta.get("away_id"), meta.get("away_abbrev")),
             (right, meta.get("home_id"), meta.get("home_abbrev")))
    for col, team_id, abbrev in sides:
        with col:
            st.markdown(f"**{abbrev or 'Team'}**")
            side = rows[rows["team_id"] == team_id].copy()
            if side.empty:
                st.caption("No player lines for this team.")
                continue
            dnp = side.get("did_not_play")
            side["Player"] = side["player_name"].astype(str) + (
                dnp.map(lambda flag: " (DNP)" if flag else "")
                if dnp is not None else "")
            order = ["Player", "min", "pts", "reb", "ast", "stl", "blk", "to"]
            table = side[[c for c in order if c in side.columns]]
            for made, att, label in (("fgm", "fga", "FG"),
                                     ("fg3m", "fg3a", "3P"),
                                     ("ftm", "fta", "FT")):
                if made in side.columns and att in side.columns:
                    table[label] = [_fmt_split(m, a)
                                    for m, a in zip(side[made], side[att])]
            table = table.rename(columns={
                "min": "MIN", "pts": "PTS", "reb": "REB", "ast": "AST",
                "stl": "STL", "blk": "BLK", "to": "TO",
            })
            for col_name in ("MIN", "PTS", "REB", "AST", "STL", "BLK", "TO"):
                if col_name in table.columns:
                    table[col_name] = pd.to_numeric(
                        table[col_name], errors="coerce").astype("Int64")
            if "plus_minus" in side.columns:
                # +/- sits after the shooting splits (ESPN's own box order):
                # DNP and missing values stay blank, never a fabricated 0.
                table["+/-"] = pd.to_numeric(
                    side["plus_minus"], errors="coerce").astype("Int64")
            st.dataframe(table, hide_index=True, width="stretch")


def render_play_by_play(plays: list, league: str = "nba") -> None:
    """The full play-by-play with period and scoring filters (the NBA app's
    PBP view): every event with its clock and the running away:home score.
    Widget keys are league-suffixed -- both league tabs render their game
    detail in one script run."""
    st.markdown("**Play-by-play**")
    if not plays:
        st.caption("No play-by-play in ESPN's summary for this game "
                   "(not tipped off yet, or unavailable for this event).")
        return
    table = pd.DataFrame(plays)
    raw_periods = table["period"].tolist() if "period" in table.columns else []
    periods = [p for p in dict.fromkeys(raw_periods) if isinstance(p, str)]
    pcol, scol = st.columns([1, 1])
    period = pcol.selectbox("Period", ["All", *periods],
                            key=f"pbp_period_{league}")
    scoring_only = scol.checkbox("Scoring plays only",
                                 key=f"pbp_scoring_{league}")
    view = table if period == "All" else table[table["period"] == period]
    if scoring_only:
        view = view[view["scoring"]]
    view = view.rename(columns={"period": "Period", "clock": "Clock",
                                "description": "Play", "score": "Score"})
    view = view[[c for c in ("Period", "Clock", "Play", "Score")
                 if c in view.columns]]
    if view.empty:
        st.caption("No matching plays for these filters.")
        return
    st.dataframe(view, hide_index=True, width="stretch", height=360)


@st.cache_data(ttl=900, show_spinner=False)
def load_game_summary(game_id, league: str = "nba") -> tuple:
    """(meta dict, player rows, play-by-play rows, note) for ONE game: the
    fixture detail behind the Schedule tab's game picker.

    Fetched LIVE from ESPN's public summary endpoint -- the same payload the
    collector stores box scores from (free, unauthenticated, cached 15
    minutes) -- so the detail exists for every season with a schedule:
    previous seasons' finished games AND upcoming fixtures (tip-off, TV,
    venue), with no local box-score file required. Honest failure: an
    unreachable endpoint or a payload that is not THIS game returns empty
    content with a note saying why, never another game's data."""
    try:
        import parsing

        payload = espn_api.get_event_summary(game_id, league)
        meta, rows = parsing.parse_summary(payload, league)
    except Exception:
        return ({}, [], [], f"Live game detail for game {game_id} "
                            "unavailable: ESPN unreachable from this session")
    if not meta or str(meta.get("game_id")) != str(game_id):
        return ({}, [], [], f"No usable summary on ESPN for game {game_id}")
    info = payload.get("gameInfo") or {}
    venue = info.get("venue") if isinstance(info.get("venue"), dict) else {}
    meta["venue"] = venue.get("fullName")
    meta["airings"] = _broadcast_lines(payload.get("broadcasts"))
    return meta, rows, _parse_plays(payload.get("plays")), \
        "Live ESPN summary (15 min cache)"


@st.cache_data(ttl=300, show_spinner=False)
def load_positions(league: str = "nba") -> pd.DataFrame:
    """Current player -> position map (optimizer pool + Court View formation)."""
    payload = _read_fallback("dashboard_positions.json", league)
    return pd.DataFrame(payload.get("players", []))


@st.cache_data(ttl=300, show_spinner=False)
def load_awards(season: str = None, league: str = "nba") -> tuple:
    """(season payload, note) -- award races + stat leaders computed LOCALLY
    from the collected box scores (src/collector/awards.py) and committed as
    data/dashboard_awards.json (the WNBA's as data/dashboard_wnba_awards.json).
    There is deliberately no live API for these,
    so the note states the computation stamp rather than implying live.

    The committed file carries EVERY collected season under "seasons"
    (2010-11 -> present NBA; 2010 -> present WNBA); `season` picks one. A
    season with no collected
    games (2026-27 before tip-off) gets an EMPTY payload and an honest note --
    never the previous season's races under the new label. The legacy
    single-season envelope (no "seasons" key) still loads."""
    payload = _read_fallback("dashboard_awards.json", league)
    seasons = payload.get("seasons")
    if not seasons:
        if not payload.get("races"):
            return (payload, "No committed award data yet: computed where "
                              "raw box scores exist "
                              "(refresh_dashboard_fallbacks.py)")
        data, actual = payload, payload.get("season")
    else:
        requested = season or ""
        if requested in seasons:
            actual = requested
        elif not requested:
            actual = max(seasons)
        else:
            # Nothing collected for the requested season (2026-27 before
            # tip-off): empty state, no fallback to another season's data.
            return ({"season": requested, "races": {}, "leaders": {}},
                    f"{requested} has no collected games yet: award races "
                    f"appear once the season starts (newest data: "
                    f"{max(seasons)})")
        data = seasons[actual] or {}
        if not data.get("races"):
            return (data, "No committed award data yet: computed where "
                           "raw box scores exist "
                           "(refresh_dashboard_fallbacks.py)")
    stamp = payload.get("_generated_utc")
    note = (f"Computed from collected box scores, as of {stamp}" if stamp
            else "Computed from collected box scores")
    return (data, note)


@st.cache_data(ttl=300, show_spinner=False)
def load_hotform(season: str = None, league: str = "nba") -> tuple:
    """(rows, meta, note) -- who's-hot board from
    data/dashboard_hotform.json: each player's mean Game Score over his
    last N games vs his own season mean, computed from the CURRENT
    season's collected box scores by refresh_dashboard_fallbacks.py (the
    deployed app cannot scan ~2,000 raw game files itself).

    The file carries exactly ONE season -- the one being played -- so a
    request for any other season gets an empty board and an honest note,
    never a stale hot list under the wrong label. `meta` repeats the
    window/sample thresholds the collector used, so the UI's caption
    states them verbatim instead of hardcoding a second copy."""
    payload = _read_fallback("dashboard_hotform.json", league)
    if not payload:
        return ([], {}, "No committed hot-form data yet: computed where "
                        "raw box scores exist (refresh_dashboard_fallbacks.py)")
    meta = {k: payload.get(k) for k in
            ("season", "window", "min_gp", "min_window", "top", "formula")}
    stamp = payload.get("_generated_utc")
    note = (f"Computed from collected box scores, as of {stamp}" if stamp
            else "Computed from collected box scores")
    rows = payload.get("players") or []
    if season and str(season) != str(payload.get("season")):
        return ([], meta,
                f"Hot form tracks the season being played "
                f"({payload.get('season', '—')}), not {season}: switch the "
                "season selector to see it (it is never rebuilt for a "
                "finished season)")
    return (rows, meta, note)


@st.cache_data(ttl=300, show_spinner=False)
def load_projection_accuracy(season: str, league: str = "nba") -> tuple:
    """(buckets, meta, note) -- how accurate the near-term projections have
    actually been for `season`, from data/dashboard_projection_accuracy.json.

    Each stored projection (kept by refresh_dashboard_fallbacks.py in a
    horizon-bucketed ledger) is settled against the real final once its
    game's box score exists, then aggregated per horizon bucket. `meta`
    repeats the scoring weights the collector used and the settlement
    counts, so the UI's caption states them verbatim instead of keeping a
    second copy. A season without a ledger is an honest empty with a note
    saying why -- never another season's numbers under this label."""
    payload = _read_fallback("dashboard_projection_accuracy.json", league)
    if not payload:
        return ([], {}, "No committed projection-accuracy data yet: "
                        "computed where raw box scores exist "
                        "(refresh_dashboard_fallbacks.py)")
    entry = (payload.get("seasons") or {}).get(str(season))
    if not entry:
        return ([], {}, f"No projection ledger for {season}: the ledger "
                        "records projections from the season it first runs "
                        "in, so earlier seasons have no accuracy record.")
    meta = {
        "season": str(season),
        "weights": payload.get("weights") or {},
        "scored": entry.get("scored", 0),
        "no_player_row": entry.get("no_player_row", 0),
        "dnp_zero": entry.get("dnp_zero", 0),
        "pending": entry.get("pending", 0),
    }
    stamp = payload.get("_generated_utc")
    note = (f"Settled against real finals, as of {stamp}" if stamp
            else "Settled against real finals")
    return (entry.get("buckets") or []), meta, note


@st.cache_data(ttl=300, show_spinner=False)
def load_awards_career(league: str = "nba") -> tuple:
    """(alltime dict, goat dict, window dict, note) -- the cross-season
    sections of the committed awards file (per league): career totals across
    every collected season (2010-11 -> present NBA, 2010 -> present WNBA),
    the GOAT ladder built from them,
    and the window descriptor. The note prefers the envelope's own
    career_note (history.py's verbatim pool/honours description with the
    ESPN-quirks disclosure) and falls back to the generic stamp."""
    payload = _read_fallback("dashboard_awards.json", league)
    stamp = payload.get("_generated_utc")
    note = payload.get("career_note") or (
        f"Computed from collected box scores, as of {stamp}" if stamp
        else "Computed from collected box scores")
    return (payload.get("alltime") or {}, payload.get("goat") or {},
            payload.get("window") or {}, note)


@st.cache_data(ttl=300, show_spinner=False)
def load_games_by_season(league: str = "nba") -> dict:
    """{season label: collected box-score count} from the awards envelope's
    inventory (refresh_dashboard_fallbacks._games_by_season -- every raw
    season dir, 0 included, so the upcoming season shows honestly empty)."""
    payload = _read_fallback("dashboard_awards.json", league)
    counts = payload.get("games_by_season")
    return counts if isinstance(counts, dict) and counts else {}


def sidebar_inventory(inventories: list) -> None:
    """One sidebar expander for EVERY league's box-score inventory: the
    header carries the grand total, each league its own bold group of
    per-season counts inside -- one sidebar row where there used to be one
    expander per league, so the selector's whole range stays auditable at
    a glance. A league with no inventory file is skipped, and with nothing
    collected at all the expander is absent (an honest empty, like the
    per-league version before it)."""
    groups = [(leagues.display(league), counts, options)
              for league, counts, options in inventories if counts]
    if not groups:
        return
    total = sum(int(v or 0) for _, counts, _ in groups
                for v in counts.values())
    with st.expander(f"Games collected · {total:,} total"):
        for label, counts, options in groups:
            st.markdown(f"**{label}**")
            for option in options:
                st.caption(f"{option} · {int(counts.get(option) or 0):,}")


@st.cache_data(ttl=300, show_spinner=False)
def load_players(league: str = "nba") -> tuple:
    """(players dict keyed by player id, meta, note) -- the Player Profile
    index data/dashboard_players.json (career lines, per-season logs,
    official honours, GOAT ranks). Written only after a successful history
    build, so an absent file is an honest empty, not an error."""
    payload = _read_fallback("dashboard_players.json", league)
    players = payload.get("players") or {}
    meta = payload.get("meta") or {}
    stamp = payload.get("_generated_utc")
    note = (f"ESPN career lines + official honours for "
            f"{len(players):,} players, as of {stamp}" if stamp
            else f"ESPN career lines + official honours for "
                 f"{len(players):,} players")
    return (players, meta, note)


FINAL_MVP_SHOW = 10  # Finals MVP tracker rows rendered (current season first)
FINALS_MVP_FORMULA_SHOW = 5  # calculator formula rows under the verdict row
LIVE_MVP_SHOW = 10  # live in-season MVP tracker rows rendered
LIVE_ROY_SHOW = 10  # live in-season ROY tracker rows rendered


@st.cache_data(ttl=300, show_spinner=False)
def load_finals_mvp(league: str = "nba") -> tuple:
    """(rows, note) -- the official Finals MVP tracker off the committed
    index's `finals_mvp` map (history build: one entry per decided season,
    winner + champion team ref from ESPN's award index). Newest first, and
    the CURRENT season rides on top as an honest pending row until ESPN
    publishes a winner (offseason or Finals in progress). Team names come
    from the committed franchise list; an id it doesn't know keeps the row
    season-only instead of a guessed name."""
    payload = _read_fallback("dashboard_players.json", league)
    finals = payload.get("finals_mvp") or {}
    teams = {int(t["team_id"]): t for t in
             (_read_fallback("dashboard_teams.json", league)
              .get("teams") or []) if t.get("team_id")}
    rows = []
    for key in sorted(finals, key=lambda k: int(k), reverse=True):
        season = espn_api.season_label(int(key), league)
        for winner in finals.get(key) or []:
            team = teams.get(int(winner.get("team_id") or 0)) or {}
            rows.append({
                "season": season,
                "player_id": winner.get("player_id"),
                "player_name": winner.get("player_name"),
                "team_abbrev": team.get("abbrev"),
                "team_name": team.get("display_name"),
            })
    current = espn_api.current_season_label(league=league)
    if not any(r.get("season") == current for r in rows):
        rows.insert(0, {"season": current, "pending": True,
                        "player_name": None})
    decided = [r for r in rows if not r.get("pending")]
    if decided:
        seasons = {r["season"] for r in decided}
        note = (f"Official ESPN award index: {len(seasons)} decided seasons, "
                f"{decided[-1]['season']} through {decided[0]['season']} · "
                f"{data_age_note(payload, False)}")
    else:
        note = (f"No Finals MVP seasons in the committed index · "
                f"{data_age_note(payload, False)}")
    return (rows, note)


@st.cache_data(ttl=900, show_spinner=False)
def load_finals_series(season: str, league: str = "nba") -> tuple:
    """(formula rows, info dict, note) -- the Finals MVP calculator's series
    side: awards.finals_mvp_rows (the season MVP formula, on the series)
    over LIVE ESPN Finals box scores for the SELECTED season.

    Bootstrap: the committed postseason file names the season's last
    completed game; its summary's playoff-series block carries every Finals
    game's id (verified on every tested season, 2012 WNBA through 2026
    NBA). NBA series blocks say 'NBA Finals' outright; WNBA blocks say a
    generic 'Playoff Series' for every round (verified 2012-2025), so a
    generic block counts as the Finals only when it is the season's LAST
    series (no later committed game) or sits in the best-of-7 slot the
    modern WNBA Finals uses. Every series game's box score is then parsed
    like any other game. Honest states, never a guess: Finals not played
    (or not identifiable) yet, any series game unreachable (a partial
    series would move every per-game number, so no rows at all), or ESPN
    down -- the same wording the Schedule tab's game detail uses."""
    import parsing  # noqa: E402  (src/collector on sys.path via the app)

    frame, _post_note = load_postseason_schedule(season, league)
    empty = frame if isinstance(frame, pd.DataFrame) else pd.DataFrame()
    done = (empty[empty["status"] == "STATUS_FINAL"]
            if "status" in empty.columns else empty)
    if done.empty:
        return ([], {}, f"{season}'s Finals isn't in the record yet: no "
                        "completed postseason games committed for the season")
    done = done.sort_values("date")
    latest_id = str(done.iloc[-1]["game_id"])
    # Season over? The chronologically last committed game IS this completed
    # game (no scheduled games after it) -- the generic-series tiebreaker.
    ordered = empty.sort_values("date")
    season_over = str(ordered.iloc[-1].get("status")) == "STATUS_FINAL"
    try:
        payload = espn_api.get_event_summary(latest_id, league)
    except Exception:
        return ([], {}, "Live Finals box scores unavailable: ESPN "
                        "unreachable from this session (the series formula "
                        "reads every Finals game's box score live)")
    comps = (payload.get("header") or {}).get("competitions") or [{}]
    series = None
    for block in comps[0].get("series") or []:
        if block.get("type") != "playoff":
            continue
        desc = str(block.get("description") or "")
        if "Finals" in desc and "Conference" not in desc:
            series = block
            break
        if desc in ("", "Playoff Series") and (
                int(block.get("totalCompetitions") or 0) >= 7 or season_over):
            series = block
            break
    if series is None:
        return ([], {}, f"{season}'s Finals isn't in the record yet: the "
                        "latest completed postseason game isn't a Finals "
                        "game on ESPN")
    game_ids = [str(e.get("id")) for e in (series.get("events") or [])
                if e.get("id")]
    if latest_id not in game_ids:
        game_ids.append(latest_id)
    rows: list = []
    metas: list = []
    for gid in game_ids:
        try:
            meta, game_rows = parsing.parse_summary(
                espn_api.get_event_summary(gid, league), league)
        except Exception:
            return ([], {}, f"Live Finals box scores unavailable: game "
                            f"{gid} is unreachable -- every Finals game "
                            "counts in the formula")
        if not (meta.get("home_score") and meta.get("away_score")):
            continue  # a scheduled game in the series list: no box score yet
        metas.append(meta)
        rows.extend(game_rows)
    if not metas:
        return ([], {}, f"{season}'s Finals has no completed games on ESPN "
                        "yet")
    formula_rows, min_gp = awards.finals_mvp_rows(rows, metas)
    records = awards.series_results(metas)
    standings = " · ".join(
        f"{team} {rec['wins']}-{rec['losses']}"
        for team, rec in sorted(records.items(),
                                key=lambda kv: -kv[1]["win_pct"]))
    info = {"min_gp": min_gp, "games": len(metas), "standings": standings}
    note = (f"Live ESPN Finals box scores (15 min cache): "
            f"{len(game_ids)} series games, {len(metas)} played")
    return (formula_rows, info, note)


@st.cache_data(ttl=600, show_spinner=False)
def load_live_mvp_race(season: str, league: str = "nba") -> tuple:
    """(ranked rows, note) -- the LIVE in-season MVP race for the season
    being played right now: ESPN's leaderboards (top 50 each of PPG/RPG/
    APG) pick the candidates, their per-athlete season totals feed the
    EXACT formula the committed races use (one in-season qualifier: half
    the busiest team's games, rounded up, floored at 1 -- the season rule
    scaled to a season still being played), and the live standings supply
    the win percentage, team ids mapped onto the row abbrevs by the
    committed teams file.

    Honest states, never another season's race: ESPN unreachable, an
    empty leaderboard, no games yet -- and standings that fail degrade to
    a neutral 0.5 win% for EVERY team, said in the note rather than
    silently. Names are fetched per rendered row (live_athlete_name), so
    this burst stays leaders + one totals call per candidate."""
    import espn_api
    import parsing

    try:
        year = espn_api.season_param(season, league)
        candidates = parsing.parse_leader_candidates(
            espn_api.get_leaders(year, league, limit=50))
    except Exception as exc:
        return ([], f"Live MVP race unavailable: ESPN unreachable from "
                    f"this session ({type(exc).__name__})")
    if not candidates:
        return ([], "Live MVP race has no candidates yet: ESPN's "
                    "leaderboards answered empty.")
    # Team ids -> the abbrevs the ladder rows (and mvp_rows' records
    # lookup) carry, off the committed franchise list for this league.
    abbrevs = {int(t["team_id"]): t.get("abbrev") for t in
               (_read_fallback("dashboard_teams.json", league)
                .get("teams") or []) if t.get("team_id")}
    by_abbrev = {abbrev: team_id for team_id, abbrev in abbrevs.items()
                 if abbrev}
    rows: list = []
    for candidate in candidates:
        line = live_athlete_line(candidate["player_id"], year, league)
        if not line or not line.get("gp"):
            continue          # no games this season: nothing to rank yet
        rows.append({**line, "starts": 0, "minutes": 0,
                     "player_id": candidate["player_id"],
                     "player_name": f"Player {candidate['player_id']}",
                     "team_abbrev": abbrevs.get(candidate["team_id"] or 0)
                     or ""})
    if not rows:
        return ([], "Live MVP race has no qualified games yet: the "
                    "leaderboards answered, but nobody's played.")
    standings_note = "standings live"
    records: dict = {}
    try:
        for record in parsing.parse_standings(
                espn_api.get_standings(year, league)):
            abbrev = by_abbrev.get(int(record.get("team_id") or 0))
            if not abbrev:
                continue
            wins = int(record.get("wins") or 0)
            losses = int(record.get("losses") or 0)
            records[abbrev] = {
                "wins": wins, "losses": losses,
                "win_pct": (wins / (wins + losses))
                if (wins + losses) else 0.5}
    except Exception:
        standings_note = ("standings unreachable: every team's win% held "
                          "at a neutral 0.5")
    qualifier = awards.in_season_min_gp(
        max(int(r.get("gp") or 0) for r in rows))
    ranked = awards.mvp_rows(rows, records, qualifier)
    note = (f"Live ESPN leaders + season totals (10 min cache): "
            f"{len(candidates)} candidates, top {len(ranked)} ranked "
            f"(qualifier: ≥{qualifier} GP) · {standings_note}")
    return (ranked, note)


@st.cache_data(ttl=600, show_spinner=False)
def load_live_rookie_race(season: str, league: str = "nba") -> tuple:
    """(ranked rows, note) -- the LIVE in-season Rookie of the Year race
    for the season being played right now: ESPN's leaderboards pick the
    candidates, each candidate's athlete PROFILE decides rookie status
    (draft year == the season's START year -- the 2025 draft plays 2025-26,
    the 2026 WNBA draft plays 2026), and the confirmed rookies' own season
    totals feed the SAME formula the committed ROY race ranks by (one
    in-season qualifier: the MVP tracker's rule). No standings call: the
    ROY formula has no team-record scaling, so the burst stays leaders +
    one profile per candidate + one totals call per confirmed rookie.

    Honest states, never another season's race: ESPN unreachable (leaders
    or profiles), an empty leaderboard, and no drafted rookie with a game
    among the candidates. Undrafted first-year players carry no draft year
    on ESPN, so their rookie status can't be confirmed -- skipped and said
    in the note, never guessed. Draft profiles also carry each rendered
    row's name, so rows render without extra calls."""
    import espn_api
    import parsing

    start = awards.season_start_year(season)
    try:
        year = espn_api.season_param(season, league)
        candidates = parsing.parse_leader_candidates(
            espn_api.get_leaders(year, league, limit=50))
    except Exception as exc:
        return ([], f"Live ROY race unavailable: ESPN unreachable from "
                    f"this session ({type(exc).__name__})")
    if not candidates:
        return ([], "Live ROY race has no candidates yet: ESPN's "
                    "leaderboards answered empty.")
    # Team ids -> the abbrevs the ladder rows carry, off the committed
    # franchise list for this league (same mapping as the MVP tracker).
    abbrevs = {int(t["team_id"]): t.get("abbrev") for t in
               (_read_fallback("dashboard_teams.json", league)
                .get("teams") or []) if t.get("team_id")}
    rows: list = []
    profiles_seen = 0
    undrafted = 0
    for candidate in candidates:
        profile = live_athlete_profile(candidate["player_id"], league)
        if not profile:
            continue                    # unreachable: skipped, counted below
        profiles_seen += 1
        draft_year = int((profile.get("draft") or {}).get("year") or 0)
        if not draft_year:
            undrafted += 1              # no draft data on ESPN: unknown
            continue
        if draft_year != start:
            continue                    # a veteran on the leaderboards
        line = live_athlete_line(candidate["player_id"], year, league)
        if not line or not line.get("gp"):
            continue                    # drafted this year, hasn't played
        rows.append({**line, "starts": 0, "minutes": 0,
                     "player_id": candidate["player_id"],
                     "player_name": (profile.get("displayName")
                                     or profile.get("fullName")
                                     or f"Player {candidate['player_id']}"),
                     "team_abbrev": abbrevs.get(candidate["team_id"] or 0)
                     or ""})
    if profiles_seen == 0:
        return ([], "Live ROY race unavailable: ESPN athlete profiles are "
                    "unreachable from this session, so no candidate's "
                    "draft class could be confirmed.")
    if not rows:
        return ([], f"Live ROY race has no candidates yet: no player from "
                    f"ESPN's {start} draft class is on the leaderboards "
                    f"with a game played"
                    + (f" ({undrafted} leader(s) carried no draft data)"
                       if undrafted else "")
                    + ".")
    qualifier = awards.in_season_min_gp(
        max(int(r.get("gp") or 0) for r in rows))
    ranked = awards.roy_rows(rows, {int(r["player_id"]) for r in rows},
                             qualifier)
    note = (f"Live ESPN leaders + draft classes + season totals (10 min "
            f"cache): {len(candidates)} candidates, {len(ranked)} drafted "
            f"rookie(s) ranked (qualifier: ≥{qualifier} GP) · rookies = "
            f"ESPN's {start} draft class"
            + (f" · {undrafted} leader(s) without draft data skipped"
               if undrafted else ""))
    return (ranked, note)


@st.cache_data(ttl=3600, show_spinner=False)
def live_athlete_line(player_id: int, year: int, league: str = "nba") -> dict:
    """One live candidate's season totals (cached an hour: the tracker's
    per-candidate burst amortizes across rerenders and tab flips; only the
    expired hour refetches). An unreachable athlete answers {} and is
    skipped -- the note reports candidates vs ranked, so the gap shows."""
    import espn_api
    import parsing

    try:
        return parsing.parse_athlete_stats(
            espn_api.get_athlete_season_stats(player_id, year, league))
    except Exception:
        return {}


@st.cache_data(ttl=3600, show_spinner=False)
def live_athlete_profile(player_id: int, league: str = "nba") -> dict:
    """One live candidate's athlete profile (cached an hour: the name AND
    the draft class come off this ONE call, so the MVP tracker's row-name
    lookups and the ROY tracker's rookie filter share the same fetch).
    An unreachable athlete answers {} -- callers keep their honest
    fallbacks ('Player {id}', unconfirmed rookie status), never a guess."""
    import espn_api

    try:
        return espn_api.get_athlete(player_id, league) or {}
    except Exception:
        return {}


@st.cache_data(ttl=3600, show_spinner=False)
def live_athlete_name(player_id: int, league: str = "nba") -> str:
    """A live candidate's display name -- the leaders/statistics payloads
    carry ids and $refs only, so RENDERED rows pay one profile call each
    (cached an hour through live_athlete_profile, never the whole
    candidate pool). 'Player {id}' keeps a profile hiccup from blanking a
    rendered row."""
    profile = live_athlete_profile(player_id, league)
    return (profile.get("displayName") or profile.get("fullName")
            or f"Player {player_id}")


def current_season_label(league: str = "nba") -> str:
    """The season the league is playing right now (or entering, in the
    offseason) -- espn_api's calendar rule, exposed here so app.py keeps
    its single dependency surface (it never imports the API client)."""
    return espn_api.current_season_label(league=league)


@st.cache_data(ttl=300, show_spinner=False)
def load_official_winners(season: str, league: str = "nba") -> dict:
    """{race: [{player_id, player_name}...]} for the season LABEL's year --
    the official side of the Awards Ladder's official-vs-algorithm
    verdicts, off the committed index's `official_winners` map (history
    build: ESPN's award index, the five race awards' winners per season).
    An empty dict is an honest gap (the award isn't announced yet, or the
    season predates the index) -- never another season's data."""
    year = str(espn_api.season_param(season, league))
    payload = _read_fallback("dashboard_players.json", league)
    return (payload.get("official_winners") or {}).get(year) or {}


@st.cache_data(ttl=3600, show_spinner=False)
def load_metrics(league: str = "nba") -> dict:
    name = "metrics.json" if leagues.validate(league) == "nba" \
        else "metrics_wnba.json"
    path = REPO_ROOT / "models" / name
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        _record_fallback_error(
            f"models/{name} is unreadable: the sidebar shows the "
            "'train first' note instead of stale numbers."
        )
        return {}


@st.cache_data(ttl=3600, show_spinner=False)
def load_leaderboards(league: str = "nba") -> tuple:
    """(leaders DataFrame, note) -- last completed season's per-player totals
    from data/processed/dashboard[_wnba]_leaderboards.json."""
    path = Path(leagues.named_path(
        str(DATA_DIR / "processed"), "dashboard_leaderboards.json", league))
    if not path.exists():
        return (pd.DataFrame(), "")
    # The file is a JSON object envelope (season/leaders/source/_generated_utc).
    try:
        with open(path, encoding="utf-8") as f:
            envelope = json.load(f)
    except (json.JSONDecodeError, OSError):
        _record_fallback_error(
            f"{path.name} is unreadable: no "
            "leaderboard to show until the next refresh rewrites it."
        )
        return (pd.DataFrame(), "")
    note = data_age_note(envelope, False)
    if envelope.get("season"):
        note = f"{note} · season {envelope['season']}"
    return (pd.DataFrame(envelope.get("leaders", [])), note)


def current_season(league: str = "nba") -> str:
    return espn_api.current_season_label(league=league)


def latest_season_with_data(league: str = "nba") -> str:
    """Newest season label that has a committed schedule (per-season file or
    legacy envelope); used as the default season selector value in the
    offseason, when the 'current' season's schedule may not exist yet."""
    current = current_season(league)
    payload = _read_fallback("dashboard_schedule.json", league)
    seasons = payload.get("seasons") or {}
    with_games = [label for label, entry in seasons.items()
                  if (int(entry.get("games") or 0) if isinstance(entry, dict)
                      else len(entry or []))]
    if with_games:
        return max(with_games)
    if payload.get("games"):
        return payload.get("season", current)
    return current


def season_options(league: str = "nba") -> list:
    """Selectable seasons for the sidebar: every season from the project's
    first collected year (2010-11 NBA / 2010 WNBA) through the current one --
    the upcoming season included -- unioned with whatever the committed files
    and raw dirs actually carry, newest first. The contiguous range is
    generated so the full list shows even on a deploy without data/raw/
    (Streamlit Cloud), which previously only offered the two committed
    fallback seasons. Label shapes never collide across leagues ('2025-26'
    vs '2026'), so one selector per league can share a deep link."""
    labels = set()
    for name in ("dashboard_schedule.json", "dashboard_standings.json",
                 "dashboard_awards.json"):
        payload = _read_fallback(name, league)
        if payload.get("season"):
            labels.add(str(payload["season"]))
        for key in (payload.get("seasons") or {}):
            labels.add(str(key))
    raw_dir = _league_sub("raw", league)
    pattern = leagues.season_dir_re(league)
    if raw_dir.exists():
        for entry in raw_dir.iterdir():
            if entry.is_dir() and pattern.fullmatch(entry.name):
                labels.add(entry.name)
    current = current_season(league)
    if current:
        labels.add(str(current))
    try:
        last_end = min(int(str(current)[:4]), 2100)
    except (TypeError, ValueError):
        last_end = 0
    first = int(str(leagues.first_season(league))[:4])
    if league == "wnba":
        # Single calendar-year labels: 2010 -> current.
        for year in range(first, max(last_end, first) + 1):
            labels.add(str(year))
    else:
        # End-year labels: 2010-11 -> current.
        for end_year in range(first + 1, max(last_end, first) + 1):
            labels.add(f"{end_year - 1}-{str(end_year)[2:]}")
    return sorted(labels, reverse=True)


def default_season_index(options: list, league: str = "nba") -> int:
    """Index of the newest season with COLLECTED games (awards file keys);
    0 when unknown. The upcoming season stays selectable but never leads
    the app -- until its games are actually collected, every panel would
    otherwise open on a fallback."""
    if not options:
        return 0
    payload = _read_fallback("dashboard_awards.json", league)
    collected = [s for s in (payload.get("seasons") or {}) if s in options]
    if collected:
        return options.index(max(collected))
    return 0


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Muse UI kit (NBA #17): proof strip, freshness badge, friendly empty
# states, skeletons, shared footer. Mirrors the FPL-Analytics kit of the
# same names so the three apps read as one product suite.
# ---------------------------------------------------------------------------

def _utc_age(stamp, now=None) -> str:
    """'2 h ago'-style age for a UTC stamp ('2026-12-28T22:33:55Z').''"""
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = max(0, int(
        ((now or datetime.now(timezone.utc))
         - moment.astimezone(timezone.utc)).total_seconds()))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 48 * 3600:
        return f"{seconds // 3600} h ago"
    return f"{seconds // (24 * 3600)} d ago"


def _latest_data_stamp():
    """Newest `_generated_utc` across the committed data JSONs, or None."""
    stamps = []
    for path in sorted(DATA_DIR.glob("*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            continue
        if isinstance(payload, dict) and payload.get("_generated_utc"):
            stamps.append(str(payload["_generated_utc"]))
    return max(stamps) if stamps else None


def _data_is_stale(stamp, now=None) -> bool:
    """True when the newest committed data stamp is older than the
    staleness threshold (14 days) -- the amber state."""
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return False
    seconds = max(0, int(
        ((now or datetime.now(timezone.utc))
         - moment.astimezone(timezone.utc)).total_seconds()))
    return seconds > 14 * 24 * 3600


def _latest_season_with_rows(seasons: dict) -> tuple | None:
    """Newest season key whose block carries settled rows, else None."""
    for season in sorted((seasons or {}).keys(), reverse=True):
        block = (seasons or {}).get(season) or {}
        overall = block.get("overall") or {}
        if int(overall.get("n") or 0) > 0:
            return season, block
    return None


def load_proof_items():
    """Hero proof numbers (Muse #20): honest, per league, labelled.

    Live chips come from the settled projection ledger accuracy payloads:
    model MAE vs naive MAE on the SAME rows (the payload's ``naive`` block
    is computed only over rows that have a naive baseline), plus the
    overall live bias (actual - projected over all settled rows -- the
    shipped projections underpredict when this is positive; disclosed,
    not silently corrected). Backtest chips come from
    dashboard_backtest.json out-of-sample evaluation and are labelled
    backtest. The old strip quoted the in-sample horizon-calibration
    ``mae_after`` (a shift fitted on the same rows it scored), which is
    not the shipped projections' accuracy -- never quote it again.
    A league with no settled rows says so instead of borrowing the
    other league's numbers.
    """
    items = []

    # --- Live settled (per league) ---
    for league in ("nba", "wnba"):
        label = leagues.display(league)
        acc = _read_fallback("dashboard_projection_accuracy.json", league) or {}
        found = _latest_season_with_rows(acc.get("seasons") or {})
        if not found:
            items.append(f"Live {label} settled: none yet (n=0)")
            continue
        season, block = found
        naive = block.get("naive") or {}
        overall = block.get("overall") or {}
        if naive.get("model_mae") is not None and naive.get("mae") is not None:
            bias_txt = ""
            overall_bias = overall.get("bias")
            if overall_bias is not None:
                bias_txt = (
                    f"; bias {float(overall_bias):+.2f} overall "
                    f"(n={int(overall.get('n') or 0):,})"
                )
            items.append(
                f"Live {label} settled ({season}): "
                f"{float(naive['model_mae']):.2f} vs naive "
                f"{float(naive['mae']):.2f} same-row (n={int(naive.get('n') or 0):,})"
                f"{bias_txt}"
            )
        elif overall.get("mae") is not None:
            items.append(
                f"Live {label} settled ({season}): MAE "
                f"{float(overall['mae']):.2f} (n={int(overall.get('n') or 0):,}; "
                f"no naive baseline on these rows)"
            )

    # --- Backtest (out-of-sample, labelled, per league) ---
    backtest = _read_fallback("dashboard_backtest.json", "nba") or {}
    for league in ("nba", "wnba"):
        label = leagues.display(league)
        league_block = ((backtest.get("leagues") or {}).get(league) or {})
        seasons = ((league_block.get("evaluation") or {}).get("seasons")) or {}
        rendered = False
        for season in sorted(seasons.keys(), reverse=True):
            block = seasons.get(season) or {}
            model = block.get("model") or {}
            naive = block.get("naive") or {}
            if model.get("mae") is not None and naive.get("mae") is not None:
                items.append(
                    f"Backtest {label} ({season}): {float(model['mae']):.2f} "
                    f"vs naive {float(naive['mae']):.2f} "
                    f"(n={int(block.get('n') or model.get('n') or 0):,})"
                )
                rendered = True
                break
        if not rendered:
            items.append(f"Backtest {label}: no committed evaluation yet")
    return items


def render_proof_strip():
    """Hero proof strip (Muse #17/#20): live settled MAE vs naive on the
    same rows per league (with overall bias disclosed) plus labelled
    out-of-sample backtest MAE, from committed payloads, plus the
    data-freshness badge. Nothing is hard-coded; no in-sample
    horizon-calibration numbers."""
    items = load_proof_items()
    chips_html = "".join(
        f'<span class="na-proof-chip">{item}</span>' for item in items
    )
    st.markdown(
        f'<div class="na-proof-strip">{chips_html}</div>',
        unsafe_allow_html=True,
    )
    render_freshness_badge()


def render_freshness_badge():
    """Data-freshness badge: the age of the newest committed data stamp;
    amber when that stamp is older than the staleness threshold."""
    stamp = _latest_data_stamp()
    if not stamp:
        return
    age = _utc_age(stamp)
    stale = _data_is_stale(stamp)
    cls = "na-fresh-badge is-stale" if stale else "na-fresh-badge"
    state = "stale" if stale else "fresh"
    label = f"Updated {age}" if age else "Updated"
    st.markdown(
        f'<span class="{cls}"><span class="na-fresh-dot"></span>'
        f"{label} · {state} data</span>",
        unsafe_allow_html=True,
    )


def render_empty_state(title: str, hint: str = "") -> None:
    """Friendly empty state (Muse #17) instead of a bare info/spinner."""
    hint_html = f'<div class="na-empty-hint">{hint}</div>' if hint else ""
    st.markdown(
        f'<div class="na-empty-state"><div class="na-empty-title">{title}</div>'
        f"{hint_html}</div>",
        unsafe_allow_html=True,
    )


def render_skeleton(rows: int = 3, label: str = "Loading…") -> None:
    """Loading skeleton bars (Muse #17). Pure CSS shimmer; the global
    prefers-reduced-motion rule already disables it."""
    st.caption(label)
    for _ in range(max(1, int(rows))):
        st.markdown('<div class="na-skeleton-bar"></div>', unsafe_allow_html=True)


def render_footer() -> None:
    """Shared footer (Muse #17): project + review links. URLs are the
    repo remote and the AI Lounge link already published in README.md --
    no invented links."""
    st.markdown(
        '<div class="na-footer">'
        '<span><a href="https://github.com/lucifer0096/NBA-Analytics" '
        'target="_blank" rel="noopener">GitHub — NBA-Analytics</a></span>'
        '<span><a href="https://ai.lounge.ai" target="_blank" rel="noopener">AI Lounge</a></span>'
        "<span>Data: ESPN via the project collector · committed offline fallbacks</span>"
        '</div>',
        unsafe_allow_html=True,
    )


def load_accuracy_ledger_rows() -> pd.DataFrame:
    """Per (game, player, horizon bucket) rows from the committed
    data/projection_accuracy/*.csv ledger: projected vs actual."""
    frames = []
    directory = DATA_DIR / "projection_accuracy"
    for path in sorted(directory.glob("*.csv")):
        try:
            df = pd.read_csv(path)
        except Exception:
            continue
        if not df.empty:
            frames.append(df)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
