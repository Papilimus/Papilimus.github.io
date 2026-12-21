#!/usr/bin/env python3
"""Independent audit of a Paper Lab journal.

It does NOT import the engine. It recounts cash and shares from the fills
alone, recomputes fill prices and bar digests from stored values, and checks
the timing and bookkeeping rules. Any mismatch is a FAIL.

    python audit.py demo.sqlite

Exit codes: 0 all checks pass, 1 at least one check failed, 2 cannot read.
"""

import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

Q = Decimal("0.0001")


def q(d):
    return d.quantize(Q, rounding=ROUND_HALF_UP)


def t(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


class Audit:
    def __init__(self):
        self.failures = []
        self.passed = 0

    def check(self, ok, label):
        if ok:
            self.passed += 1
        else:
            self.failures.append(label)
        return ok


def audit(path, out=print):
    if not os.path.exists(path):
        out("cannot read %s: no such file" % path)
        return 2
    conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
        cfg = json.loads(meta["config_json"])
        bars = conn.execute("SELECT * FROM bars ORDER BY seq").fetchall()
        decisions = conn.execute("SELECT * FROM decisions ORDER BY seq").fetchall()
        fills = conn.execute("SELECT * FROM fills ORDER BY seq").fetchall()
        state = conn.execute("SELECT * FROM state WHERE id = 1").fetchone()
    except (sqlite3.DatabaseError, KeyError, ValueError) as e:
        out("cannot read %s: %s" % (path, e))
        return 2
    finally:
        conn.close()
    if state is None:
        out("cannot read %s: no state row" % path)
        return 2

    a = Audit()
    symbol = meta["symbol"]
    fee_cfg = Decimal(cfg["fee_per_trade"])
    slip = Decimal(cfg["slippage_bps"]) / Decimal("10000")
    max_pos = int(cfg["max_position_shares"])
    a.check(hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()
            == meta["config_digest"], "config digest does not match stored config")

    # Bars: contiguous, untampered, available after close.
    bar_by_seq = {}
    for i, b in enumerate(bars, start=1):
        bar_by_seq[b["seq"]] = b
        a.check(b["seq"] == i, "bar sequence has a gap at %d" % i)
        canon = "|".join([symbol, b["open_time"], b["close_time"], b["available_time"],
                          b["open"], b["high"], b["low"], b["close"]])
        a.check(hashlib.sha256(canon.encode()).hexdigest() == b["digest"],
                "bar %d values do not match its digest (edited after the run?)" % b["seq"])
        a.check(t(b["available_time"]) >= t(b["close_time"]),
                "bar %d available before close" % b["seq"])
    a.check(int(state["last_seq"]) == len(bars), "state.last_seq does not match bar count")
    a.check(len(decisions) == len(bars), "expected exactly one decision per bar")

    # Decisions: made at the bar's availability time; one decision per bar.
    dec_by_id = {}
    for d in decisions:
        dec_by_id[d["decision_id"]] = d
        b = bar_by_seq.get(d["seq"])
        if not a.check(b is not None, "decision %s has no bar" % d["decision_id"]):
            continue
        a.check(d["decision_time"] == b["available_time"],
                "decision %s not made at its bar's availability time" % d["decision_id"])
        if d["status"] in ("vetoed", "no_signal", "no_order"):
            a.check(d["order_qty"] == 0,
                    "decision %s has an order but status %s" % (d["decision_id"], d["status"]))
        else:
            a.check(d["order_qty"] != 0 and d["risk_approved"] == 1,
                    "decision %s has status %s without an approved order"
                    % (d["decision_id"], d["status"]))
        if d["status"] == "vetoed":
            a.check(d["risk_approved"] == 0, "vetoed decision %s marked approved" % d["decision_id"])
    pending = [d for d in decisions if d["status"] == "pending"]
    a.check(len(pending) <= 1, "more than one pending order")
    if pending:
        a.check(pending[0]["seq"] == len(bars), "pending order is not on the last bar")

    # Replay fills from scratch. Do not trust stored balances.
    cash = Decimal(meta.get("starting_cash") or cfg["starting_cash"])
    shares = 0
    fill_by_decision = {}
    balances_at_seq = {}
    fi = 0
    for seq in range(1, len(bars) + 1):
        while fi < len(fills) and fills[fi]["seq"] == seq:
            f = fills[fi]
            fi += 1
            fill_by_decision[f["decision_id"]] = f
            d = dec_by_id.get(f["decision_id"])
            label = "fill %s" % f["fill_id"]
            if not a.check(d is not None, label + " has no decision"):
                continue
            a.check(d["status"] == "filled", label + ": decision status is not 'filled'")
            a.check(f["seq"] == d["seq"] + 1, label + ": not filled on the next bar")
            a.check(d["status_seq"] == f["seq"], label + ": status_seq mismatch")
            a.check(f["qty"] == d["order_qty"] and f["qty"] != 0, label + ": quantity mismatch")
            fb = bar_by_seq[f["seq"]]
            a.check(f["fill_time"] == fb["open_time"], label + ": not at the bar's open")
            a.check(t(fb["open_time"]) >= t(d["decision_time"]),
                    label + ": filled before the decision existed")
            side = 1 if f["qty"] > 0 else -1
            exp_price = q(Decimal(fb["open"]) * (1 + side * slip))
            a.check(Decimal(f["price"]) == exp_price,
                    label + ": price %s, expected %s" % (f["price"], exp_price))
            a.check(Decimal(f["fee"]) == fee_cfg, label + ": fee mismatch")
            cash = q(cash - exp_price * f["qty"] - fee_cfg)
            shares += f["qty"]
            a.check(Decimal(f["cash_after"]) == cash,
                    label + ": cash_after %s, recount %s" % (f["cash_after"], cash))
            a.check(f["shares_after"] == shares, label + ": shares_after mismatch")
            a.check(cash >= 0, label + ": cash went negative")
            a.check(shares >= 0, label + ": shares went negative (short)")
            a.check(shares <= max_pos, label + ": position above max_position_shares")
        balances_at_seq[seq] = (cash, shares)
    a.check(fi == len(fills), "fills exist beyond the processed bars")

    for d in decisions:
        c, s = balances_at_seq.get(d["seq"], (None, None))
        a.check(Decimal(d["cash_before"]) == c and d["shares_before"] == s,
                "decision %s: balances before decision do not match recount" % d["decision_id"])
        if d["status"] == "filled":
            a.check(d["decision_id"] in fill_by_decision,
                    "decision %s marked filled but has no fill" % d["decision_id"])

    a.check(Decimal(state["cash"]) == cash,
            "state cash %s, recount %s" % (state["cash"], cash))
    a.check(int(state["shares"]) == shares,
            "state shares %s, recount %s" % (state["shares"], shares))

    last_close = Decimal(bars[-1]["close"]) if bars else None
    out("Paper Lab audit: %s" % path)
    out("  symbol %s | data %s from %s | rule %s v%s"
        % (symbol, meta["data_kind"], meta["source"], meta["rule_id"], meta["rule_version"]))
    out("  bars %d | decisions %d | fills %d" % (len(bars), len(decisions), len(fills)))
    out("  recounted cash %s | shares %d%s" % (
        cash, shares, "" if last_close is None else
        " | equity at last close %s" % (cash + last_close * shares)))
    if a.failures:
        for f in a.failures:
            out("  FAIL " + f)
        out("RESULT: FAIL (%d failed, %d passed)" % (len(a.failures), a.passed))
        return 1
    out("RESULT: PASS (%d checks)" % a.passed)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python audit.py <journal.sqlite>", file=sys.stderr)
        sys.exit(2)
    sys.exit(audit(sys.argv[1]))
