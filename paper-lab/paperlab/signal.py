"""Toy signal rule.

If the latest available close is higher than the previous one, propose
holding one share; otherwise propose staying in cash. The first bar never
produces a signal. The rule only sees bars available at decision time.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from .data import Bar

RULE_ID = "close-up-hold-1"
RULE_VERSION = "1"


@dataclass(frozen=True)
class Proposal:
    target_shares: int
    reason: str


def visible_bars(bars: List[Bar], decision_time: datetime) -> List[Bar]:
    """Only the bars whose data existed at decision_time."""
    return [b for b in bars if b.available_time <= decision_time]


def propose(visible: List[Bar]) -> Optional[Proposal]:
    if len(visible) < 2:
        return None
    prev, last = visible[-2].close, visible[-1].close
    if last > prev:
        return Proposal(1, "close %s > previous %s: hold 1 share" % (last, prev))
    return Proposal(0, "close %s <= previous %s: stay in cash" % (last, prev))
