# Strategy research: findings (Nov 2026)

`python -m papertrade research`, 2023-12-06 .. 2026-11-20, current Nifty 500, liquid names only
(≥ ₹10 Cr/day turnover, price ≥ 50). In-sample (IS) before 2025-06-01, out-of-sample (OOS) after.

## How to read the numbers

- **excess %** = trade return after costs minus an equal-weight buy-and-hold of every liquid
  stock over exactly the same days. A strategy has to beat "just own the market", not 0.
- Round-trip cost ≈ **0.34 %** (CNC charges + 5 bps slippage per side). The **random-entry
  control** scores −0.26 to −0.68 % depending on the exit: that is the "no skill" line.
- Most signals have thousands of trades, so `t_excess` (excess ÷ its standard error) is a
  fair significance check: |t| < 2 is noise.
- Survivorship bias (current index members) flatters raw returns, which is why only excess is
  trusted. The news history only goes back to Dec 2023 on NSE's API as used here.

## 1. Entry signals

| Signal | Trades | Best exit | Excess % / trade | t | Each year positive? | Verdict |
|---|---|---|---|---|---|---|
| **gap_and_go** (gap ≥ 3 %, ≥ 3× vol, strong close) | 320 | 20-day time | **+0.90** | 1.5 | 2024 +0.7, 2025 +0.8, 2026 +1.4 | **Paper-trade.** Neighbouring parameters also positive (see below) |
| **earnings reaction ≥ 8 %**, ≥ 2× vol | 398 | 20-day time | **+0.65** | 1.3 | 2024 +0.4, 2025 +1.0, 2026 +0.5 | **Paper-trade.** Matches PEAD literature for India |
| earnings reaction ≥ 5 % | 825 | 20-day time | +0.24 | 0.8 | mixed | Weaker: the bigger the surprise, the stronger the drift |
| every results event (control) | 2585 | 40-day time | −0.20 | −1.1 | no | Results alone are not a signal; the *reaction* is |
| news: credit rating, +2 % reaction | 50 | 5 ATR trail | +2.14 | 1.6 | OOS only | Tiny sample; **failed** the 3-year engine test (section 5) |
| news: order win, +2 % reaction | 76 | 20-day time | +1.02 | 0.8 | OOS only | Same; failed with 2024 included |
| news: acquisition / merger | 77 / 16 | – | −0.4 / −1.9 | – | – | Avoid; mergers sold off |
| VCP breakout | 126 | 10-day time | +0.68 | 1.1 | bear years negative | Too few trades; watch, don't trade |
| 52-week high on volume | 1662 | 5 ATR trail | −0.03 | −0.1 | – | No edge after costs |
| Donchian 55 breakout | 2777 | 5 ATR trail | −0.08 | −0.4 | – | No edge after costs |
| MACD cross above zero (> SMA200) | 3076 | 5 ATR trail | −0.09 | −0.4 | – | No edge |
| MACD cross below zero (dip buy) | 2648 | EMA20 close | −0.39 | −3.4 | – | Worse than random |
| RSI(2) < 10 pullback (Connors) | 7729 | close > SMA5 | −0.22 | −5.0 | – | **59 % win rate, still loses**: the edge is smaller than costs |
| RSI(14) reclaims 40 | 3349 | EMA20 close | −0.53 | −9.1 | – | Worse than random |
| EMA20 pullback in stacked trend | 6978 | fixed 2R | −0.24 | −3.6 | – | No edge |
| Bollinger squeeze breakout | 916 | 5 ATR trail | −0.35 | −1.0 | – | No edge |
| Bull flag | 511 | no stop | −0.27 | −0.5 | – | No edge |
| **NR7 breakout** (buy-stop) | 10163 | no stop | −0.24 | −2.4 | – | Same-bar ambiguity: 31 % of entries; ex-those +0.73 R. Unresolved without intraday bars |
| NR7, close-confirmed | 8234 | 5 ATR trail | −0.16 | −1.3 | – | No ambiguity, no edge |
| Inside-bar breakout | 9336 | no stop | −0.46 | −4.6 | – | No edge |

Gap-and-go robustness (20-day time exit, excess %): gap 3 % / vol 3× / close-top-30 % is the
peak (+0.90), but 3 %/2×/0.7 = +0.49, 3 %/5×/0.7 = +0.80, 2 %/5×/0.7 = +0.28, 4 %/3×/0.7 = +0.45.
A strong close (top 30 %) matters most; weak-close variants are ~0. Earnings: every ≥ 8 %
variant is +0.55 to +0.80. Neither result is "significant" alone (t ≈ 1.3–1.5); both agree with
published work (event drift / PEAD), which is why they get paper money and the rest don't.

**Bottom line on indicators:** RSI and MACD signals, on their own, did not beat buying the
market in this sample, and several were reliably worse. What worked was *information*: a
stock reacting hard, on volume, to news.

## 2. Exits and trailing stops

Same entries, different exits (excess % per trade):

| Exit | random | NR7 | Donchian | 52w high | gap_and_go | earnings ≥ 5 % |
|---|---|---|---|---|---|---|
| fixed 2R target (20 d) | −0.46 | −0.64 | −0.28 | −0.41 | +0.82 | +0.35 |
| breakeven at 1R, then 2 ATR trail | −0.52 | −0.62 | −0.41 | −0.26 | +0.24 | +0.02 |
| half at 2R, rest 3 ATR trail | −0.60 | −0.63 | −0.42 | −0.38 | +0.25 | +0.06 |
| 2 ATR chandelier | −0.50 | −0.58 | −0.41 | −0.52 | +0.15 | −0.01 |
| 3 ATR chandelier | −0.68 | −0.58 | −0.47 | −0.28 | +0.04 | −0.06 |
| 5 ATR chandelier | −0.46 | −0.56 | **−0.08** | **−0.03** | +0.78 | +0.01 |
| 10 % trail | −0.64 | −0.54 | −0.37 | −0.19 | +0.51 | −0.01 |
| close below EMA20 | −0.33 | −0.53 | −0.33 | −0.26 | +0.32 | +0.30 |
| 20-day time (signal stop) | −0.48 | −0.56 | −0.44 | −0.48 | **+0.90** | +0.24 |
| 20-day time, no stop | −0.26 | −0.24 | −0.49 | −0.37 | +0.88 | **+0.62** |

