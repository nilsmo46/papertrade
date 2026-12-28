# Scanner profitability experiment

Wraps the existing NR7 / inside-candle scanner (`gemini_nr7_batched_volume.py`) in a
self-running, append-only experiment. It answers one question: **do the scanner's flags
have measurable predictive value after costs?** It is not a trading system.

```
SIGNAL GENERATED -> FOLLOWED -> OUTCOME OBSERVED -> PERFORMANCE AGGREGATED
```

## Commands

```bash
V=.venv/bin/python

$V -m experiment daily                       # scan last completed session, then follow open signals
$V -m experiment daily --date 2026-03-04     # re-run a specific session
$V -m experiment daily --force               # rescan a session already recorded
$V -m experiment follow                      # update horizons/trades only
$V -m experiment backtest --start 2025-09-01 --end 2026-02-28 --label bt_h2
$V -m experiment report --dataset live       # or backtest / both
```

Re-runs are safe: a completed `run_id` is skipped, signal IDs are deterministic, and
observations already recorded are never rewritten.

## Cron

```cron
# Weekdays 19:30 IST, after NSE close and Yahoo's EOD update
30 19 * * 1-5 cd /Users/nileshpanda/Documents/codes/py_test_np && .venv/bin/python -m experiment daily >> experiment/logs/cron.log 2>&1
```

Weekend/holiday runs are harmless — the scan anchors to the last completed session and
the duplicate `run_id` is skipped. Logs go to `experiment/logs/experiment.log`.

## Layout

| Path | Contents |
|---|---|
| `core.py` | config, deterministic IDs, JSONL ledger |
| `market_data.py` | yfinance bars, benchmark, sector map, cache |
| `simulate.py` | pure follow-through + trade simulation (no network) |
| `report.py` | performance metrics + false-confidence diagnostics |
| `cli.py` | `daily` / `follow` / `backtest` / `report` |
| `ledger/live/` | live paper-tracking records |
| `ledger/backtest/` | historical backtest records (kept strictly separate) |
| `config.json` | all assumptions (costs, horizons, target R, entry window) |

## Tests

```bash
.venv/bin/python -m unittest experiment.tests.test_experiment
```
