"""Kelly criterion sizing: plain maths, no odds feeds, no picks.

Decimal odds only (e.g. 2.00 = even money, 3.50 = +250). The full Kelly
fraction for an estimated win probability p at decimal odds d is

    b = d - 1
    f* = (b*p - q) / b = (p*d - 1) / (d - 1)

where q = 1 - p. Positive edge means p*d > 1; when p*d <= 1 the honest
answer is no bet (f* <= 0). Fractional Kelly multiplies f* by the chosen
fraction (default HALF Kelly) and a bankroll cap bounds the suggested
stake; the defaults are deliberately conservative because a model edge is
uncertain.
"""

FRACTION_PRESETS = {
    "Full Kelly (1.0)": 1.0,
    "Half Kelly (0.5, default)": 0.5,
    "Quarter Kelly (0.25)": 0.25,
}

DEFAULT_FRACTION = 0.5
DEFAULT_CAP_FRACTION = 0.05

RESPONSIBLE_USE_NOTE = (
    "Responsible use: this is a maths calculator, not a pick or advice. "
    "The estimated probability is only an input, and any model edge is "
    "uncertain - estimate it yourself and sanity-check it. Fractional Kelly "
    "with a cap is the default because full Kelly is volatile and assumes "
    "your probability is exactly right. Never bet more than you can afford "
    "to lose."
)

FORMULA_TEXT = (
    "b = decimal odds - 1;  full Kelly f* = (b*p - (1-p)) / b "
    "= (p * decimal odds - 1) / (decimal odds - 1);  "
    "stake = bankroll * min(fraction * max(f*, 0), cap)"
)


def kelly(probability: float, decimal_odds: float,
          bankroll: float = 100.0,
          fraction: float = DEFAULT_FRACTION,
          cap_fraction: float = DEFAULT_CAP_FRACTION) -> dict:
    """Return full / fractional / capped Kelly sizing plus the shown maths.

    Probabilities outside [0, 1] or decimal odds <= 1 raise ValueError
    (a malformed input must never silently become a suggestion). Edge <= 0
    returns an explicit no-bet result with zero stakes. `fraction` and
    `cap_fraction` are clamped to [0, 1]; cap_fraction=None removes the cap.
    """
    p = float(probability)
    odds = float(decimal_odds)
    if not (0.0 <= p <= 1.0):
        raise ValueError("probability must be between 0 and 1")
    if not odds > 1.0:
        raise ValueError("decimal odds must be greater than 1")
    bankroll = max(0.0, float(bankroll))
    fraction = min(1.0, max(0.0, float(fraction)))
    cap = None if cap_fraction is None else min(
        1.0, max(0.0, float(cap_fraction)))
    b = odds - 1.0
    edge = p * odds - 1.0
    full = (b * p - (1.0 - p)) / b
    full = max(0.0, full)
    fractional = full * fraction
    capped = fractional if cap is None else min(fractional, cap)
    no_bet = edge <= 0 or full <= 0 or capped <= 0 or bankroll <= 0
    return {
        "probability": p,
        "decimal_odds": odds,
        "bankroll": bankroll,
        "edge": edge,
        "full_kelly": full,
        "fraction": fraction,
        "fractional_kelly": fractional,
        "cap_fraction": cap,
        "capped_fraction": 0.0 if no_bet else capped,
        "stake": 0.0 if no_bet else bankroll * capped,
        "no_bet": no_bet,
        "reason": (
            "No bet: edge <= 0 (estimated probability times decimal odds "
            "is not above 1)." if edge <= 0
            else ("No bet: bankroll is zero." if bankroll <= 0
                  else "Positive edge.")
        ),
    }


def steps_text(result: dict) -> str:
    """The arithmetic behind one result, formatted for display."""
    p = result["probability"]
    d = result["decimal_odds"]
    b = d - 1.0
    return (
        f"b = {d:.2f} - 1 = {b:.2f}; edge = p*odds - 1 = "
        f"{p:.4f}*{d:.2f} - 1 = {result['edge']:+.4f}; "
        f"full Kelly = (b*p - (1-p)) / b = {result['full_kelly']:.4f}; "
        f"fractional ({result['fraction']:g}) = "
        f"{result['fractional_kelly']:.4f}; capped = "
        f"{result['capped_fraction']:.4f}; stake = {result['stake']:.2f} "
        f"on a {result['bankroll']:.2f} bankroll."
    )
