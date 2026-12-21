#!/usr/bin/env python3
"""Read a journal: one line per decision, or the full trail of one trade.

    python report.py demo.sqlite            # every decision
    python report.py demo.sqlite --trace 3  # bar 3: evidence -> verdict -> fill -> balances
"""

import argparse
import sqlite3
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Show a Paper Lab journal.")
    ap.add_argument("db")
    ap.add_argument("--trace", type=int, metavar="BAR", help="show the full trail for one bar")
    a = ap.parse_args(argv)
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % a.db, uri=True)
        conn.row_factory = sqlite3.Row
        if a.trace is not None:
            return trace(conn, a.trace)
        rows = conn.execute(
            "SELECT d.seq, b.close_time, b.close, d.target_shares, d.status, d.risk_reason, "
            "f.price, f.cash_after, f.shares_after FROM decisions d JOIN bars b USING (seq) "
            "LEFT JOIN fills f ON f.decision_id = d.decision_id ORDER BY d.seq").fetchall()
    except sqlite3.DatabaseError as e:
        print("cannot read %s: %s" % (a.db, e), file=sys.stderr)
        return 2
    print("%-4s %-20s %-10s %-6s %-28s %s" % ("bar", "close_time", "close", "target",
                                             "status", "fill (next open)"))
    for r in rows:
        target = "-" if r["target_shares"] is None else str(r["target_shares"])
        fill = ""
        if r["price"] is not None:
            fill = "@ %s -> cash %s, shares %d" % (r["price"], r["cash_after"], r["shares_after"])
        elif r["status"] == "vetoed":
            fill = r["risk_reason"]
        print("%-4d %-20s %-10s %-6s %-28s %s" % (r["seq"], r["close_time"], r["close"],
                                                 target, r["status"], fill))
    return 0


def trace(conn, seq: int) -> int:
    d = conn.execute("SELECT * FROM decisions WHERE seq = ?", (seq,)).fetchone()
    if d is None:
        print("no decision for bar %d" % seq, file=sys.stderr)
        return 1
    b = conn.execute("SELECT * FROM bars WHERE seq = ?", (seq,)).fetchone()
    f = conn.execute("SELECT * FROM fills WHERE decision_id = ?", (d["decision_id"],)).fetchone()
    print("decision   %s" % d["decision_id"])
    print("evidence   bar %d  O %s H %s L %s C %s" % (seq, b["open"], b["high"], b["low"], b["close"]))
    print("           closed %s, available %s" % (b["close_time"], b["available_time"]))
    print("           input digest %s" % d["input_digest"])
    print("rule       %s v%s | config %s" % (d["rule_id"], d["rule_version"], d["config_digest"][:12]))
    print("proposal   target %s shares: %s" % (d["target_shares"], d["proposal_reason"]))
    print("before     cash %s, shares %d" % (d["cash_before"], d["shares_before"]))
    print("risk gate  %s (order %+d)" % (d["risk_reason"], d["order_qty"]))
    print("status     %s" % d["status"])
    if f is not None:
        notional = "%s x %s" % (f["qty"], f["price"])
        print("fill       bar %d open at %s: %s, fee %s" % (f["seq"], f["fill_time"], notional, f["fee"]))
        print("after      cash %s, shares %d" % (f["cash_after"], f["shares_after"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
