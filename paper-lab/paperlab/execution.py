"""Simulated execution, separate from the decision.

A decision made after a bar closes can never fill at that bar's price.
It may only fill at the open of the very next bar, and only if that bar
opened at or after the decision time. If the data arrived too late for
that, the order is recorded as missed; there is no back-dated fill.
A bar price is not proof of liquidity: this is a model, not a fill report.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from .data import Bar
from .money import q_cash, q_price
from .risk import Config, State

FILLED = "filled"
MISSED_LATE = "missed_late_data"
REJECTED_CASH = "rejected_insufficient_cash"
REJECTED_SHARES = "rejected_insufficient_shares"


@dataclass(frozen=True)
class FillResult:
    status: str
    price: Optional[Decimal] = None
    fee: Optional[Decimal] = None
    qty: int = 0
    cash_after: Optional[Decimal] = None
    shares_after: Optional[int] = None


def fill_price(open_price: Decimal, qty: int, cfg: Config) -> Decimal:
    side = 1 if qty > 0 else -1
    return q_price(open_price * (1 + side * cfg.slip()))


def try_fill(qty: int, decision_time: datetime, next_bar: Bar,
             state: State, cfg: Config) -> FillResult:
    if next_bar.open_time < decision_time:
        return FillResult(MISSED_LATE)
    price = fill_price(next_bar.open, qty, cfg)
    fee = cfg.fee_per_trade
    if qty > 0:
        cash_after = q_cash(state.cash - price * qty - fee)
        if cash_after < 0:
            return FillResult(REJECTED_CASH)
    else:
        if -qty > state.shares:
            return FillResult(REJECTED_SHARES)
        cash_after = q_cash(state.cash + price * (-qty) - fee)
    return FillResult(FILLED, price, fee, qty, cash_after, state.shares + qty)
