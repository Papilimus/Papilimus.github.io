#!/usr/bin/env python3
"""Run (or resume) a local paper-trading replay.

Example:
    python paper.py --csv synthetic.csv --db demo.sqlite --symbol DEMO \
        --data-kind synthetic --source bundled-fixture

Exit codes: 0 ok, 2 bad input, 3 database/run mismatch, 4 bad config.
Nothing here talks to a broker or the network.
"""

import argparse
import json
import sqlite3
import sys

from paperlab.data import InputError, load_bars
from paperlab.engine import DATA_KINDS, RunError, run
from paperlab.journal import connect
from paperlab.risk import Config


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Local deterministic paper-trading replay.")
    ap.add_argument("--csv", required=True, help="input bars (see README for the format)")
    ap.add_argument("--db", required=True, help="SQLite journal; created if missing")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--data-kind", required=True, choices=DATA_KINDS)
    ap.add_argument("--source", required=True, help="where the input came from")
    ap.add_argument("--config", help="JSON file overriding default risk/cost settings")
    ap.add_argument("--stop-after", type=int, metavar="N",
                    help="process at most N new bars, then stop (rerun to resume)")
    a = ap.parse_args(argv)

    try:
        cfg = Config()
        if a.config:
            with open(a.config, encoding="utf-8") as f:
                cfg = Config.from_dict(json.load(f))
        cfg.validate()
    except (OSError, ValueError, TypeError) as e:
        print("CONFIG ERROR: %s" % e, file=sys.stderr)
        return 4

    if a.data_kind == "synthetic":
        print("NOTE: synthetic input. These are not market prices and say nothing about returns.")
    else:
        print("NOTE: historical input. Use it only after checking source, terms of use "
              "and real availability times.")

    conn = None
    try:
        bars = load_bars(a.csv, a.symbol)
        conn = connect(a.db)
        s = run(conn, bars, a.symbol, cfg, a.data_kind, a.source, stop_after=a.stop_after)
    except InputError as e:
        print("INPUT ERROR: %s" % e, file=sys.stderr)
        return 2
    except (RunError, sqlite3.DatabaseError) as e:
        print("RUN ERROR: %s" % e, file=sys.stderr)
        return 3
    finally:
        if conn is not None:
            conn.close()

    print("bars in input:        %d" % s.bars_in_input)
    print("processed this run:   %d" % s.bars_processed_now)
    print("processed in total:   %d" % s.last_seq)
    for k, v in s.statuses.items():
        print("decisions %-22s %d" % (k + ":", v))
    print("cash:                 %s" % s.cash)
    print("shares:               %d" % s.shares)
    if s.equity is not None:
        print("equity at last close: %s" % s.equity)
    if s.statuses.get("pending"):
        print("one order is pending: it fills at the next bar's open when more data arrives.")
    if s.last_seq < s.bars_in_input:
        print("stopped early; run the same command again to resume.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
