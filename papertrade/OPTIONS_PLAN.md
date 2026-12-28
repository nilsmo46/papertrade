# Plan: intraday Nifty 50 index options (paper)

**Status (2026-11-23):** steps 1–5 of §8 are implemented: `signal_check.py`, `kite.py`,
`data.HybridData`, `signals.py`, `strategies.OptionsBuyer`, and `opt_orb` / `opt_nr7_trend`
in `config.json`. Step 6 (the forward month) is next. Not done yet: a separate expiry-day
strategy, the gap-open filter, and a dashboard section just for options. Scope is **NIFTY index options, intraday,
buying only** (long CE / long PE). No option selling, no stock options, nothing
carried overnight.

---

## 1. The blocker: option prices

Yahoo has no usable NSE option data, so the current engine cannot price a single
option contract. Everything else here depends on picking a data source.

| Source | Live option quotes | Cost | Verdict |
|---|---|---|---|
| Yahoo | No (index spot only) | Free | Signals only |
| NSE website option chain | Snapshot, delayed, no 1m bars, blocks scrapers | Free | Not reliable for a month of unattended running |
| **Kite Connect** | WebSocket ticks, 1m historical for *live* contracts | ₹500/month | **Recommended**: same app setup as in the video, and the architecture doc already names it |
| Upstox / Angel SmartAPI | WebSocket ticks | Free or low cost (check current terms) | Good alternative; same `Provider` interface |

**Decision needed:** Kite or a free broker API. A paper account doesn't need any real
capital at the broker, only API access.

Kite caveat: expired contracts have no historical data, so **option P&L can only be
collected going forward**. Signals on the index can still be backtested on Yahoo
(see §7).

## 2. Contract model

- **Underlying for signals:** NIFTY spot, 1m bars (Yahoo or broker). Note that `^NSEI`
  has **zero volume**, so a VWAP on spot is meaningless. If a strategy needs VWAP or
  volume, use the **NIFTY current-month future**.
- **Contract:** the nearest weekly expiry, picked at the moment the trade triggers.
  - Strike: ATM, rounded to 50. `strike_offset` is configurable (0 = ATM, −1 = one
    strike ITM for CE).
  - Move to the next expiry when 0 trading days are left (no expiry-day trades by
    default, see §5).
- **Instrument master:** download the broker's instrument list daily at 08:45 and keep
  expiry dates, strikes, tokens and **lot size**. Lot size and the expiry weekday
  have both been changed by NSE/SEBI recently, so read them from the instrument file
  and never hard-code them.

## 3. Strategies to trial

Each gets its own account (suggested ₹2L), the same as the cash strategies.

| Name | Signal (on NIFTY spot) | Source |
|---|---|---|
| `opt_nr7_trend` | 5m NR7 bar breaks with 15m bias (EMA20 > EMA50, RSI > 55 for CE; mirror for PE) | Port of `nr7-options-scanner/app.py`. Drop its VWAP filter (zero-volume bug above; it also isn't reset daily). |
| `opt_orb_15m` | 09:15–09:30 range breakout, first break only, one trade a day | Same logic as `orb_15m`, but trades the option |
| `opt_orb_15m_filtered` *(optional)* | ORB, only when the previous day was an NR7 day on daily NIFTY | Links your daily NR7 work to intraday |

Keep it to two or three. With roughly 20 sessions in a month and one or two trades a
day, each strategy only gets 20–40 trades. That is already a thin sample.

## 4. Order and exit model

The current broker triggers and fills on the same symbol. Options need two symbols:

- **Trigger on spot, fill on the option.** New order type `underlying_trigger`: when
  NIFTY crosses the level, buy the chosen contract at its **ask** (or the 1m bar's
  open + slippage if only bars are available).
- **Stop and target on the spot level**, which is where the signal is defined, e.g.
  stop = the other side of the range and target = 2R on spot. Exits happen at the
  option's **bid** at that moment.
- **Premium stop as a backstop:** also exit if the premium falls 35% from entry
  (time decay can bleed a position while spot sits still).
- **Time exits:** no new entries after 14:30; square off at 15:15. If spot has not
  moved within N minutes (e.g. 45), exit (optional `max_minutes`).

## 5. Risk and sizing

- Size in **lots**: `lots = floor(risk_budget / ((entry_premium − premium_at_spot_stop) × lot_size))`.
  The premium at the stop is estimated as `entry − delta × spot_risk`, with delta ≈ 0.5
  for ATM. Cap at `max_lots` (start with 1–2).
- Risk per trade: 1% of the strategy account. Max loss per day: 2%, after which that
  strategy stops trading for the day.
- Max one open option position per strategy.
- **Expiry day:** off by default (`trade_expiry_day: false`). ATM gamma on expiry
  afternoon makes 1m-bar fills fiction. It can be enabled later as its own strategy.
- Skip the first 5 minutes after any gap open larger than 1% (optional).

## 6. Costs and fills (where paper results lie most)

- New `OPT` product in `charges.py`: ₹20/order brokerage, STT on the sell-side
  **premium**, exchange transaction charge on premium, SEBI fee, stamp duty on buys,
  GST. Rates change with budgets, so keep them in config with a "last verified" date.
- **Spread is the big one.** ATM NIFTY weeklies are usually 0.05–0.5 points wide, but
  it can widen sharply in fast markets. Record bid/ask at entry and exit from ticks.
  If only 1m bars are available, charge a configurable `spread_points` (start with 1.0)
  on each side.
- Log `fill_source ∈ {tick_bidask, bar_ohlc}` on every trade and never mix the two
  in one performance number (same rule as architecture doc §10).

## 7. Validation before going live on paper

1. **Signal backtest on spot (Yahoo, free):** run both signals over the last ~60 days
   of NIFTY 5m data and measure spot move after the trigger (MFE/MAE, hit rate to
   2R). If the spot edge isn't there, the option version will be worse. This needs no
   broker and can be built first.
2. **Option P&L estimate:** apply delta ≈ 0.5, a fixed theta per minute and the spread
   to the spot results. This is rough and clearly labelled as an estimate.
3. **Forward paper month** with real option quotes: the actual test.

## 8. Build order

| Step | Work | Needs broker? |
|---|---|---|
| 1 | Spot signal backtest for `opt_nr7_trend` and `opt_orb_15m` (§7.1–7.2) | No |
| 2 | `Provider` interface in `data.py`; Kite (or Upstox) implementation: login with daily token, instrument master, WebSocket ticks → 1m bars, quote snapshot | Yes |
| 3 | Contract resolver (expiry, ATM strike, lot size) + `OPT` charges | Yes |
| 4 | `underlying_trigger` orders, premium stop, daily loss limit in the broker | No (unit-testable with fake quotes) |
| 5 | Strategies + config + dashboard section for options accounts | — |
| 6 | Run forward for a month alongside the cash strategies | Yes |

**Daily login:** broker access tokens expire every day, so someone has to log in each
morning before 08:45. Kite needs a manual login; full automation (TOTP) is possible but
is a security trade-off. The engine should keep the cash strategies running on Yahoo
if the options login is missing.

## 9. Open questions for you

1. Kite (₹500/month) or a free broker API?
2. Buying only, or should option **selling** (defined-risk spreads) be in scope later?
3. Account size per options strategy (₹2L suggested) and `max_lots`?
4. Expiry-day trading: off, or a separate strategy?
