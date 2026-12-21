"""Deterministic risk gate.

Same inputs and same config version always give the same verdict.
The gate can block an entry (buying). It never blocks an exit and never
claims an exit happened: that is the execution layer's job.
No leverage, no shorting, no negative cash in this phase.
"""

import hashlib
import json
from dataclasses import dataclass, asdict
from decimal import Decimal

from .data import Bar
from .money import dec, q_price, to_text


@dataclass(frozen=True)
class Config:
    version: str = "1"
    starting_cash: Decimal = Decimal("1000")
    fee_per_trade: Decimal = Decimal("1.00")
    slippage_bps: Decimal = Decimal("10")          # 10 bps = 0.10% against us
    max_position_shares: int = 1
    max_exposure_fraction: Decimal = Decimal("0.50")  # position value / equity
    max_data_delay_seconds: int = 3600             # available_time - close_time

    @classmethod
    def from_dict(cls, d: dict) -> "Config":
        allowed = set(cls.__dataclass_fields__)
        unknown = set(d) - allowed
        if unknown:
            raise ValueError("unknown config key(s): %s" % ", ".join(sorted(unknown)))
        kw = {}
        for k, v in d.items():
            if k in ("max_position_shares", "max_data_delay_seconds"):
                kw[k] = int(v)
            elif k == "version":
                kw[k] = str(v)
            else:
                kw[k] = dec(v)
        cfg = cls(**kw)
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.starting_cash <= 0:
            raise ValueError("starting_cash must be positive")
        if self.fee_per_trade < 0 or self.slippage_bps < 0:
            raise ValueError("fee and slippage cannot be negative")
        if self.max_position_shares < 0:
            raise ValueError("max_position_shares cannot be negative")
        if not (0 < self.max_exposure_fraction <= 1):
            raise ValueError("max_exposure_fraction must be in (0, 1] (no leverage)")

    def to_dict(self) -> dict:
        return {k: (to_text(v) if isinstance(v, Decimal) else v)
                for k, v in asdict(self).items()}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    def digest(self) -> str:
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    def slip(self) -> Decimal:
        return self.slippage_bps / Decimal("10000")


@dataclass(frozen=True)
class State:
    cash: Decimal
    shares: int


@dataclass(frozen=True)
class Verdict:
    approved: bool
    order_qty: int   # +buy, -sell, 0 nothing to do
    reason: str


def check(target_shares: int, state: State, bar: Bar, cfg: Config) -> Verdict:
    delta = target_shares - state.shares

    if delta == 0:
        return Verdict(True, 0, "already at target")

    if delta < 0:
        # Exit or reduce. Always allowed; target is never below zero (no shorting).
        return Verdict(True, delta, "exit allowed")

    # Entry checks, in a fixed order so the first failing reason is stable.
    if state.cash < 0 or state.shares < 0:
        return Verdict(False, 0, "veto: unknown or invalid state")
    if target_shares > cfg.max_position_shares:
        return Verdict(False, 0, "veto: target %d exceeds max position %d"
                       % (target_shares, cfg.max_position_shares))
    delay = (bar.available_time - bar.close_time).total_seconds()
    if delay > cfg.max_data_delay_seconds:
        return Verdict(False, 0, "veto: stale data (%ds after close, limit %ds)"
                       % (delay, cfg.max_data_delay_seconds))
    est_price = q_price(bar.close * (1 + cfg.slip()))
    est_cost = est_price * delta + cfg.fee_per_trade
    if est_cost > state.cash:
        return Verdict(False, 0, "veto: insufficient cash (need %s, have %s)"
                       % (est_cost, state.cash))
    equity = state.cash + bar.close * state.shares
    exposure = (est_price * target_shares) / equity
    if exposure > cfg.max_exposure_fraction:
        return Verdict(False, 0, "veto: exposure %.4f over cap %s"
                       % (exposure, cfg.max_exposure_fraction))
    return Verdict(True, delta, "entry approved")