What this says:
1. **Tight trails and early breakeven hurt.** Daily noise in Indian mid/small caps is large; a
   2–3 ATR trail or a breakeven stop turns would-be winners into scratch losses. Random entries
   show it plainly: tighter = worse.
2. **Trailing does not create edge.** On signals with no edge, no exit rescues them. On signals
   with edge, a simple time exit was as good or better on average.
3. **Wide trails (5 ATR) are the only trails worth using**, and only for breakouts/trends: they
   lift Donchian/52w-high to about breakeven and, on gap_and_go, catch the biggest runners
   (90th percentile trade +20.6 % vs +15.5 % for the time exit; best +77 %), at the cost of a
   lower median and more volatile year-to-year results (2025: −0.16).
4. Hence two live variants on identical entries: `gap_and_go` (time exit) vs
   `gap_and_go_trail` (5 ATR, up to 60 sessions). The forward month tests the trailing question
   directly instead of assuming the answer.

## 3. Momentum rotation (Nifty200-Momentum-30 style)

Vol-adjusted 6 + 12-month return, top N, monthly rebalance, costs on turnover:

| Portfolio | CAGR | Max DD |
|---|---|---|
| Top 10 | 5.7 % | −35.8 % |
| Top 10, cash when NIFTY < SMA200 | 11.0 % | −15.6 % |
| Top 20 | 6.9 % | −30.5 % |
| Top 20 + regime | 9.2 % | −15.7 % |
| Equal-weight all liquid (benchmark) | 14.2 % | −21.6 % |
| NIFTY 50 | 7.4 % | −15.8 % |

