"""Paper Lab: a local, deterministic paper-trading replay.

No broker, no network, no real money. Standard library only (Python 3.9+).

Layers, kept in separate modules on purpose:
    data       -> load and validate bars (input contract)
    signal     -> propose an action from information available at decision time
    risk       -> deterministic gate that can block entries (never exits)
    execution  -> simulated fill at the next bar's open, with fee and slippage
    journal    -> SQLite storage; one transaction per processed bar
    engine     -> wires the layers together and supports resume
"""

SCHEMA_VERSION = "1"
