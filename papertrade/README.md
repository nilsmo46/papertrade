# Paper trading engine

Runs strategies against live NSE prices during market hours and keeps a simulated
book: orders, fills, stops/targets, Zerodha-style charges, per-strategy P&L.
**It never places real orders.** Sensibull has no public paper-trading API, so the
"paper broker" is local.

Data: **Kotak Neo** when `neo.env` holds a consumer key (no daily login), else
**Kite Connect** if you logged in today, else **Yahoo** (~1 min delayed). Cash
strategies run either way; options strategies need a broker feed (Yahoo has no NSE
option prices) and stay flat without one. `"data_source"` in `config.json` can pin
`neo`, `kite` or `yahoo`; `"broker"` picks the charge rates (`zerodha`, the default,
or `kotak_neo`: F&O ₹10 per order). Change either only between paper months. The 08:45 Nifty 500 scan always
uses Yahoo, so it matches the `experiment/` harness exactly.

## Strategies (`config.json`)

Each strategy has its own account (₹10L cash, ₹2L options), so results compare cleanly.

| Name | Product | Idea | Hypothesis being tested |
|---|---|---|---|
| `nr7_swing` | CNC | Scanner NR7 (score ≥ 7, longs), stop-entry at `BUY_ABOVE` for 3 sessions, scanner stop, 2R target, 20-day time stop | Volatility compression → expansion, fixed reward |
| `inside_candle_swing` | CNC | Same, inside-candle setups | Same, different compression pattern |
| `nr7_swing_position` | CNC | NR7, entry only on a **daily close** above trigger with ≥ 1.5× volume; exit on close below scanner stop or 3×ATR chandelier trail; 60-day hold; intraday hard stop 1 ATR lower | Fewer false breakouts + letting winners run beats fixed 2R |
| `orb_15m` | MIS | Nifty 50, 09:15–09:30 range, OCO breakout either side, stop at the other side, 2R, entries until 14:30 | Baseline opening-range breakout |
| `orb_15m_narrow` | MIS | Same, only stocks whose last daily bar was NR7 or inside (Crabel) | Narrow-range days make ORB work better |
| `opt_orb` | OPT | NIFTY 15m opening range, first **close** outside it → buy ATM CE/PE (weekly, not expiry day); stop at range midpoint, 2R on spot | Index ORB carries to options after theta + spread |
| `opt_nr7_trend` | OPT | 5m NR7 bar broken in the direction of the 15m trend (EMA20/50 + RSI) → buy ATM CE/PE; max 2/day | Port of `nr7-options-scanner/app.py` |
| `opt_orb_itm`, `opt_nr7_trend_itm` | OPT | Same signals, strike 2 steps (100 pts) in the money | Higher delta and less time value lose less to theta than ATM |
| `opt_macd_trend_itm` (disabled) | OPT | 5m MACD histogram crosses zero with the 15m trend (EMA20/50 + RSI), ITM strike | A momentum trigger beats the NR7 trigger |
| `gap_and_go` | CNC | Yesterday: gap up ≥ 3%, ≥ 3× volume, close in the top 30% and above the open → buy today's open; stop = gap-day low (≤ 3 ATR); 20-session time exit | Price + volume reaction to news drifts on (research: the only daily signal positive vs a matched benchmark in every year) |
| `gap_and_go_trail` | CNC | Same entries, exit on a 5×ATR chandelier trail (up to 60 sessions) | Does trailing catch the big runners better than a time exit? |
| `earnings_drift` | CNC | NSE results date; 2-session reaction ≥ +8% on ≥ 2× volume → buy next open, 20-session hold | Post-earnings-announcement drift (documented for India) |
| `news_reaction` (disabled) | CNC | NSE announcement (credit rating, order win) whose reaction session is ≥ +2% on ≥ 1.5× volume → buy next open, 20 sessions | Material news + a confirming reaction drifts |

Shared sizing (cash): 0.5% of equity risked per trade, ≤ 20% of equity per position,
≤ 5 open positions, 1× gross exposure, 5 bps slippage per fill.
Options: 1% risk per trade from an ATM-delta (0.5) estimate, ≤ 2 lots, ≤ 40% of the
account in premium, 35% premium stop, 2% daily loss limit, squared off 15:15, bought
at the ask and sold at the bid (live quotes) — replayed bars use close ± 0.5 pt.

**Freeze `config.json` for the month.** Changing parameters mid-trial makes the
results meaningless.

Event strategies read NSE's public board-meeting calendar and announcements
(`news.py`, cached in `cache/nse/`). They act at 08:45 on the last completed
session, buying at the open, so news after 15:30 waits a day. Per-strategy
`max_open_positions` / `max_position_pct` / `risk_per_trade_pct` in a strategy's
config block override the global ones.

## Research (why these strategies)

```bash
.venv/bin/python -m papertrade research      # ~3 years of Nifty 500 daily bars, ~2 min
```

Tests about 20 entry signals (NR7, inside bar, RSI(2), RSI(14), MACD, Donchian, 52-week
high, EMA pullback, Bollinger squeeze, VCP, bull flag, gap-and-go, earnings, NSE
news, random control) × about 12 exits (fixed 2R, ATR/percentage trails, breakeven, EMA20
close, time) plus a momentum rotation. It also covers:
- chart patterns (W, M, triangles, head and shoulders)
- short-term reversal, momentum-leader dips, RS-line leadership
- bulk-deal buys and pairs trading

Writes `ledger/research/<span>/`. Use `--only a,b --tag name` for a subset in its own folder.

```bash
.venv/bin/python -m papertrade fno-research  # NIFTY/BANKNIFTY/VIX 2008-26 timing; weekly options on real NSE prices
```

