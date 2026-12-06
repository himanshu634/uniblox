"""Money math. Pure functions on integer cents: no floats, no database, no rounding but one.

The one rounding rule: the discount is `subtotal * percent // 100`, rounded down to a whole
cent, once, on the whole order. Rounding down favours the customer by less than one cent,
keeps the discount at or below the subtotal, and so keeps the total at or above zero.
"""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Totals:
    subtotal_cents: int
    discount_percent: int | None
    discount_cents: int
    total_cents: int


def _require_int(**values: object) -> None:
    """Refuse floats (and bools) so a float can never slip into a money calculation."""
    for name, value in values.items():
        if type(value) is not int:
            raise TypeError(f"{name} must be an int, got {type(value).__name__}")


def line_total_cents(unit_price_cents: int, quantity: int) -> int:
    _require_int(unit_price_cents=unit_price_cents, quantity=quantity)
    if unit_price_cents <= 0:
        raise ValueError(f"unit price must be positive, got {unit_price_cents}")
    if quantity <= 0:
        raise ValueError(f"quantity must be positive, got {quantity}")
    return unit_price_cents * quantity


def discount_cents(subtotal_cents: int, percent: int) -> int:
    _require_int(subtotal_cents=subtotal_cents, percent=percent)
    if subtotal_cents < 0:
        raise ValueError(f"subtotal cannot be negative, got {subtotal_cents}")
    if not 1 <= percent <= 100:
        raise ValueError(f"percent must be 1 to 100, got {percent}")
    return subtotal_cents * percent // 100


def order_totals(line_totals_cents: Iterable[int], percent: int | None = None) -> Totals:
    """Totals for an order. `percent` is the coupon's percent off, or None for no coupon."""
    subtotal = sum(line_totals_cents)
    _require_int(subtotal_cents=subtotal)
    discount = 0 if percent is None else discount_cents(subtotal, percent)
    return Totals(
        subtotal_cents=subtotal,
        discount_percent=percent,
        discount_cents=discount,
        total_cents=subtotal - discount,
    )
