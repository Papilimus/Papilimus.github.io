"""Replay engine: data -> signal -> risk gate -> simulated fill -> journal.

Processing one bar is a single SQLite transaction:
    1. resolve the previous bar's pending order at this bar's open
    2. make this bar's decision from its close
    3. advance state.last_seq
Either all of it is stored or none of it is. A rerun resumes after the last
committed bar, so a crash or a stop never duplicates or loses a fill.

Bars already processed are compared with the input by digest. If a past
bar changed, the run is refused: past decisions are never rewritten.
"""

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from . import SCHEMA_VERSION
from .data import Bar, InputError, fmt_utc, parse_utc
from .execution import FILLED, try_fill
from .journal import Tx, get_meta
from .money import dec, q_cash, to_text
from .risk import Config, State, check
from .signal import RULE_ID, RULE_VERSION, propose, visible_bars

DATA_KINDS = ("synthetic", "historical")

# Decision statuses
NO_SIGNAL = "no_signal"
NO_ORDER = "no_order"
VETOED = "vetoed"
PENDING = "pending"


class RunError(Exception):
    """The database and the requested run do not belong together."""


@dataclass
class Summary:
    bars_in_input: int
    bars_processed_now: int
    last_seq: int
    cash: Decimal
    shares: int
    last_close: Optional[Decimal]
    statuses: Dict[str, int] = field(default_factory=dict)

    @property
    def equity(self) -> Optional[Decimal]:
        if self.last_close is None:
            return None
        return self.cash + self.last_close * self.shares


def decision_id(symbol: str, bar: Bar, cfg: Config) -> str:
    return "%s:%s:%s:v%s:%s" % (symbol, fmt_utc(bar.close_time), RULE_ID,
                                RULE_VERSION, cfg.digest()[:12])


def _expected_meta(symbol, cfg, data_kind, source) -> Dict[str, str]:
    return {
        "schema_version": SCHEMA_VERSION,
        "symbol": symbol,
        "rule_id": RULE_ID,
        "rule_version": RULE_VERSION,
        "config_json": cfg.to_json(),
        "config_digest": cfg.digest(),
        "data_kind": data_kind,
        "source": source,
    }


def _init_or_verify(conn, expected: Dict[str, str], cfg: Config) -> None:
    with Tx(conn):
        meta = get_meta(conn)
        if not meta:
            for k, v in expected.items():
                conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (k, v))
            conn.execute("INSERT INTO state(id, cash, shares, last_seq) VALUES (1, ?, 0, 0)",
                         (to_text(q_cash(cfg.starting_cash)),))
            return
    diffs = [k for k, v in expected.items() if meta.get(k) != v]
    if diffs:
        raise RunError(
            "this database was created with a different %s. Use a new --db for a "
            "different symbol, rule, config, data kind or source." % ", ".join(diffs))
    if conn.execute("SELECT COUNT(*) FROM state").fetchone()[0] != 1:
        raise RunError("database has no state row: it is damaged")


def _verify_processed(conn, bars: List[Bar], last_seq: int) -> None:
    if last_seq > len(bars):
        raise InputError("input has %d bars but %d were already processed: "
                         "bars cannot be removed after use" % (len(bars), last_seq))
    rows = conn.execute("SELECT seq, digest FROM bars ORDER BY seq").fetchall()
    if len(rows) != last_seq:
        raise RunError("journal has %d bars but state says %d: database is inconsistent"
                       % (len(rows), last_seq))
    for r in rows:
        bar = bars[r["seq"] - 1]
        if bar.digest() != r["digest"]:
            raise InputError(
                "bar %d (%s) changed after it was processed; past decisions are "
                "final. Use a new --db to replay different data."
                % (r["seq"], fmt_utc(bar.open_time)))


def _read_state(conn) -> (State, int):
    r = conn.execute("SELECT cash, shares, last_seq FROM state WHERE id = 1").fetchone()
    return State(dec(r["cash"]), int(r["shares"])), int(r["last_seq"])


