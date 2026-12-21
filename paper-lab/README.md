# Paper Lab: local paper-trading replay

A deterministic replay that runs entirely on your computer. It reads bars for one
symbol from a CSV file, decides with a toy rule, passes each decision through a
risk gate, simulates a fill at the next bar's open, and records everything in a
SQLite journal. Run it again on the same input and you get exactly the same
decisions, fills and balances.

**No broker connection, no network, no real money.** Python 3.9+ standard library
only: nothing to install. Tested on Python 3.9, 3.11, 3.12 and 3.13.

## Quick start

```bash
cd paper-lab
python -m unittest -v
python paper.py --csv synthetic.csv --db demo.sqlite --symbol DEMO --data-kind synthetic --source bundled-fixture
python audit.py demo.sqlite
python report.py demo.sqlite
python report.py demo.sqlite --trace 2
```

`report.py --trace N` shows the full trail for the decision made at bar N: the
evidence, the rule, the proposal, the risk verdict, the fill, the fee and the
balances. Use it to check one trade by hand.

### Expected result on the bundled data

`synthetic.csv` holds 10 made-up bars. They are **not market data** and say
nothing about returns.

| | |
|---|---|
| decisions | 10 (1 no signal, 5 filled, 4 no order needed) |
| final cash | 888.9889 |
| shares | 1 |
| equity at last close | 993.9889 |
| audit | PASS |

## How it is built

```
data -> signal -> risk gate -> simulated fill -> journal -> independent audit
```

| Module | Job |
|---|---|
| `paperlab/data.py` | Input contract and validation |
| `paperlab/signal.py` | Toy rule; sees only data available at decision time |
| `paperlab/risk.py` | Deterministic gate and config |
| `paperlab/execution.py` | Simulated fill model |
| `paperlab/journal.py` | SQLite schema and transactions |
| `paperlab/engine.py` | Wires the layers; resume and integrity checks |
| `paper.py` | Command line: run or resume |
| `audit.py` | Independent recount; does **not** import the engine |
| `report.py` | Read-only view of a journal |

## Input contract

The CSV file needs these columns. All times are UTC in ISO 8601 and must end with
`Z` or `+00:00`.

```
symbol,open_time,close_time,available_time,open,high,low,close
```

- `available_time` is when the bar's data could first have been seen. It can
  never be before `close_time`.
- Every row must be complete. Nothing is filled in silently.
- Bars must be in time order with no duplicates and no overlaps.
- Prices must be positive, with `low <= open, close <= high`.
- Every row must have the symbol given with `--symbol`.

Any violation stops the run with exit code 2, before a journal is created.
`--data-kind` (`synthetic` or `historical`) and `--source` are required and are
stored in the journal. Use historical data only after checking its source, its
terms of use and its real availability times.

## Rules of the replay

**Signal (`close-up-hold-1` v1).** If this bar's close is higher than the
previous bar's close, target 1 share; otherwise target 0 (cash). The first bar
gives no signal. If the previous bar was not yet available at decision time, the
bar gives no signal either.

**Decision time** is the bar's `available_time`.

**Risk gate.** The checks below are deterministic and run in a fixed order. They
apply only to entries (buying).

1. Invalid state (negative cash or shares): veto.
2. Target above `max_position_shares`: veto.
3. Data is stale: `available_time - close_time` is more than `max_data_delay_seconds`. Veto.
4. Estimated cost is more than cash: cost = close plus slippage, times quantity, plus fee. Veto.
5. Position value divided by equity is above `max_exposure_fraction`: veto.

Exits are always allowed: the gate never blocks a sell. It also never records an
exit as done. Only a fill does that. There is no shorting, no leverage and no
negative cash.

**Execution.** An approved order may only fill at the **open of the next bar**,
and only if that bar opened at or after the decision time. The fill price is the
open plus slippage when buying, or minus slippage when selling. It is rounded to
4 decimal places, half up, and the fee is then charged.

- If the next bar opened before the decision time, the data was late. The order
  becomes `missed_late_data`: there is no back-dated fill.
