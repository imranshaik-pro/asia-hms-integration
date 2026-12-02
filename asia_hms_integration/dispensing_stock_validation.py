"""Validate point-in-time dispensing stock observations in stock UOM."""

from decimal import Decimal, InvalidOperation
from fractions import Fraction


def has_sufficient_observed_stock(requested, actual, reserved=0):
    """Return whether observed stock covers a positive reviewed demand."""
    try:
        demand, on_hand, held = (Decimal(str(value)) for value in (requested, actual, reserved))
        return (
            demand.is_finite() and on_hand.is_finite() and held.is_finite()
            and demand > 0 and held >= 0
            and Fraction(demand) + Fraction(held) <= Fraction(on_hand)
        )
    except (InvalidOperation, ValueError):
        return False
