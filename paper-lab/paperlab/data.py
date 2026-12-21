"""Input contract: one symbol's bars from a CSV file.

Required columns (all times UTC, ISO 8601, ending in Z or +00:00):
    symbol, open_time, close_time, available_time, open, high, low, close

`available_time` is when the bar's data could first have been seen by the
system. A bar can never be available before it closes.

Invalid input is rejected with InputError. Nothing is filled in silently:
a missing value, a duplicate bar, a bar out of order or a bar that breaks
OHLC rules stops the run.
"""

import csv
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import List

from .money import dec, to_text

REQUIRED_COLUMNS = (
    "symbol", "open_time", "close_time", "available_time",
    "open", "high", "low", "close",
)


class InputError(Exception):
    """The input does not meet the contract. The run must not continue."""


def parse_utc(text: str) -> datetime:
    t = text.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        raise InputError("bad timestamp: %r" % text)
    if d.tzinfo is None or d.utcoffset().total_seconds() != 0:
        raise InputError("timestamp must be UTC (end with Z or +00:00): %r" % text)
    return d.astimezone(timezone.utc)


def fmt_utc(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Bar:
    symbol: str
    open_time: datetime
    close_time: datetime
    available_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal

    def canonical(self) -> str:
        return "|".join([
            self.symbol, fmt_utc(self.open_time), fmt_utc(self.close_time),
            fmt_utc(self.available_time), to_text(self.open), to_text(self.high),
            to_text(self.low), to_text(self.close),
        ])

    def digest(self) -> str:
        return hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()


def load_bars(path: str, symbol: str) -> List[Bar]:
    try:
        f = open(path, newline="", encoding="utf-8")
    except OSError as e:
        raise InputError("cannot open %s: %s" % (path, e))
    with f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            raise InputError("missing column(s): %s" % ", ".join(missing))
        bars = []
        for line_no, row in enumerate(reader, start=2):
            bars.append(_parse_row(row, line_no, symbol))
    if not bars:
        raise InputError("no bars in %s" % path)
    _check_sequence(bars)
    return bars


def _parse_row(row, line_no: int, symbol: str) -> Bar:
    where = "line %d" % line_no
    for c in REQUIRED_COLUMNS:
        if row.get(c) is None or row[c].strip() == "":
            raise InputError("%s: missing value for %s" % (where, c))
    if row["symbol"].strip() != symbol:
        raise InputError("%s: symbol %r does not match --symbol %r"
                         % (where, row["symbol"].strip(), symbol))
    try:
        o, h, l, c = (dec(row[k]) for k in ("open", "high", "low", "close"))
    except ValueError as e:
        raise InputError("%s: %s" % (where, e))
    if min(o, h, l, c) <= 0:
        raise InputError("%s: prices must be positive" % where)
    if not (l <= o <= h and l <= c <= h):
        raise InputError("%s: OHLC out of range (need low <= open, close <= high)" % where)
    ot, ct, at = (parse_utc(row[k]) for k in ("open_time", "close_time", "available_time"))
    if not ot < ct:
        raise InputError("%s: open_time must be before close_time" % where)
    if at < ct:
        raise InputError("%s: available_time is before close_time (future leak)" % where)
    return Bar(symbol, ot, ct, at, o, h, l, c)


def _check_sequence(bars: List[Bar]) -> None:
    seen = set()
    for i, b in enumerate(bars):
        if b.open_time in seen:
            raise InputError("duplicate bar at %s" % fmt_utc(b.open_time))
        seen.add(b.open_time)
        if i and b.open_time < bars[i - 1].close_time:
            raise InputError("bar at %s is out of order or overlaps the previous bar"
                             % fmt_utc(b.open_time))
