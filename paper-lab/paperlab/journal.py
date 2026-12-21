"""SQLite journal: evidence to outcome.

Every decision stores its inputs (bar digests), rule and config version,
the proposal, the risk verdict, and later the simulated fill, costs and
balances. A stable decision_id plus UNIQUE constraints make a double fill
impossible even if the engine is run twice.
"""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bars (
    seq            INTEGER PRIMARY KEY,
    open_time      TEXT NOT NULL UNIQUE,
    close_time     TEXT NOT NULL,
    available_time TEXT NOT NULL,
    open TEXT NOT NULL, high TEXT NOT NULL, low TEXT NOT NULL, close TEXT NOT NULL,
    digest         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_id     TEXT PRIMARY KEY,
    seq             INTEGER NOT NULL UNIQUE REFERENCES bars(seq),
    decision_time   TEXT NOT NULL,
    rule_id         TEXT NOT NULL,
    rule_version    TEXT NOT NULL,
    config_digest   TEXT NOT NULL,
    input_digest    TEXT NOT NULL,
    target_shares   INTEGER,
    proposal_reason TEXT NOT NULL,
    risk_approved   INTEGER NOT NULL,
    order_qty       INTEGER NOT NULL,
    risk_reason     TEXT NOT NULL,
    cash_before     TEXT NOT NULL,
    shares_before   INTEGER NOT NULL,
    status          TEXT NOT NULL,
    status_seq      INTEGER
);
CREATE TABLE IF NOT EXISTS fills (
    fill_id       TEXT PRIMARY KEY,
    decision_id   TEXT NOT NULL UNIQUE REFERENCES decisions(decision_id),
    seq           INTEGER NOT NULL REFERENCES bars(seq),
    fill_time     TEXT NOT NULL,
    qty           INTEGER NOT NULL,
    price         TEXT NOT NULL,
    fee           TEXT NOT NULL,
    cash_after    TEXT NOT NULL,
    shares_after  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
    id        INTEGER PRIMARY KEY CHECK (id = 1),
    cash      TEXT NOT NULL,
    shares    INTEGER NOT NULL CHECK (shares >= 0),
    last_seq  INTEGER NOT NULL
);
"""


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)  # we manage transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


class Tx:
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any exception."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


def get_meta(conn) -> dict:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