Momentum lagged equal-weight over this window. That matches the index's own recent
record (NSE's Momentum-30 had a −19 % year), and long-run studies put its edge in the
illiquid names. A monthly strategy also gives about one data point in a one-month trial, so
it is not in the paper month. The regime filter (NIFTY above SMA200) roughly halved drawdowns
everywhere, so it is worth keeping in mind for any real-money position strategy.

## 4. Intraday NIFTY options signals (spot R, Yahoo 5m, 60 days, `signal-check`)

| Signal | Trades | Spot avg R | First / second half | Option estimate (pts) |
|---|---|---|---|---|
| ORB 15m | 56 | +0.28 | +0.45 / +0.12 | −3.7 |
| NR7 + trend | 89 | +0.22 | +0.24 / +0.20 | −2.5 |
| MACD + trend (new) | 45 | +0.18 | +0.41 / −0.01 | +1.6 |
| RSI pullback in trend (new) | 21–32 | +0.19 to +0.23 | – | −1.6 to −2.3 |

All are positive on spot but marginal once theta and spread are paid. MACD-trend went into
the config as `opt_macd_trend_itm`, but the modelled engine backtest (section 5) lost, so it
is disabled. RSI-pullback is in `signals.py` but not configured, because of too few trades. Sixty days is a small sample. Kite 1m history
would allow a far longer test.

## 5. Through the real engine (`backtest`, 2024-01-01 .. 2026-11-20, ₹10L each)

Same code as the paper month: next-open fills, 5 bps slippage, Zerodha charges, ≤ 8
positions of ≤ 12 % each, 0.5 % risk per trade, max 3 new per day.

| Strategy | Trades | Win % | Avg R | PF | Return | Max DD | Avg R 2024 / 2025 / 2026 | Avg exposure |
|---|---|---|---|---|---|---|---|---|
| `gap_and_go` | 236 | 41 | +0.27 | 1.44 | **+33.7 %** | −11.5 % | +0.09 / +0.43 / +0.30 | 0.35× |
| `gap_and_go_trail` | 175 | 28 | +0.25 | 1.35 | +27.7 % | −14.5 % | +0.03 / +0.21 / +0.57 | 0.46× |
| `earnings_drift` | 147 | 47 | +0.03 | 1.06 | +2.7 % | −5.5 % | +0.02 / −0.16 / +0.24 | 0.16× |
| `news_reaction` | 205 | 20 | −0.18 | 0.82 | −10.8 % | −22.4 % | −0.36 / −0.47 / +0.28 | 0.18× |

- `gap_and_go` was positive in every year and is the strongest candidate. It is about 10 %/yr on
  the account with only 35 % average exposure. Equal-weight buy-and-hold made 14 %/yr fully
  invested, so this is better per rupee deployed, not better in absolute terms.
- The trailing variant made less overall and its results swing more from year to year. Its
  2026 is better because of a few long runners. The forward month keeps both.
- `earnings_drift` is about breakeven after costs: the drift exists, but it's small.
- **`news_reaction` is disabled.** Research looked good on 2025–26 only. The engine run, with
  NSE news back to 2024, lost money in 2024 and 2025. That's a textbook in-sample illusion, and
  it's why every candidate gets a second, longer test before paper money.
- `opt_macd_trend_itm` (modelled premiums, Aug–Nov 2026): 35 trades, −6.6 %, PF 0.65 →
  **disabled**. Compare `opt_orb` +12.9 % and `opt_nr7_trend_itm` +7.0 % on the same days.

## 6. Chart patterns (W, M, triangles, head and shoulders)

Run: `python -m papertrade research --only <pattern signals> --tag patterns`, Dec 2023 – Nov 2026.
Output is in `ledger/research/2023-12-06_2026-11-20_patterns/`.

- **Detection** (`_chart_patterns` in `research.py`):
  - Patterns are built from swing highs and lows (the extreme of a 2k+1 bar window). A swing is
    only used k sessions after it prints, so there is no look-ahead.
  - Two scales: k=5 (patterns over 15–120 sessions) and k=10 (30–240 sessions, the larger time frame).
  - A trade fires on the first close through the neckline or trendline; entry is the next open.
- **Exits:** all trend exits, plus the textbook "measured" exit (stop at the pattern low, target =
  breakout level + pattern height), plus 7/15 % and 10/20 %.
- **Bearish patterns** (M, H&S top, descending triangle, symmetric breakdown) are simulated as
  shorts. Their excess is measured against being short the market.
- The random-entry control scored −0.26 % per trade.

| Pattern | Best exit | n | Excess % / trade | Excluding top 5 trades | Verdict |
|---|---|---|---|---|---|
| Inverse H&S, k10 | no stop, 20 days | 77 | +2.46 (t 1.8) | +0.28 | 5 trades carry it; 2024 ≈ 0; ~25 signals/yr |
| Inverse H&S + volume, k10 | fixed 2R | 42 | +2.51 (t 1.6) | −0.09 | same trades, smaller |
| Double top (M) short, k5 | measured | 403 | +1.66 (t 3.4) | +1.34 | real but tiny: +0.5 % absolute; other exits ≈ +0.3 |
| Double bottom (W), k5 | trail 5 ATR | 433 | +0.32 | −0.40 | none (median −2.8 %) |
| Double bottom (W), k10 | time 10 | 151 | −0.42 | | none |
| Ascending triangle, k5 / k10 | | 260 / 99 | −0.43 / −0.80 | | worse than random |
| Symmetric triangle up, k5 / k10 | | 241 / 152 | +0.22 / −0.30 | | none |
| Descending triangle / sym. down / H&S top (short) | | | −1.3 to +0.4 | | none |

- **No bullish pattern beats random entries reliably.** The volume-confirmed breakouts were no
  better. The pattern stops are wide (median risk 13–15 % to the pattern low), which is also why
  fixed 7–10 % stops did no better: they cut most trades before the measured move.
- The large-scale inverse H&S is the only one positive under every exit (+0.2 to +2.5). But it
  disappears once you drop its 5 best trades, and it relies on 2025–26 (2024: +0.05). Treat it
  as **watch list, not deploy**.
- The M top "works" as a short only against a rising market, and only with the measured exit.
  Net of costs it makes +0.5 % per trade, and shorting overnight needs stock futures. At most,
  use it as a **reason to exit or avoid** a holding.

## 7. Index timing, option premium, and more stock ideas (Nov 2026)

Index and F&O: `python -m papertrade fno-research` (`fno_research.py`), output in `ledger/research/fno_*`.

- **Index timing, NIFTY 2008–2026** (cash earns 0, futures costs):

  | Rule | Return | Worst fall |
  |---|---|---|
  | Buy and hold | 9.0 %/yr | −52 % |
  | Turn of month | 5.4 %/yr | −18 % |
  | Above SMA200 | 6.7 %/yr | −24 % |

  RSI(2) dips and buying after VIX spikes made 0–2 %/yr. Every timing rule loses return; turn of
  month and the SMA200 filter only reduce risk.
- **Overnight vs intraday:** the whole 19-year index gain came overnight (+9.6 bps a night,
  t = 11; intraday −5.3 bps). That is computed on the index close. Bought at the tradeable
  15:25 bar over the last 60 days it was +3 bps, below futures costs.
- **Option premium (VIX model):**
  - VIX overstates the weekly move: it implied 2.72 % against 1.98 % realised.
  - Short straddles pay only if options are priced at the full VIX. At 0.9× VIX they break even.
- **Option premium at REAL NSE closing prices** (weekly NIFTY, expiry to expiry, 2023–2026,
  200 weeks):
  - Real ATM premiums averaged **0.89× the VIX model**, so the premium seen in the VIX model
    mostly isn't there in real prices.

  | Structure | Result |
  |---|---|
  | Short straddle | −₹67K per lot per year |
  | Iron condor (1/2 SD) | lost every year, −₹48K per lot per year |
  | Iron fly | −₹1L per lot per year |
  | Short strangle (1.5 SD) | +₹15K per lot per year on ₹1.77L margin (≈ 8 %/yr, t 0.8, 2023 negative) |
  | Long straddle | +₹39K per lot per year (t 1.2), but +10.2 %/week in 2023–May 2025 and +0.06 % since |

  Stops at 1× or 2× the credit didn't help any structure. **Nothing to deploy.**
- **Stocks 2024–26** (excess per trade):

  | Idea | Excess / trade | Note |
  |---|---|---|
  | 5-day reversal | −0.43 % (t −3.3) | reliably loses |
  | Momentum-leader dip | 0.0 % | |
  | RS-line high | 0.0 % | |
  | Bulk-deal buys | +1.1 to +1.4 % | n = 24–46; first half +5.5, second half −1.0 |
  | Pairs (distance method) | +0.06 % | 2026 −1.05 |

  None replaces `gap_and_go`.

## 8. Small capital, fully invested (gap-and-go, Jan 2024 – Nov 2026)

Config: `studies/small_capital_config.json`. Summary: `studies/small_capital_report.py bt_small_gap`.
- Slots are equal shares of equity, bought in whole shares.
- The % stop and target are set from the actual fill.

| Setup | Return | Max DD | 2024 / 2025 / 2026 |
|---|---|---|---|
| ₹20K, 2 slots, 7 / 15 % | **+50 %** | **−21 %** | +27 / +11 / +6 |
| ₹20K, 2 slots, 10 / 20 % | +6 % | −29 % | +8 / +16 / −15 |
| ₹20K, 2 slots, 10 / 25 % | +18 % | −28 % | +3 / +22 / −7 |
| ₹20K, 1 slot, original exit | +166 % | −38 % | 3 trades ≈ all of it |
| ₹50K, 2 slots, 10 / 25 % | +44 % | −31 % | +39 / +9 / −5 |
| ₹50K, 3 slots, 7 / 15 % | +26 % | −22 % | +11 / +10 / +3 |

- The 7 / 15 % exit was the steadiest; wider targets were hit by only 15–30 % of trades.
- Earnings variants mostly lost.
- Charges were 10–18 % of a ₹20K account over 3 years.

## Sources

- PEAD in India: [Theoretical Economics Letters 2018](https://www.scirp.org/journal/paperinformation?paperid=88060) (drift over 64 days, 2002–2017);
  [NSE-IGIDR working paper](https://nsearchives.nseindia.com/research/content/NSE-IGIDR-WP4-14-15.pdf) (18k announcements);
  [Brochet, Lee & Srinivasan 2017](https://www.stern.nyu.edu/sites/default/files/assets/documents/Brochet%20Lee%20Srinivasan%202017%20-%20The%20Role%20of%20Insider%20Trading%20in%20the%20Market%20Reaction%20to%20Earnings%20News.pdf);
  counter-evidence on 100 large firms: [Trends Economics and Management](https://journals.vut.cz/index.php/trends/article/view/541);
  practitioner: [TradingStudio PEAD India](https://blog.tradingstudio.finance/pead-india/) (beats drift, misses don't — why `earnings_drift` is long-only).
- Momentum in India: [NSE momentum whitepaper 2026](https://www.niftyindices.com/docs/default-source/indices/nifty200-momentum-30/momentum-strategy-whitepaper_2026.pdf);
  [BacktestIndia liquidity study](https://backtestindia.com/blog/momentum-factor-india-liquidity-premium-scaled-turnover);
  [BacktestIndia 18-year backtest](https://backtestindia.com/blog/momentum-investing-india-backtest).
- NSE data: board-meeting calendar `api/event-calendar`, announcements `api/corporate-announcements`
  ([endpoint notes](https://dev.to/datadaemon/is-there-an-nse-india-api-for-corporate-announcements-corporate-actions-and-bulk-deals-json-2d48)).

## 9. Intraday NIFTY option buying, 3 years, realistic option prices (Nov 2026)

- **Run:** `python -m papertrade --config studies/fno_intraday_config.json backtest --start 2023-12-01
  --end 2026-11-20 --label bt_fno_3y_real_iv`
- **Data:** NIFTY spot is Kotak Neo 1-minute bars, 733 sessions.
- **Option prices** (`"option_pricing": "bhav_iv"`):
  - Each contract is priced with Black-Scholes at **its own implied volatility, from its real
    previous-session NSE bhavcopy close**.
  - Spot is taken at the minute of the trade.
  - The real expiry calendar is used.
  - Kotak Neo's ₹10 per order F&O brokerage is charged.
- **Model check** (`studies/option_model_check.py`):
  - Against real Kotak 1-minute option prices (74 contracts, 755 checks, Oct–Nov 2026), this model's
    median error was −1.9% (median absolute 6%, about 11 points).
  - The old VIX model priced options 17% too high.
  - Kotak keeps 1-minute history only for contracts still listed, so expired contracts can't be
    priced from real minute data.

| Strategy | Trades | Win % | PF | Return | Max DD | 2024 / 2025 / 2026 net ₹ |
|---|---|---|---|---|---|---|
| opt_orb | 582 | 36 | 0.99 | −1.7% | −28% | −0.3K / +24K / −29K |
| opt_orb_itm | 398 | 36 | 0.96 | −8.5% | −17% | −13K / +21K / −23K |
| opt_macd_trend_itm | 396 | 37 | 0.90 | −18% | −27% | −36K / +2K / −8K |
| opt_nr7_trend_itm | 803 | 34 | 0.81 | −60% | −62% | −76K / −20K / −29K |
| opt_nr7_trend | 853 | 34 | 0.76 | −70% | −71% | −80K / −32K / −28K |

(₹2L account each, 1-2 lots.)

- **No intraday option-buying strategy made money over 3 years.**
- `opt_orb`:
  - It was about breakeven: +₹21K gross, then −₹25K in charges.
  - Without its best 3 trades it lost ₹23K.
  - Its only good year was 2025.
  - The "+12.9% in 60 days" from section 5 was a lucky window.
- The NR7-trend signals lost heavily in every year.

### 9b. Deep ITM option buying, 1 year (21 Nov 2025 – 20 Nov 2026)

`studies/fno_deep_itm_config.json`, run `bt_fno_1y_deep_itm`. Same ORB / MACD-trend / NR7 signals, 6 and 10 strikes
(300 / 500 pts) ITM, 1 lot (65), 2 % risk per trade, 3-pt spread, bhav_iv pricing, kotak_neo charges, ₹2L each.

| Strategy | Trades | Win % | PF | Net ₹ | Ex best 3 ₹ | Same window ATM / 2-ITM PF |
|---|---|---|---|---|---|---|
| macd 10 ITM | 171 | 39 | 0.99 | −1.2K | −22.6K | 1.02 (2-ITM) |
| macd 6 ITM | 179 | 39 | 0.97 | −6.0K | −26.7K | |
| orb 10 ITM | 131 | 31 | 0.67 | −77.9K | −98.8K | 0.85 ATM / 0.78 2-ITM |
| orb 6 ITM | 141 | 30 | 0.62 | −92.3K | −111.5K | |
| nr7 10 ITM | 269 | 29 | 0.62 | −126.3K | −142.7K | 0.64 ATM / 0.69 2-ITM |
| nr7 6 ITM | 370 | 31 | 0.67 | −130.1K | −146.1K | |

Deep ITM did not help: the profit factor was the same or worse than ATM in the same year, because the signals
themselves have no edge (win rate about 30 % against a 2R target needs about 34 %). Losses are bigger in rupees because
a deep ITM lot moves about 0.8–0.9 of NIFTY. NR7 10-ITM and ORB stopped trading in Oct–Nov 2026: equity fell below what
1 lot needs under the 40 % premium cap.

### 10. Daily NR7 breakout on NIFTY (the TradingView "Master NR7" script)

Rules as the script draws them: NR7 = narrowest range of 7 days, 5-day cooldown; buy a break of
the NR7 high or sell a break of its low within 4 days, stop at the other side, target 2R
(fixed level), max 10 days. Scripts: `studies/nr7_daily_study.py` (2007+, daily bars, features,
FII participant OI cached in `cache/nse/participant/`), `studies/nr7_minute_replay.py`
(Kotak 1-minute, Nov 2023 – Nov 2026, exact order of stop/target, gaps priced, 3 pts cost).

| Test (1-minute exact, 2023-11 .. 2026-11) | Trades | Win % | Avg R | PF |
|---|---|---|---|---|
| NR7, 2R target | 75 | 35 | −0.23 | 0.72 |
| NR7, 1R / 1.5R / 3R | 75 | 44 / 41 / 32 | −0.31 / −0.22 / −0.05 | 0.52 / 0.70 / 0.94 |
| Same rule on **every** day | 728 | 43 | +0.01 | 1.02 |
| Same rule on narrow non-NR7 days | 152 | 48 | +0.16 | 1.24 |

- NR7 does not precede bigger moves: |5-day move| after NR7 is 1.34 ATR vs 1.41 ATR after any
  day (2007–2026).
- Daily-bar scoring looked good (PF 1.56, 2007–2026), but the same scoring gave PF 1.42 on every
  day. It is optimistic: gaps through the stop are capped at −1R and gap entries book a full
  2R. Don't trust daily-bar breakout backtests here.
- Features (trend vs EMAs, VIX, inside bar, range/ATR, PCR, FII/client/pro index-futures
  positioning): none keeps the same sign in-sample and out-of-sample. The only hint: NR7 trades
  **against** the FII 5-day futures change did better (−0.89 vs +0.10R in 2023–25, −0.41 vs
  +0.47R in 2026), but n is 7–27 per bucket and it fails on ordinary days, so it's noise until
  proven otherwise.
- The user's examples:
  - 18 Sep (the NR7; 17 Sep's range was 170 pts) broke up and was stopped.
  - 7 Oct broke down and hit 2R on 8 Oct.
  - 27 Oct broke **down** on 28 Oct first and was stopped, so the 29 Oct rally only paid a
    trader who ignored the script's first trigger.
- Verdict: no edge on NIFTY; not a paper strategy.
- Flows and volume (`studies/nr7_flows.py`, 24 Nov 2026):
  - Data: FPI equity cash flow from NSDL (2015+), FII index/NIFTY futures and index options buy-sell
    value from NSE `fii_stats` (Nov 2023+), NIFTY futures volume from the bhavcopy. DII cash
    history has no archive (NSE's API serves only the latest day), so it is untested.
  - Breakouts that agree with the flow: every filter flips sign between 2023–25 and 2026, on every
    day and on NR7. E.g. NR7 with FPI cash: −0.74R (n=25) in 2023–25, +0.59R (n=15) in 2026.
    Futures volume over 1.2× its 20-day average didn't help either.
  - On its own, no flow calls the next session: hit rates 49–53 % (FPI cash 51.0 % over 2,459 days
    to 2024, 52.7 % in 2025+).
  - Verdict unchanged: FII/FPI flows and volume don't rescue NR7.

### 11. Day-1 ideas: ranking, earnings in the same slots, NIFTY trend filter (25 Nov 2026)

Configs: `studies/ideas_config.json` (₹20K / ₹50K, 2 slots, 7 / 15 %) and `studies/ideas_wide_config.json`
(25 slots, so every signal is taken). Reports: `studies/ideas_report.py bt_ideas` and
`studies/ideas_wide_report.py bt_ideas_wide`. Jan 2024 – Nov 2026. Returns are per trade, after charges.

**Every signal, no slot limit:**

| Signal | Trades | Avg / trade | 2024 / 2025 / 2026 |
|---|---|---|---|
| gap-and-go | 305 | **+1.10 %** | +0.92 / +1.47 / +0.84 |
| earnings ≥ 8 %, ≥ 2× vol | 362 | +0.76 % | +1.60 / +0.48 / +0.29 (fading) |

**2-slot accounts (return over the period):**

| Idea | ₹20K | ₹50K | Verdict |
|---|---|---|---|
| base (live rules) | +50 % | +25 % | – |
| rank by gap size | +59 % | +34 % | noise: the gain comes from 17 crowded days |
| rank by close strength | +58 % | +31 % | noise, as above |
| add earnings to the same slots | **−36 %** | **−30 %** | reject: earnings trades push out better gap trades |
| skip buys while NIFTY < SMA200 | +52 % (DD −18) | **+42 %** (DD −21) | best candidate, see below |
| skip buys while NIFTY < SMA50 | +40 % | +29 % | reject: flips sign by year |
| earnings + SMA200 | −23 % | −11 % | reject |

- **Slot luck dominates 2-slot results.** In the earnings variant the gap trades that still
  got a slot averaged −0.02 % instead of +1.70 %. Which trades get a slot matters more than the rule.
- **Ranking:** on the 17 days with ≥ 3 signals, the top 2 by volume (the current default) made
  −0.37 % against +1.27 % for the rest. By gap the top 2 made +0.91 % against +0.09 %. Terciles
  disagree with both. With 34 trades per side this is noise, so keep the default.
- **Earnings:** these make money on their own, but less per trade than gaps and fading. They
  belong in their own account, if anywhere, and never in shared small-account slots.
- **SMA200:** gap trades with NIFTY above SMA200 averaged +1.36 % against +0.60 % below, and both
  are positive. 2024 never closed below SMA200, so this rests on 2025–26 (106 trades below).
  This is worth a parallel paper account next month (`gap_50k_x2_s7t15` + `"regime_sma": 200`),
  not a replacement.
- Not tested: a 15-minute grace before swing stops. Backtests give swing names daily bars only,
  so the first 15 minutes can't be replayed, and NR7 / inside-candle have no edge to protect anyway.

### 12. Puts-only intraday NIFTY options (25 Nov 2026)

`studies/fno_puts_config.json`, run `bt_fno_puts`: same 3 years, pricing and charges as §9, plus `"only_side": "SHORT"`
(put signals only). Picked because the §9 trades split by direction showed ORB / MACD-trend shorts positive in both
halves (+0.16 / +0.12 R) and longs negative. That's a choice made after looking at the data, so treat it as a hypothesis.

| Strategy | Trades | Win % | PF | Net ₹ | Ex best 3 | Max DD | 2024 / 2025 / 2026 net ₹ |
|---|---|---|---|---|---|---|---|
| **opt_macd_trend_itm_puts** | 215 | 44 | **1.34** | **+69K (+35 %)** | +52K | −10 % | +16.5K / +25.2K / +25.4K |
| opt_orb_puts | 324 | 39 | 1.18 | +62K (+31 %) | +26K | −13 % | +11.4K / +47.0K / −0.6K |
| opt_orb_itm_puts | 260 | 39 | 1.14 | +41K (+20 %) | +21K | −13 % | +2.4K / +58.5K / −22.3K |
| (both sides) opt_macd_trend_itm | 404 | 38 | 0.92 | −31K | −45K | −24 % | −37.3K / +9.8K / −8.4K |

- MACD-trend puts is the only one positive in every year and still positive without its best 3 trades. It went into
  `config.json` as `opt_macd_trend_itm_puts` from 26 Nov, at the user's request.
- The ORB puts variants rely on 2025 and lost or were flat in 2026: not added.
- Why puts may work: NIFTY falls faster than it rises intraday, and the model already prices each put at its own
  (skewed) IV. It may still be luck in a 3-year window with no long bear market.

### 13. Risk review: survivorship, slot count, fills (25 Nov 2026)

**Survivorship** (`studies/survivorship_check.py`): every NSE EQ stock from the daily bhavcopies (Oct 2023 – Nov 2026,
3,201 symbols, cached in `cache/nse/eq/`). Same gap rules, 7 / 15 % exit, every signal taken, after charges:

| Universe | Trades | Avg / trade | t |
|---|---|---|---|
| today's Nifty 500 (what every backtest so far used) | 306 | +0.84 % | 1.4 |
| not in today's Nifty 500 | 505 | −0.70 % | −1.4 |
| **top 500 by 120-day turnover on the signal day (point-in-time, no look-ahead)** | 368 | **+0.09 %** | 0.2 |
| all liquid NSE EQ | 811 | −0.12 % | −0.3 |

With the research's original exit (20 days, no stop), excess over the equal-weight market is +0.62 % on today's
members and **−0.45 % (t −0.6) point-in-time** (2024 −2.5, 2025 +1.5, 2026 −0.1).

- **Gap-and-go's edge was survivorship bias.** Stocks that gapped up and kept rising were later promoted into the
  Nifty 500, and the backtest only saw today's members, so it picked the winners in hindsight.
- Turnover rank is a proxy for index membership (which is by market cap), so this is not exact. It is still
  enough to say there is no evidence of an edge.
- Every equity result in §1–§11 used today's Nifty 500 and carries the same bias: earnings drift, chart
  patterns, the small-capital and SMA200 studies. Options results (NIFTY index) are not affected.

**Slot count, SMA200, drawdown brake, fills** (`studies/risk_config.json`, `risk_slip25_config.json`, report
`studies/risk_report.py bt_risk bt_risk_slip25`). ₹50K, 7 / 15 %, Jan 2024 – Nov 2026, still on today's Nifty 500
(so optimistic). P(DD < −30 %) is from a 3-month block bootstrap over 3 years.

| Slots | 5 bps: return / max DD / P(DD<−30 %) | + SMA200 | 25 bps: return / P(DD<−30 %) | + SMA200 |
|---|---|---|---|---|
| 2 (live) | +25 % / −21 % / 33 % | +42 % / −21 % / 7 % | −13 % / 81 % | +19 % / 19 % |
| 3 | +26 % / −22 % / 30 % | +10 % / −21 % / 15 % | −9 % / 67 % | −2 % / 36 % |
| 4 | +27 % / −20 % / 17 % | +16 % / −16 % / 2 % | −12 % / 53 % | −2 % / 8 % |
| 5 | +19 % / −18 % / 10 % | +5 % / −16 % / 2 % | −11 % / 40 % | −5 % / 5 % |

- 2 slots means about 3.5 % of the account at risk per trade before gaps (worst trade −12 %, so −6 % of the account).
  It had a 1-in-3 chance of a 30 % drawdown even with the biased edge.
- SMA200 cut drawdown odds at every slot count, but raised return only at 2 slots. That is path luck, not a better
  rule. It is a risk control, not a return source.
- The drawdown brake (`dd_cut_pct`: half size while > 15 % below peak) didn't help anywhere. The code stays,
  opt-in and off.
- At 25 bps a side (plausible for a mid-cap that gapped 3 % at 09:15), every variant without SMA200 lost money.
  Paper can't measure this: it fills at the bar open. Only real quotes or real orders can.

### 14. MCX feasibility (25 Nov 2026)

- **Data:**
  - Kotak Neo gives live MCX quotes (`mcx_fo`), but **no MCX history**: minute bars return "not supported for this
    exchange" and daily bars return empty.
  - The scrip master lists the small contracts: GOLDPETAL (1 g), GOLDGUINEA (8 g), GOLDTEN (10 g), SILVERMIC (1 kg),
    CRUDEOILM (10 bbl), NATGASMINI (250 mmBtu), and zinc, lead and aluminium minis.
  - History here is the international future × USDINR from Yahoo (`studies/mcx_trend.py`, 2006–2026).
- **Trend following** (12-month TSMOM, EMA 50/200, Donchian 55/20, blend), vol-targeted at 15 % per market, after
  costs and rolls:

  | Version | CAGR | Sharpe | Max DD | Sharpe 2006–16 / 2017–26 / last 3 y |
  |---|---|---|---|---|
  | long/short, blend, 5 markets | +1.3 % | 0.18 | −39 % | 0.18 / 0.17 / 1.02 |
  | long-only, blend | +4.3 % | 0.54 | −20 % | 0.41 / 0.68 / 1.22 |
  | long-only, EMA 50/200 | +6.4 % | 0.62 | −19 % | 0.52 / 0.75 / 1.43 |
  | buy and hold gold, unlevered | +14.1 % | 0.77 | −33 % | |

  - The short side lost money.
  - Long-only only made money because gold and silver rose, with the INR's fall adding to that. It did worse than
    simply holding gold.
  - Crude, natural gas and copper had no trend edge in INR after costs. Natural gas lost under every rule.
  - The strong last 3 years are the 2024–26 gold and silver rally, so they say nothing about a trend edge.
- **Gold as a diversifier:**
  - Monthly correlation with NIFTY was −0.09, 2007–2026.
  - NIFTY alone made 8.8 %/yr with a −55 % max DD. Mixing in gold, rebalanced monthly:

    | Gold share | Return | Max DD |
    |---|---|---|
    | 20 % | 10.5 %/yr | −44 % |
    | 30 % | 11.2 %/yr | −38 % |
    | 50 % | 12.3 %/yr | −27 % |

  - Gold rose in 5 of NIFTY's 8 worst months, including March 2020 and 2008.
  - Gold's 2007–26 run flatters these figures.
- **Verdict:**
  - MCX trading has no tested edge.
  - Intraday MCX can't be tested at all without history.
  - The one thing commodities clearly offer this account is gold as a hedge. A gold ETF on NSE (e.g. GOLDBEES) does
    that without leverage, rolls or evening sessions.

### 15. Swing NIFTY options, ITM and deep ITM, real NSE closes (25 Nov 2026)

`studies/swing_itm.py`:
- **Data:** NSE F&O bhavcopy closes, Jan 2023 – Nov 2026. Real prices, no model.
- **Contracts:** monthly contracts, rolled at 5 days to expiry.
- **Signals:** taken on the previous close and traded at today's close.
- **Costs:** options 3 pts a side, futures 1 pt, plus kotak_neo charges.
- **Sizing:** ₹ figures are for 1 lot of 65.
- **Why ITM:** Varsity Module 5 ch. 22 recommends ITM for moves expected over days to weeks, and says deep ITM
  "is as good as the underlying".
- **Benchmarks:** every rule is also run on rolled futures, which isolates the signal from the option drag.

| Rule | Futures PF / net ₹ | 100 ITM | 300 ITM | 500 ITM | Best 500 ITM without its top 3 trades |
|---|---|---|---|---|---|
| always long | 1.06 / +53K | 0.91 / −62K | 0.91 / −65K | 0.94 / −47K | −337K |
| long while above SMA200 | 1.09 / +60K | 0.84 / −79K | 0.86 / −77K | 0.90 / −57K | −252K |
| EMA 20/50, long and short | 1.15 / +142K | 0.96 / −25K | 1.00 / −2K | 1.04 / +31K | −254K |
| EMA 20/50, puts only | 1.08 / +35K | 1.01 / +4K | 1.05 / +16K | 1.08 / +27K | −219K |
| Donchian 20/10 | 0.72 / −334K | 0.61 / −336K | 0.62 / −381K | 0.62 / −427K | −661K |
| RSI(2) < 10 dip, above SMA200 | 0.60 / −106K | 0.45 / −113K | 0.46 / −130K | 0.49 / −130K | −189K |

- **Deep ITM behaves like futures minus time value.** That is about 30 pts a month at 500 ITM; 1 ITM is worse.
  So an option can only make money if the signal works on futures, and none of these does reliably:
  - Every rule is negative once its 3 best trades are removed.
  - EMA 20/50, the best on futures, lost in 2025 and 2026.
- A bought option caps the loss at the premium, which is the one real advantage. But max drawdowns per lot
  (₹1–6 lakh) still exceeded the premium many times over, because the losses come one roll after another.
- Futures here earn no interest on margin. Rolling futures always long gave up about 7 %/yr in carry against the
  spot index, which is why "always long" futures made far less than NIFTY itself.
- **Verdict: no swing ITM / deep ITM rule to trade.**

### 15b. Intraday puts-only at deeper strikes (25 Nov 2026)

`studies/fno_puts_deep_config.json`, run `bt_fno_puts_deep`:
- Same 3 years, bhav_iv pricing and kotak_neo charges as §12.
- 6 and 10 strikes ITM use the §9b settings: 1 lot, 2 % risk, 3-pt spread.

The question was whether the puts-only result holds up when the strike changes.

| Strategy | Trades | PF | Net ₹ | Without top 3 | Max DD | Before / after Jun 2025 | 2024 / 2025 / 2026 |
|---|---|---|---|---|---|---|---|
| MACD puts, 2 ITM (live paper) | 215 | 1.34 | +69K | +52K | −10 % | +10K / +59K | +16.5K / +25.2K / +25.4K |
| MACD puts, 6 ITM | 249 | 1.14 | +42K | +18K | −15 % | +12K / +30K | +32.4K / +9.7K / −2.3K |
| MACD puts, 10 ITM | 241 | 1.11 | +36K | +10K | −20 % | +10K / +26K | +35.8K / −12.2K / +9.8K |
| ORB puts, 6 ITM | 332 | 0.99 | −4K | −32K | −31 % | +23K / −28K | |
| ORB puts, 10 ITM | 321 | 1.01 | +7K | −21K | −29 % | +38K / −31K | |

- MACD puts stays profitable at every strike, in both halves, and without its best 3 trades. It is weaker deeper ITM:
  more premium at risk per point and wider spreads. That is a robustness pass, not an independent test, because it
  uses the same signals over the same 3 years.
- ORB puts doesn't hold up. It is dropped for good.
- 2 ITM, as now in paper, stays the choice.

### 16. Other markets / GIFT NIFTY as predictors (25 Nov 2026)

`studies/global_cues.py`:
- **Data:** Yahoo daily, 2008–2026.
- **Why no GIFT NIFTY:** it has no free history, and what it shows by 09:00 is where NIFTY will open. So its
  information is the opening gap, which is known at 09:15.
- **Cues tested:** the gap; the last US session (S&P, Nasdaq, US VIX change, crude); USD/INR; India VIX at the
  previous close.
- **Left out:** Asian indices close during NSE hours, so using them would be look-ahead.

| Cue | Predicts the gap | Predicts NIFTY open → close, 2008–17 / 2018–26 | Predicts the day's range, 2008–17 / 2018–26 |
|---|---|---|---|
| S&P 500 last session | **0.46** | 0.07 / −0.03 | 0.29 / 0.15 |
| US VIX change | −0.39 | −0.09 / +0.03 | 0.26 / 0.22 |
| opening gap | – | 0.02 / −0.02 | −0.13 / 0.22 |
| India VIX | – | 0.02 / 0.02 | **0.70 / 0.51** |
| crude, USD/INR | 0.10 / −0.02 | ≈ 0 | 0.16 / 0.12 |

(Figures are rank correlations.)

- **Direction:** nothing predicts NIFTY's direction after the open. Every correlation is below 0.1 and flips sign
  between the two periods. The US effect is real but already in the opening price. US VIX up → NIFTY intraday was
  −15.7 bps (t −3.8) in 2008–17 and −1.5 bps in 2018–26: gone.
- **Size of the move:** cues predict how big the day will be, mainly India VIX. But option prices already charge
  for that. NIFTY's open → close move averaged 0.68–0.80 × the India VIX daily move under every cue (big gap,
  big US move, US VIX up, a wide previous day). None pushed realised moves above what options price in, so cues
  don't turn option buying positive.
- **NIFTY's intraday drift is negative over the long run** (open → close −4.9 / −7.6 / −2.9 bps in 2008–17 / 2018–22
  / 2023–26; all the gain is overnight). But on the tradeable 09:45 → 15:14 window it was −0.5 bps (t −0.2) in
  2023–26. So it isn't a strong explanation for the puts result.
- **As filters on the 3-year option trades** (10 filters × 10 strategies):
  - Nothing turned a losing strategy into a winner.
  - For MACD puts, "US VIX rose overnight" (PF 1.65 / 1.38 / 1.39 at 2 / 6 / 10 ITM, both halves) and "|gap| > 0.3 %"
    (1.47 / 1.34 / 1.34) looked consistent.
  - But they are the best 2 of 100 splits, and the index-level US-VIX effect disappeared after 2017. So they are
    treated as luck, not used.

### 17. Stock events on a point-in-time universe, with a 2019–23 out-of-sample test (25 Nov 2026)

`studies/pit_events.py` (`--oos` for 2019–23):
- **Universe:** top 500 NSE EQ by 120-day turnover on each signal day, from NSE bhavcopies. The pre-2024 files
  need split detection: their PREVCLOSE isn't adjusted.
- **Exit:** 20 sessions, no stop.
- **Excess:** measured against that equal-weight universe.
- **Charges:** included.
- **Out-of-sample:** no rule was tuned on 2019–23. Results dates are missing for Apr–Dec 2022 in NSE's calendar.

| Signal | 2024–26: trades / excess / t | 2019–23: trades / excess / t | 2019–23 by year |
|---|---|---|---|
| **earnings ≥ 8 %, ≥ 2× vol** (live `earnings_drift` rule) | 404 / **+1.66 %** / 2.9 | 377 / +0.46 % / 0.7 | −0.4 / +0.4 / −0.3 / +2.4 / +1.2 |
| earnings ≥ 5 % | 785 / +0.73 % / 2.0 | 709 / +0.63 % / 1.5 | +1.2 / +0.5 / −0.2 / +1.5 / +1.3 |
| earnings ≥ 10 % | 255 / +1.95 % / 2.5 | 235 / +0.24 % / 0.3 | |
| gap-and-go (live rule) | 366 / −0.69 % / −1.0 | 419 / **−2.90 %** / **−4.7** | negative every year |
| gap minus NIFTY gap ≥ 3 % | 283 / −0.72 % | 351 / −2.80 % / −4.1 | |
| gap on a flat NIFTY open | 192 / +0.19 % | 153 / −1.45 % | |

- **Gap-and-go is finished.** Point-in-time, it lagged the market in both periods: t −4.7 in 2019–23. Gap-ups
  underperform afterwards.
  - The mirror image, shorting gap-ups against NIFTY, is the only new lead.
  - It needs stock futures, so only F&O names. It was weaker in 2024–26 (t −1.0). Not tested as a trade yet.
- **Earnings drift is the one stock signal positive in both periods.** About +1.1 % excess per trade over 781
  trades, t ≈ 2.5, matching the published PEAD work. But the out-of-sample half alone is weak: t 0.7 at 8 %,
  1.5 at 5 %, and the 8 % rule is negative without its best 5 trades.
- **As a portfolio** (equal slots, 20-session hold, biggest reaction first, real ₹15 DP charges):

  | Period | CAGR | Max DD | Equal-weight universe |
  |---|---|---|---|
  | 2019–23, ₹50K, 10 slots | 12.5 % | −21 % | about 21 %/yr |
  | 2024–26, ₹50K, 15 slots | 10.1 % | −16 % | NIFTY 6.1 %/yr |

  - It beat NIFTY in 2024–26, but not owning the whole market in the 2020–23 bull run.
  - Fewer slots were worse: 4 slots had a −36 % DD. One trade lost −49.5 % in 20 sessions with no stop.
- `earnings_drift` is already in the paper month (₹10L, ATR stop, ≤ 8 positions). Forward paper is point-in-time,
  so that account is the live test of the best stock candidate.

### 18. Shorting gap-ups (25 Nov 2026)

`studies/gap_shorts.py`:
- **Signal:** the live gap rule; the short is entered at the next session's open.
- **Universe:** point-in-time top 200 by turnover (≈ the F&O list) or top 500.
- **Costs:** kotak_neo FUT / MIS charges plus 10 bps a side. Borrow and basis are ignored.
- **The real test is 2015–18.** No study here had looked at those years before (old bhavcopies, split-detected).

Top 200 (results per trade; + means the short made money):

| Period | Trades | Intraday (open → close, MIS) | Swing 5 days | 5 days, NIFTY-hedged | 20 days, hedged |
|---|---|---|---|---|---|
| 2015–18 (untouched) | 75 | +0.72 % (t 2.0) | +1.63 % (t 2.4) | +1.58 % (t 2.6) | +1.99 % (t 1.6) |
| 2019–23 | 185 | +0.19 % (t 0.5) | +1.18 % (t 2.0) | +1.35 % (t 2.5) | +2.02 % (t 2.7) |
| 2024–26 | 156 | +0.49 % (t 1.2) | −0.25 % | −0.47 % | −0.75 % |

- **Swing shorts worked for eight years and stopped in 2024–26**, the period that matters most. Worst single
  20-day short: −60 %. On top of that:
  - Stock futures now need about ₹3–4 lakh margin a position (₹15 lakh minimum contract since Nov 2024).
  - That rules them out at ₹50K, and the recent data doesn't support them anyway. **Not deployable.**
- **Intraday short the next morning is positive in all three periods.** Pooled it is ≈ +0.4 % a trade (t ≈ 1.7) over
  416 trades, and top 500 gives +0.64 / +0.20 / +0.07 %. That is small, not significant, and shrinking. It is
  feasible at ₹50K (MIS), but it has had no stop test and no minute-bar replay (the open fill is the open print).
  Paper candidate at most.

## 19. Hedged swing NIFTY options: deep ITM long + short OTM (27 Nov 2026, user: "hedge and go for deep ITM")

`studies/swing_spread.py`, real bhavcopy closes 2023-01 .. 2026-11, same signals / monthly contract / roll as §15,
Rs per 1 lot of 65 after costs. Long leg 500 or 1000 pts ITM, short leg 100/300/500 pts OTM, same expiry.

- The hedge cuts risk, not adds edge: max drawdown falls about 3x vs the naked deep ITM leg on every rule, and the
  biggest winners stop mattering (ex-best-3 goes from about -Rs 2L to around zero).
- Best: `ema20_50 | 1000 ITM - 100 OTM`, PF 1.28, +Rs 1.08L, max DD -Rs 73K, ex-best-3 +Rs 23K; but IS (2023-24)
  +Rs 96K vs OOS (2025-26) +Rs 12K. `above_sma200 | 1000 - 100`: PF 1.25, IS +45K, OOS +16K, ex-best-3 -2K.
- Donchian20 and RSI2 dip lose with or without the hedge. 2026 is negative for nearly every long variant.
- Verdict: weak positive, mostly NIFTY's drift in 2023-24. Not strong enough to trade; at most a TEST paper account.