- If the open gapped so that the buy now costs more than the cash, the order
  becomes `rejected_insufficient_cash`.
- An order made on the last bar stays `pending`. It is resolved when the next bar
  is added to the input.
- A bar's price is not proof of liquidity: this is a fill model, not a fill report.

**Default settings.** Override them with `--config file.json`; see
`config.example.json`.

| Key | Default |
|---|---|
| `starting_cash` | 1000 |
| `fee_per_trade` | 1.00 |
| `slippage_bps` | 10 (0.10%) |
| `max_position_shares` | 1 |
| `max_exposure_fraction` | 0.50 |
| `max_data_delay_seconds` | 3600 |

Write money values as strings in JSON (`"1.00"`), not as floats. All arithmetic
uses `Decimal`.

## Reliability guarantees

| Guarantee | How it is enforced | Tested in |
|---|---|---|
| Same input, same output | Decimal arithmetic, fixed check order, no clock or randomness | `test_two_fresh_runs_are_identical` |
| A rerun never duplicates a fill | Each bar is processed once (`state.last_seq`); stable `decision_id`; `UNIQUE` constraint on fills | `test_rerun_changes_nothing`, `test_double_fill_impossible_at_database_level` |
| A crash loses nothing and corrupts nothing | Each bar is one `BEGIN IMMEDIATE ... COMMIT` transaction | `test_exception_mid_bar_rolls_back_whole_bar`, `test_process_killed_mid_bar_resumes_cleanly` |
| A stop resumes from the same point | The rerun continues after the last committed bar | `test_stop_and_resume_equals_full_run`, `test_one_bar_at_a_time_equals_full_run` |
| A future bar cannot change a past decision | Decisions use only bars up to the current one | `test_changing_a_future_bar_keeps_past_decisions` |
| Past data cannot be rewritten | A processed bar's digest must still match; otherwise the run is refused | `test_changing_a_past_bar_is_refused` |
| Missing, duplicate or late input is not valid | Input validation; late data leads to a missed fill | `tests/test_data.py`, `test_late_data_is_not_filled_retroactively` |
| A journal cannot be reused with other settings | The symbol, rule, config digest, data kind and source are bound to the journal | `test_database_bound_to_its_run_settings` |
| Bookkeeping is right | `audit.py` recounts cash and shares from the fills alone | `tests/test_audit_cli.py` (12 tampering cases) |

The tests were also checked by injecting 14 deliberate bugs into the code. These
included a flipped slippage sign, look-ahead, a commit after a crash and removed
input checks. The suite caught every one.

### Exit codes

| | `paper.py` | `audit.py` |
|---|---|---|
| 0 | ok | all checks pass |
| 1 | – | at least one check failed |
| 2 | bad input | cannot read the journal |
| 3 | journal does not match the run settings | – |
| 4 | bad config | – |

## Journal (SQLite)

| Table | Contents |
|---|---|
| `meta` | Symbol, rule, config JSON and its digest, data kind, source, schema version |
| `bars` | Every processed bar with its SHA-256 digest |
| `decisions` | One row per bar: the input digest, proposal, risk verdict, balances before and status |
| `fills` | The simulated fills: price, fee, and cash and shares after |
| `state` | Current cash, shares and the last processed bar |

Decision statuses: `no_signal`, `no_order` (already at target), `vetoed`,
`pending`, `filled`, `missed_late_data`, `rejected_insufficient_cash`,
`rejected_insufficient_shares`.

To replay different data or settings, use a new `--db`. An existing journal
refuses changed past bars or other settings on purpose.

## Not supported (by design, in this phase)

- Real trades, broker accounts, paper-trading APIs, paid tools or automatic deployment
- Live or continuous data feeds, or scheduling
- More than one symbol, shorting, leverage or fractional shares
- Intrabar fills, order-book or queue modelling, partial fills or liquidity limits
- Any claim about returns: the bundled data is synthetic

Any step beyond this local simulation needs a separate decision.
