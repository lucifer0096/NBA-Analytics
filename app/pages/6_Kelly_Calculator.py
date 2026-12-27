"""Optional Kelly criterion calculator — sizing helper, not betting advice."""

import os
import sys

import streamlit as st

import shared

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src", "model"))
import kelly  # noqa: E402

st.set_page_config(page_title="Optional: Kelly Calculator — NBA/WNBA Analytics", page_icon="🧮", layout="wide")
shared.inject_css()
st.title("🧮 Optional: Kelly Criterion Calculator")
st.caption("Optional maths helper for stake sizing. Not a pick, not a tip, not financial advice. Not part of the core stats/projection dashboard.")

st.info("This is an optional tool. It is hidden by default and only runs the calculation if you opt in below.")
st.warning(kelly.RESPONSIBLE_USE_NOTE)

if not st.checkbox("Show Kelly calculator (optional)", value=False):
    st.stop()

with st.expander("Formula", expanded=False):
    st.code(kelly.FORMULA_TEXT)

col1, col2 = st.columns(2)
with col1:
    probability = st.number_input("Your estimated win probability (0 to 1)", min_value=0.0, max_value=1.0, value=0.55, step=0.01)
    decimal_odds = st.number_input("Decimal odds", min_value=1.01, value=2.00, step=0.01)
with col2:
    bankroll = st.number_input("Bankroll", min_value=0.0, value=100.0, step=10.0)
    fraction_label = st.selectbox("Kelly fraction", list(kelly.FRACTION_PRESETS.keys()), index=1)
    cap = st.number_input("Max stake cap (fraction of bankroll)", min_value=0.0, max_value=1.0, value=kelly.DEFAULT_CAP_FRACTION, step=0.01)

fraction = kelly.FRACTION_PRESETS[fraction_label]
result = kelly.kelly(probability=probability, decimal_odds=decimal_odds, bankroll=bankroll, fraction=fraction, cap_fraction=cap)

m1, m2, m3, m4 = st.columns(4)
m1.metric("Edge (p*odds - 1)", f"{result['edge']:+.4f}")
m2.metric("Full Kelly", f"{result['full_kelly']*100:.2f}%")
m3.metric("Fractional Kelly", f"{result['fractional_kelly']*100:.2f}%")
m4.metric("Suggested stake (capped)", f"{result['stake']:.2f}")

if result["no_bet"]:
    st.error(f"No bet. {result['reason']}")
else:
    st.success(result["reason"])

st.markdown("### Step-by-step")
st.code(kelly.steps_text(result))
st.caption("Defaults are conservative (half Kelly, 5% cap). Model edges are uncertain; use your own probability estimate.")
