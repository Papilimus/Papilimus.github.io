"""Decimal helpers so every run produces byte-identical numbers."""

from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

PRICE_Q = Decimal("0.0001")
CASH_Q = Decimal("0.0001")


def dec(value) -> Decimal:
    """Parse a value into a Decimal, refusing floats to avoid binary rounding."""
    if isinstance(value, float):
        raise TypeError("use str or int for money, not float")
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError("not a number: %r" % (value,))
    if not d.is_finite():
        raise ValueError("not a finite number: %r" % (value,))
    return d


def q_price(d: Decimal) -> Decimal:
    return d.quantize(PRICE_Q, rounding=ROUND_HALF_UP)


def q_cash(d: Decimal) -> Decimal:
    return d.quantize(CASH_Q, rounding=ROUND_HALF_UP)


def to_text(d: Decimal) -> str:
    """Canonical text form stored in SQLite."""
    return format(d, "f")