def _process_bar(conn, bars: List[Bar], k: int, symbol: str, cfg: Config) -> None:
    seq = k + 1
    bar = bars[k]
    state, last_seq = _read_state(conn)
    if last_seq != k:
        raise RunError("another run advanced this database (expected bar %d, state at %d)"
                       % (k, last_seq))

    conn.execute(
        "INSERT INTO bars(seq, open_time, close_time, available_time, open, high, low, "
        "close, digest) VALUES (?,?,?,?,?,?,?,?,?)",
        (seq, fmt_utc(bar.open_time), fmt_utc(bar.close_time), fmt_utc(bar.available_time),
         to_text(bar.open), to_text(bar.high), to_text(bar.low), to_text(bar.close),
         bar.digest()))

    # 1. Resolve the previous bar's order at this bar's open.
    pending = conn.execute(
        "SELECT decision_id, decision_time, order_qty FROM decisions "
        "WHERE status = ? ORDER BY seq", (PENDING,)).fetchall()
    if len(pending) > 1:
        raise RunError("more than one pending order: database is inconsistent")
    if pending:
        p = pending[0]
        res = try_fill(int(p["order_qty"]), parse_utc(p["decision_time"]), bar, state, cfg)
        conn.execute("UPDATE decisions SET status = ?, status_seq = ? WHERE decision_id = ?",
                     (res.status, seq, p["decision_id"]))
        if res.status == FILLED:
            conn.execute(
                "INSERT INTO fills(fill_id, decision_id, seq, fill_time, qty, price, fee, "
                "cash_after, shares_after) VALUES (?,?,?,?,?,?,?,?,?)",
                ("fill:" + p["decision_id"], p["decision_id"], seq, fmt_utc(bar.open_time),
                 res.qty, to_text(res.price), to_text(res.fee), to_text(res.cash_after),
                 res.shares_after))
            state = State(res.cash_after, res.shares_after)

    # 2. Decide at this bar's close, using only bars available by then.
    decision_time = bar.available_time
    visible = visible_bars(bars[:k + 1], decision_time)
    proposal = None
    if k >= 1 and bars[k - 1] in visible:
        proposal = propose([bars[k - 1], bar])
    input_digest = hashlib.sha256(
        "|".join(b.digest() for b in bars[max(0, k - 1):k + 1]).encode()).hexdigest()

    if proposal is None:
        target, p_reason = None, ("first bar: no signal" if k == 0
                                  else "previous bar not available at decision time")
        approved, qty, r_reason, status = False, 0, "no signal", NO_SIGNAL
    else:
        target, p_reason = proposal.target_shares, proposal.reason
        v = check(proposal.target_shares, state, bar, cfg)
        approved, qty, r_reason = v.approved, v.order_qty, v.reason
        status = VETOED if not v.approved else (NO_ORDER if v.order_qty == 0 else PENDING)

    conn.execute(
        "INSERT INTO decisions(decision_id, seq, decision_time, rule_id, rule_version, "
        "config_digest, input_digest, target_shares, proposal_reason, risk_approved, "
        "order_qty, risk_reason, cash_before, shares_before, status) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (decision_id(symbol, bar, cfg), seq, fmt_utc(decision_time), RULE_ID, RULE_VERSION,
         cfg.digest(), input_digest, target, p_reason, int(approved), qty, r_reason,
         to_text(state.cash), state.shares, status))

    # 3. Advance state.
    conn.execute("UPDATE state SET cash = ?, shares = ?, last_seq = ? WHERE id = 1",
                 (to_text(state.cash), state.shares, seq))


def run(conn, bars: List[Bar], symbol: str, cfg: Config, data_kind: str, source: str,
        stop_after: Optional[int] = None,
        _after_bar_hook: Optional[Callable[[int], None]] = None) -> Summary:
    """Process every bar not yet in the journal. Safe to call again at any time.

    stop_after: process at most this many new bars, then stop (resume later).
    _after_bar_hook: test hook, called inside each bar's transaction.
    """
    if data_kind not in DATA_KINDS:
        raise RunError("data kind must be one of %s" % ", ".join(DATA_KINDS))
    if not source.strip():
        raise RunError("source must not be empty")
    if stop_after is not None and stop_after < 0:
        raise RunError("stop_after cannot be negative")
    if any(b.symbol != symbol for b in bars):
        raise InputError("input contains a symbol other than %s" % symbol)
    cfg.validate()

    _init_or_verify(conn, _expected_meta(symbol, cfg, data_kind, source), cfg)
    _, last_seq = _read_state(conn)
    _verify_processed(conn, bars, last_seq)

    done = 0
    for k in range(last_seq, len(bars)):
        if stop_after is not None and done >= stop_after:
            break
        with Tx(conn):
            _process_bar(conn, bars, k, symbol, cfg)
            if _after_bar_hook:
                _after_bar_hook(k + 1)
        done += 1

    state, last_seq = _read_state(conn)
    statuses = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM decisions GROUP BY status ORDER BY status")}
    last_close = bars[last_seq - 1].close if last_seq else None
    return Summary(len(bars), done, last_seq, state.cash, state.shares, last_close, statuses)
