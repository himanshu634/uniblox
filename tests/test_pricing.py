from fractions import Fraction
from math import floor

import pytest

from app.domain.pricing import Totals, discount_cents, line_total_cents, order_totals


def test_line_total_is_exact():
    # 19.99 * 3 in floats is 59.97000000000001; in cents it is exact.
    assert line_total_cents(1999, 3) == 5997


def test_discount_rounds_down_to_whole_cent():
    # 10% of 19.99 is 1.999; the customer gets 1.99 off and pays 18.00.
    assert order_totals([1999], percent=10) == Totals(
        subtotal_cents=1999, discount_percent=10, discount_cents=199, total_cents=1800
    )


def test_no_coupon_means_no_discount():
    assert order_totals([5997, 4999]) == Totals(
        subtotal_cents=10996, discount_percent=None, discount_cents=0, total_cents=10996
    )


def test_full_discount_makes_total_zero_never_negative():
    assert order_totals([1999], percent=100).total_cents == 0
    assert order_totals([], percent=50).total_cents == 0


def test_discount_matches_exact_math_and_never_exceeds_subtotal():
    """Compare against exact rational math for every percent and a spread of subtotals."""
    subtotals = [*range(1001), 999_999, 123_456_789, 10**15 + 7]
    for subtotal in subtotals:
        for percent in range(1, 101):
            totals = order_totals([subtotal], percent=percent)
            assert totals.discount_cents == floor(Fraction(subtotal * percent, 100))
            assert 0 <= totals.discount_cents <= subtotal
            assert totals.total_cents == subtotal - totals.discount_cents >= 0


def test_same_input_gives_same_totals():
    assert order_totals([1999, 4999], percent=15) == order_totals([4999, 1999], percent=15)


@pytest.mark.parametrize(
    ("call", "error"),
    [
        (lambda: line_total_cents(0, 1), ValueError),
        (lambda: line_total_cents(1999, 0), ValueError),
        (lambda: line_total_cents(19.99, 1), TypeError),
        (lambda: discount_cents(1999, 0), ValueError),
        (lambda: discount_cents(1999, 101), ValueError),
        (lambda: discount_cents(-1, 10), ValueError),
        (lambda: discount_cents(1999, 10.0), TypeError),
        (lambda: order_totals([19.99]), TypeError),
    ],
    ids=[
        "zero_price",
        "zero_quantity",
        "float_price",
        "zero_percent",
        "percent_over_100",
        "negative_subtotal",
        "float_percent",
        "float_line_total",
    ],
)
def test_bad_input_is_refused(call, error):
    with pytest.raises(error):
        call()
