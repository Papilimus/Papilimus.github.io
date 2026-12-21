"""Shared test helpers: build small CSV fixtures and compare journals."""

import csv
import os
import sqlite3
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURE = os.path.join(ROOT, "synthetic.csv")
COLUMNS = ["symbol", "open_time", "close_time", "available_time",
           "open", "high", "low", "close"]
DAY0 = datetime(2026, 2, 2, 14, 30, tzinfo=timezone.utc)


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_rows(closes, opens=None, symbol="TST", delay_minutes=5, delays=None):
    """One bar per day. open defaults to the previous close (or the close)."""
    rows = []
    for i, c in enumerate(closes):
        o = (opens[i] if opens else (closes[i - 1] if i else c))
        ot = DAY0 + timedelta(days=i)
        ct = ot + timedelta(hours=6, minutes=30)
        at = ct + timedelta(minutes=(delays[i] if delays else delay_minutes))
        hi = max(float(o), float(c)) + 1
        lo = min(float(o), float(c)) - 1
        rows.append({"symbol": symbol, "open_time": iso(ot), "close_time": iso(ct),
                     "available_time": iso(at), "open": str(o), "high": "%.2f" % hi,
                     "low": "%.2f" % lo, "close": str(c)})
    return rows


def write_csv(path, rows, columns=COLUMNS):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return path


def dump(db_path):
    """Every journal row, in a stable order, for exact comparison."""
    conn = sqlite3.connect(db_path)
    try:
        out = {}
        for table, order in (("meta", "key"), ("bars", "seq"), ("decisions", "seq"),
                             ("fills", "seq"), ("state", "id")):
            out[table] = conn.execute("SELECT * FROM %s ORDER BY %s" % (table, order)).fetchall()
        return out
    finally:
        conn.close()
