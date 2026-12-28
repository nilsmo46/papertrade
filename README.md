# papertrade

Paper-trading engine for NSE stocks and NIFTY options, plus the backtest harness it is checked against.
It runs strategies on live prices during market hours and keeps a simulated book (orders, fills, stops,
targets, broker charges, per-strategy P&L). **It never places real orders.**

| Folder | What it is |
|---|---|
| [`papertrade/`](papertrade/README.md) | Live paper engine: data feeds (Kotak Neo, Kite, Yahoo), local paper broker, strategies, reports, dashboard, research studies |
| `experiment/` | Day-by-day backtest harness and ledger the engine's daily scan must match |
| `gemini_nr7_batched_volume.py` | NR7 / inside-candle setup scanner and indicators used by both |

```bash
pip install -r requirements.txt
python -m papertrade --help
python -m unittest discover -s papertrade/tests -t .    # 69 tests
python -m unittest discover -s experiment/tests -t .    # 31 tests
```

Strategies, hypotheses and results so far: [`papertrade/README.md`](papertrade/README.md),
[`papertrade/PROGRESS.md`](papertrade/PROGRESS.md), [`papertrade/RESEARCH.md`](papertrade/RESEARCH.md).

Not investment advice. Paper results only.