Findings and caveats: [RESEARCH.md](RESEARCH.md). For the full history of what was built, run and
concluded, see [PROGRESS.md](PROGRESS.md). For the ₹20K/₹50K study, see `studies/` (config +
`small_capital_report.py`).

## Before the month: free signal check

```bash
.venv/bin/python -m papertrade signal-check     # 60 days of NIFTY 5m from Yahoo, no Kite needed
```

Runs the same signal code as the live options strategies and reports the spot
edge (R, win rate) plus a rough option estimate after theta and spread.

## Backtest (last ~6 months)

```bash
.venv/bin/python -m papertrade backtest                       # all strategies, default label bt_<start>_<end>
.venv/bin/python -m papertrade backtest --start 2026-05-25 --only nr7_swing,orb_15m --label try1
.venv/bin/python -m papertrade report --backtest try1
```

Runs the **same engine and strategy code** as the live month, one simulated
session at a time, with data cut off at each simulated day (no look-ahead).

| Strategy kind | What the backtest uses |
|---|---|
| Swing (CNC) | Full range. Nifty 500 scan each day, fills on daily bars (stop first if a bar hits both). |
| Intraday cash ORB | **With a Kite session:** 1m bars for the full range. **Without one:** Yahoo 5m, last ~60 days only. |
| Options | NIFTY spot bars as above. Premiums are **modelled** (Black-Scholes, IV = previous day's India VIX, no skew) because Kite has no data for expired contracts. |

Results land in `ledger/backtests/<label>/` (state, trades, equity, meta). The
report adds net P&L by month, so you can see whether one month carried a strategy.
Biases to keep in mind: current index membership (survivorship), daily-bar fills
for swing, and the options model (no IV crush or skew).

## Kotak Neo setup (once)

1. Kotak Neo app or web → More → **Trade API** → create an application → copy the
   consumer key.
2. `cp papertrade/neo.env.example papertrade/neo.env` and set `NEO_CONSUMER_KEY=` (gitignored).
3. `.venv/bin/python -m papertrade neo-check`: runs every call the engine uses
   (instrument master, quotes, daily and 1-minute candles, an ATM NIFTY option) and
   prints what came back. Run it once during market hours.

Market data on Neo needs only the consumer key: no MPIN, TOTP, password or mobile
number is used or stored, so this setup cannot place orders.

## Kite setup (optional fallback)

1. In your Kite Connect app, set **Redirect URL** to `http://127.0.0.1:8765/`.
2. Create `papertrade/kite.env` (gitignored):
   ```
   KITE_API_KEY=xxxx
   KITE_API_SECRET=xxxx
   ```
3. Every trading morning before 08:45: `.venv/bin/python -m papertrade login`.
   It opens the Kite login page and captures the token itself. If the browser
   redirect fails, use `login --token '<the full redirect URL>'`. The running
   engine picks up the new session on its next poll; no restart needed.

Data-only use needs no static IP. Real order placement (not built) would.

## Day

| IST | What happens |
|---|---|
| 08:45 | Nifty 500 scan → swing orders; narrow-range list for `orb_15m_narrow` |
| 09:15–15:45 | 1m bars every minute; fills / stops / targets; ORBs arm at 09:30; options trade from signals |
| 15:15 | Square off all MIS and options |
| 15:45 | EOD: close-confirmed entries/exits for `nr7_swing_position`, time stops, order expiry, equity snapshot |

Restart-safe: state is saved after every poll and missed bars are replayed in
order, so a crash or a sleeping Mac catches up instead of skipping. Holidays
produce no bars and do not age orders.

## Commands

```bash
V=.venv/bin/python
$V -m papertrade login                     # daily, before 08:45
$V -m papertrade run                       # foreground loop
$V -m papertrade report                    # summary, open positions, pending orders, last trades
.venv/bin/streamlit run papertrade/dashboard.py
$V -m papertrade signal-check
$V -m papertrade reset                     # wipe state + ledger, start a fresh month
$V -m unittest discover -s papertrade/tests -t .
```

## Run in the background (macOS)

```bash
cp papertrade/com.nilesh.papertrade.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.nilesh.papertrade.plist     # start (and at every login)
launchctl unload ~/Library/LaunchAgents/com.nilesh.papertrade.plist   # stop
```

`caffeinate -i` stops idle sleep; closing the lid still sleeps the Mac unless it
is on power with an external display. The engine catches up after waking, but
only for the current day — for an unattended month a small always-on box (VPS,
Raspberry Pi) is better.

## Judging the month

Decide pass criteria **before** starting, e.g. per strategy: ≥ 30 closed trades,
profit factor > 1.3 after charges, max drawdown under your limit. With 7
strategies, at least one will look good by luck. A strategy that passes should
pass a second untouched month before any real money.

## Adding a strategy

Write a class in `strategies.py` (constructor `(name, params, watchlist)`, any of
the `prepare` / `on_scan` / `on_bar` / `on_close` hooks), register it in
`STRATEGY_TYPES`, add a block to `config.json`.

## Files

`state.json` (live book), `ledger/live/{orders,fills,trades,equity,scans,errors}.jsonl`
(append-only history), `logs/papertrade.log`, `neo.env`, `kite.env` + `.kite_session.json`
(secrets, gitignored, session file is chmod 600).

## Caveats

Fills are simulated from 1m OHLC, so real fills on fast breakouts will be worse.
Options fills use live bid/ask only when the bar is fresh. During catch-up
replay they use a fixed half-spread, and each trade records which
(`entry_source` / `exit_source`). Charges are approximate (`charges.py`, re-check
the rates). The Nifty 500 list is current membership. Not investment advice.
