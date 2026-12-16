"""Crossed-out price (old_price) vs. Ozon's minimum discount (2026-12-16: 148 price updates refused,
"скидка должна быть больше 5%" / "больше 4.90"). The job end to end: test_elastic_campaign.py."""
import sys
import types

import pytest

try:
    import set_margin_floor_prices  # noqa: F401  (untracked helper on the live PC)
except ImportError:
    stub = types.ModuleType("set_margin_floor_prices")
    stub.fetch_all_prices = lambda: []
    sys.modules["set_margin_floor_prices"] = stub

import daily_price_update as dpu  # noqa: E402


@pytest.mark.parametrize("first, price, expected", [
    (102.73, 99.00, 99.00),     # over 97: gap 3.73, needs more than 4.90 -> no crossed-out price
    (102.73, 97.50, 102.73),    # over 97: gap 5.23 -> kept
    (134.33, 130.00, 130.00),   # over 97: gap 4.33 -> left off
    (134.33, 129.00, 134.33),   # over 97: gap 5.33 -> kept
    (101.00, 96.50, 96.50),     # 3.90-97: gap 4.50 is under 5% of 101 -> left off
    (63.22, 61.00, 61.00),      # 3.90-97: gap 3.5% -> left off
    (63.22, 59.00, 63.22),      # 3.90-97: gap 6.7% -> kept
    (40.00, 30.00, 40.00),      # the ladder's 25% step: kept
    (40.00, 36.00, 40.00),      # the ladder's 10% steps: kept
    (40.00, 40.00, 40.00),      # no discount
    (40.00, 45.00, 45.00),      # price above the first price: old_price = price (Ozon rejects old < price)
    (3.50, 3.40, 3.40),         # up to 3.90: needs more than 0.20
    (3.80, 3.50, 3.80),
])
def test_crossed_out(first, price, expected):
    assert dpu.crossed_out(first, price) == expected


def test_crossed_out_never_too_small_a_discount():
    for first in (5.0, 20.0, 63.22, 96.0, 97.0, 98.0, 102.73, 134.33, 400.0):
        for i in range(0, 400):
            price = round(first * (1 - i / 1000), 2)
            old = dpu.crossed_out(first, price)
            assert old in (price, round(first, 2))
            if old > price:
                gap = old - price
                if price > 97:
                    assert gap > 4.90
                elif price > 3.90:
                    assert gap > 0.05 * old
                else:
                    assert gap > 0.20


def test_no_crossed_out_is_a_ladder_counter():
    assert "no_crossed_out" in dpu.LADDER_COUNTERS
