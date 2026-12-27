"""Unit tests for the Kelly criterion maths, defaults, caps and edge cases."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import kelly  # noqa: E402


def test_full_half_quarter_kelly_formula():
    # p=0.6 at even money (2.00): b=1, f* = (1*0.6 - 0.4)/1 = 0.20.
    full = kelly.kelly(0.6, 2.0, bankroll=1000, fraction=1.0,
                       cap_fraction=1.0)
    assert full["edge"] == pytest.approx(0.2)
    assert full["full_kelly"] == pytest.approx(0.2)
    assert full["stake"] == pytest.approx(200.0)

    half = kelly.kelly(0.6, 2.0, bankroll=1000, fraction=0.5,
                       cap_fraction=1.0)
    assert half["stake"] == pytest.approx(100.0)

    quarter = kelly.kelly(0.6, 2.0, bankroll=1000, fraction=0.25,
                          cap_fraction=1.0)
    assert quarter["stake"] == pytest.approx(50.0)


def test_non_even_odds_maths():
    # p=0.4 at decimal odds 3.0: f* = (0.4*3 - 1)/(3 - 1) = 0.2/2 = 0.1.
    out = kelly.kelly(0.4, 3.0, bankroll=100, fraction=0.5,
                      cap_fraction=1.0)
    assert out["full_kelly"] == pytest.approx(0.1)
    assert out["fractional_kelly"] == pytest.approx(0.05)
    assert out["stake"] == pytest.approx(5.0)
    assert not out["no_bet"]


def test_default_is_fractional_with_cap():
    # Huge edge: p=0.9, odds=3 -> full = (2.7-1)/2 = 0.85; half = 0.425.
    # Default cap 5% of bankroll -> stake = 50 on 1000.
    out = kelly.kelly(0.9, 3.0, bankroll=1000)
    assert out["fraction"] == 0.5
    assert out["cap_fraction"] == 0.05
    assert out["fractional_kelly"] == pytest.approx(0.425)
    assert out["capped_fraction"] == pytest.approx(0.05)
    assert out["stake"] == pytest.approx(50.0)
    assert not out["no_bet"]


def test_edge_zero_or_negative_is_no_bet():
    # p=0.5 at 2.00 -> edge 0.
    even = kelly.kelly(0.5, 2.0)
    assert even["no_bet"]
    assert even["stake"] == 0.0
    assert even["full_kelly"] == 0.0
    assert "edge <= 0" in even["reason"]

    # p=0.4 at 2.00 -> negative edge; formula would be negative, clamped.
    neg = kelly.kelly(0.4, 2.0)
    assert neg["edge"] == pytest.approx(-0.2)
    assert neg["no_bet"] and neg["stake"] == 0.0
    assert neg["capped_fraction"] == 0.0


def test_zero_bankroll_is_no_bet():
    out = kelly.kelly(0.7, 2.0, bankroll=0)
    assert out["no_bet"] and out["stake"] == 0.0


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        kelly.kelly(1.2, 2.0)
    with pytest.raises(ValueError):
        kelly.kelly(-0.1, 2.0)
    with pytest.raises(ValueError):
        kelly.kelly(0.6, 1.0)
    with pytest.raises(ValueError):
        kelly.kelly(0.6, 0.5)


def test_fraction_and_cap_clamping_and_no_cap():
    out = kelly.kelly(0.8, 2.0, bankroll=100, fraction=5, cap_fraction=None)
    assert out["fraction"] == 1.0
    assert out["full_kelly"] == pytest.approx(0.6)
    assert out["stake"] == pytest.approx(60.0)

    capped = kelly.kelly(0.8, 2.0, bankroll=100, fraction=1.0,
                         cap_fraction=-1)
    assert capped["cap_fraction"] == 0.0
    assert capped["stake"] == 0.0 and capped["no_bet"]


def test_formula_and_responsible_note_are_plain_text():
    assert "full Kelly" in kelly.FORMULA_TEXT
    assert "decimal odds" in kelly.FORMULA_TEXT
    note = kelly.RESPONSIBLE_USE_NOTE.lower()
    assert "not a pick" in note
    assert "never bet more than you can afford to lose" in note
    shown = kelly.steps_text(kelly.kelly(0.6, 2.0))
    assert "full Kelly" in shown and "0.2000" in shown
