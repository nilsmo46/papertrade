# Project log: what was built, tested and concluded (to 24 Nov 2026)

This is the running record. Detailed numbers are in [RESEARCH.md](RESEARCH.md), and how to run
things is in [README.md](README.md). **Everything here is paper and research only: no real
orders are ever placed.**

## 1. Goal and constraints

- **Original goal:** a local paper-trading system for NSE stocks and NIFTY options. Run a set of
  strategies for a 1-month forward test, then go live only with what survives.
- **Later goal (user):** grow ₹20–50K, fully invested, with % stops and targets. The ₹20K → ₹2L in
  6 months target was examined and judged unrealistic (§6).
- **Constraints:**
  - Kite credentials live only in `kite.env` or env vars; the session is in `.kite_session.json`
    (chmod 600). Both are gitignored.
  - No real orders.
  - Don't change `config.json` during the paper month without asking.
  - Confirm before outward or hard-to-undo steps, e.g. loading the LaunchAgent.

## 2. What was built (timeline)

| Stage | Built | Files |
|---|---|---|
| 1 | Paper engine: Kite + Yahoo data, local paper broker (stop/target/OCO, Zerodha charges, slippage), per-strategy accounts, ledger, report, dashboard, macOS LaunchAgent (not loaded) | `engine.py`, `broker.py`, `data.py`, `kite.py`, `charges.py`, `report.py`, `dashboard.py`, `com.nilesh.papertrade.plist` |
| 2 | Strategies: NR7 / inside-candle swing, NR7 position, 15m ORB (+ narrow), NIFTY options buyer (ORB, NR7 trend, ITM variants) | `strategies.py`, `signals.py`, `OPTIONS_PLAN.md` |
| 3 | Backtest through the same engine; 6-month run | `backtest.py`, `ledger/backtests/bt_6m_yahoo` |
| 4 | Research harness: ~20 daily signals × ~12 exits on the Nifty 500, matched benchmark, random control, IS/OOS split, regimes | `research.py` |
| 5 | NSE public data: results calendar, corporate announcements, bulk deals | `news.py`, `cache/nse/` |
| 6 | Event strategies in the engine (`event_momentum`: gap, earnings, news), at-open orders, pre-market hook, per-strategy limits, slot sizing with % stop/target re-based at the fill | `strategies.py`, `broker.py`, `engine.py`, `core.py` |
| 7 | Intraday signals: MACD trend, RSI pullback (options) | `signals.py` |
| 8 | Small-capital study: ₹20K / ₹50K, 1–3 slots, 7 exit variants (70 strategies) | `studies/small_capital_config.json`, `studies/small_capital_report.py` |
| 9 | Chart patterns: W, M, triangles, H&S at two scales, long and short | `research.py` (`_chart_patterns`) |
| 10 | Index & F&O research: 19 years of NIFTY/BANKNIFTY/VIX timing, VIX-model option premium, **real NSE option prices** from F&O bhavcopies (2023–26) | `fno_research.py`, `cache/nse/fo/` |
| 11 | More stock ideas: reversal, momentum-leader dips, RS-line leadership, bulk-deal buys, pairs | `research.py` |

Tests: `tests/` has 47 offline tests, all passing (`.venv/bin/python -m unittest discover -s papertrade/tests -t .`).

## 3. Every test that was run

| Run | Command / output | Universe & period |
|---|---|---|
| 6-month engine backtest | `backtest` → `ledger/backtests/bt_6m_yahoo` | Nifty 50/500 + NIFTY options (modelled premiums), May–Nov 2026 |
| Signal × exit research | `research` → `ledger/research/2023-12-06_2026-11-20` | Nifty 500 liquid (≥ ₹10 Cr/day, price ≥ 50), Dec 2023–Nov 2026 |
| Event strategies, ₹10L | → `bt_events_3y` | Nifty 500, Jan 2024–Nov 2026 |
| MACD options | → `bt_opt_macd` | NIFTY options, Aug–Nov 2026 |
| Fixed % stop/target grid | research `pct_s{5,7,10}_t{15,20,25}_h60` | same as research |
| Small capital, fully invested | → `bt_small_gap`, `bt_small_earn` | Nifty 500, Jan 2024–Nov 2026 |
| Chart patterns | `research --tag patterns` → `…_patterns` | same as research |
| More stock ideas + pairs | `research --tag more` → `…_more` | same as research |
| Index timing + option premium | `fno-research` → `ledger/research/fno_2008-03-03_2026-11-20` | NIFTY/BANKNIFTY/VIX 2008–2026; real NIFTY weekly options 2023–2026 (200 expiries) |
| 10× odds | Monte Carlo resampling of backtest trades (20,000 six-month paths) | gap-and-go and options ORB trades |

Costs everywhere: Zerodha charges (`charges.py`, incl. new FUT rates) + slippage (5 bps cash;
0.5 pt per option leg). Delivery round trip is ≈ 0.34 %.

## 4. Results that matter

**Held up:**

| Strategy | Evidence |
|---|---|
| **Gap-and-go** (gap ≥ 3 %, ≥ 3× volume, strong close → buy next open) | +0.9 % per trade over the matched market, positive every year. Engine at ₹10L: +33.7 %, max DD −11.5 %, PF 1.44 over 2024–26 |
| Options ORB (intraday NIFTY) | +12.9 % in 60 days on modelled premiums, but 3 trades = 80 % of profit. **Unproven** |
| Index above SMA200 / turn of month | Halve drawdowns, lower return. Risk filters only |

**Did not hold up** (≈ random or worse after costs):
- RSI(2), RSI(14), MACD, EMA pullback, Bollinger squeeze, Donchian, 52-week high, NR7, inside
  bar, VCP, bull flag.
- Chart patterns (W, M, triangles, H&S). The large inverse H&S is a watch-list idea at most.
- Earnings drift (≈ breakeven), news reaction (lost on longer data), bulk deals (n too small,
  faded OOS).
- 5-day reversal, momentum-leader dips, RS-line, pairs, momentum rotation (lagged equal weight).
- Option selling at real prices: real ATM premium was 0.89× the VIX model, and straddles, iron
  condors and iron flies lost. Far strangle ≈ 8 %/yr on ₹1.8L margin.
- Option buying (long straddle): only worked in 2023–mid-2025.
- Tight trails and breakeven stops hurt; only a 5 ATR trail was reasonable.

**Small capital, gap-and-go fully invested (Jan 2024 – Nov 2026):**

| Setup | Return | Max DD | 2024 / 2025 / 2026 |
|---|---|---|---|
| **₹20K, 2 slots, 7 % stop / 15 % target** | **+50 %** | **−21 %** | +27 / +11 / +6 |
| ₹20K, 2 slots, 10 / 20 | +6 % | −29 % | +8 / +16 / −15 |
| ₹20K, 2 slots, 10 / 25 | +18 % | −28 % | +3 / +22 / −7 |
| ₹20K, 1 slot, original exit | +166 % | −38 % | 3 trades made almost all of it |
| ₹50K, 2 slots, 10 / 25 | +44 % | −31 % | +39 / +9 / −5 |

Full table: `.venv/bin/python papertrade/studies/small_capital_report.py bt_small_gap`.
Earnings variants mostly lost. Charges on ₹20K were 10–18 % of capital over 3 years.

## 5. Current paper configuration (`config.json`, frozen for the month)

Enabled:
- `nr7_swing`, `inside_candle_swing`, `nr7_swing_position`
- `orb_15m`, `orb_15m_narrow`
- `opt_orb`, `opt_nr7_trend`, `opt_orb_itm`, `opt_nr7_trend_itm`
- `gap_and_go`, `gap_and_go_trail`, `earnings_drift`

Disabled: `news_reaction`, `opt_macd_trend_itm`.

The small-capital strategies are **not** in it yet.

## 6. The ₹20K → ₹2L in 6 months question

That target is a 10×, ≈ 47 % a month. Monte Carlo on real backtest trades:
- Gap-and-go unlevered: 0 % chance.
- Gap-and-go with 4–5× MTF leverage: 2–4 %, with a 23–32 % chance of ending ≤ ₹10K.
- Options ORB at half the account per trade looked like 53 %, but without its 3 best trades
  and with realistic costs it was 1 %, with a 54 % chance of ending ≤ ₹10K.

Conclusion: not achievable without gambling the account. Realistic expectation if gap-and-go
holds up live: 15–30 %/yr.

## 7. Recommended next steps (awaiting the user's go-ahead)

1. Add two paper strategies **alongside** the current month (not changing it):
   - `gap_and_go` at ₹20K, 2 slots, 7 %/15 %. Optionally a 10 %/20 % twin on the same entries.
   - `opt_orb` at 1 lot with real Kite bid/ask.
2. Paper trade 2–3 months. Pass rules: profitable after real costs, max DD < 20 %, ORB still
   positive without its best 3 trades.
3. If it passes, go live small: 2–5 % account risk per trade, no leverage. Grow the capital by
   adding money.

Older open items:
- Kite login setup.
- LaunchAgent (built, not loaded).
- Write pass/fail criteria for the current month.

## 8. How to reproduce

```bash
.venv/bin/python -m papertrade research                         # daily signals x exits (~2 min)
.venv/bin/python -m papertrade research --only a,b --tag name   # subset into its own folder
.venv/bin/python -m papertrade fno-research                     # index timing + options (downloads bhavcopies once)
.venv/bin/python -m papertrade backtest ...                     # engine backtest (see README)
.venv/bin/python papertrade/studies/small_capital_report.py bt_small_gap
```

NSE data is cached under `cache/nse/`:

| Path | Contents |
|---|---|
| `events_*` | results calendar |
| `annall_*` | announcements |
| `bulk_*` | bulk deals |
| `fo/` | NIFTY F&O daily |

## 9. Research products (24 Nov 2026)

The research was packaged into sellable educational reports under the brand **Costed Edge**, in
`../products/`:
- a free primer, 9 paid PDF reports and a cost, position-size and edge-check spreadsheet
- the bundle (*Costed Edge Vault*) and store cover images
- a December–March sales plan

See `products/README.md` and `products/SALES_PLAN.md`. Nothing has been published.

**Blocking before launch:**
- Re-run with data ending at least 3 months before publication (SEBI education rule), then update the
  numbers in the text.
- Get a CA or lawyer to check the education-vs-advice position and GST.

## 10. Kotak Neo data feed (24 Nov 2026)

The user will use **Kotak Neo** (not Zerodha Kite). Scope: **paper trading only, with market data from Neo.**

- **Built:**
  - `neo.py` (`NeoData`, same interface as `KiteData`)
  - `HybridData` feed selection: Neo, then Kite, then Yahoo
  - `python -m papertrade neo-check`
  - `neo.env.example`
  - `tests/test_neo.py` (9 tests, fake SDK client)
- Neo market data needs only the consumer key. No TOTP or MPIN is stored, so no order access exists.
- **Charges:** `charges.py` has a `kotak_neo` rate card (F&O ₹10 per order). Kotak's equity brokerage
  and DP charge aren't confirmed yet, so they reuse the Zerodha values.
  - `config "broker"` defaults to `zerodha`. Switch it at the next paper month, not mid-month.
- **Not yet verified against the live API:**
  - the index token ("Nifty 50")
  - the scrip-master columns and expiry epoch
  - historical-data availability

  `neo-check` tests all of these once a key is in `neo.env`. Yahoo remains the fallback for any call
  that fails.

## 11. F&O backtest with realistic option prices (24 Nov 2026)

- **Backtest change:** `backtest.py` has `"option_pricing": "bhav_iv"` in the `backtest` config. It
  prices each option at its own implied vol from the real previous-session NSE close, and uses the
  real expiry calendar.
- **Model check:** `studies/option_model_check.py` checked the model against real Kotak 1-minute
  option prices. Median error was about −2%, against +17% for the old VIX model.
- **Result:** all 5 intraday option-buying strategies lost over Dec 2023 – Nov 2026 (RESEARCH.md §9).
  `opt_orb` was about breakeven (−1.7%) and lost without its 3 best trades.
- **Conclusion:** the "opt_orb paper test" from the next steps is downgraded. On 3 years of data it
  has no edge after charges.

## 12. Paper month starts 25 Nov 2026

- The user gave the go-ahead (24 Nov) for gap-and-go paper trading. Paper only: no orders reach Kotak.
- `config.json` gains `gap_50k_x2_s7t15` (₹50K, changed from ₹20K by the user before day 1; 2 slots, 7 % stop / 15 % target off the fill). Backtest 2024–26 at ₹50K: +25 %, max DD −21 %, 2026 −4 % (₹20K was +50 %; the share rounding differs).
  The other strategies stay as listed in §5. The engine had never run (no `state.json`), so this
  is day 1 of the month, not a mid-month change. Data feed: Kotak Neo (`neo.env`).
- Dry run of the 08:45 scan on scratch state: 0 setups from 23 Nov (24 Nov was an NSE holiday).
- Pass rules for gap-and-go after 2–3 months: profitable after charges, max DD < 20 %, and per-trade
  results not far below the backtest (+0.9 % over the market).
- Open: `broker` still `zerodha` for charges (Kotak CNC rates reuse Zerodha's anyway; only F&O differ).

## 13. Day 1 review and month rules (25 Nov 2026)

- Day 1: 16 closed trades, −₹9,413 net (options +₹19.9K, stock strategies −₹28.6K), BLUESTARCO
  carried overnight. `gap_50k_x2_s7t15` had no setups. One day is not evidence; nothing in
  `config.json` changed.
- **Neo data quirk:** 1m history for most F&O stocks ends at 15:14, so the 15:15 bar that
  triggers the MIS square-off never arrives. The engine now squares off MIS/OPT by the clock
  (`SQUAREOFF_GRACE_MIN` = 5 after 15:15) at the last mark, stamped 15:15. Day 1 prices were
  already right (the 15:14 close); only the stamp read 15:45. Takes effect on engine restart.
- **Shadow comparison** `studies/shadow_compare.py`: replays `config.json` from 25 Nov through the
  backtest on the Neo feed and matches trades. Day 1: 16/16 trades matched, cash entries 0 bps
  apart, all exits the same. The option model priced the same 4 trades at +₹12.7K against +₹19.9K
  real, so the model is conservative. Backtests now load 10 days of minute bars before `start`,
  because the options signals need 5 sessions of warmup (without it a month-start replay took no
  option trades).

**Month pass/fail rules (written on day 1, before results):**

1. Execution, every strategy: ≥ 90 % of trades matched in `shadow_compare`, cash entries within
   20 bps of the backtest on ≥ 90 % of matched trades, and no unexplained live-only trades.
   Failing this means the backtests can't be trusted for money, whatever the P&L.
2. `gap_50k_x2_s7t15`: judged after 2–3 months, not one (see §12). It needs about 15 trades before
   P&L means anything.
3. Strategies with no edge in research (NR7, inside candle, ORB, all options buyers): they are
   comparisons. A good month doesn't promote them; it takes a longer backtest that also passes.
4. Nothing moves to real money on a paper result alone.
- **Added to `config.json` on 25 Nov evening, at the user's request (paper, from 26 Nov):**
  `gap_50k_x2_s7t15_sma200` (RESEARCH.md §11) and `opt_macd_trend_itm_puts` (§12). Both run alongside the
  originals, which are unchanged, so day 1's results stay comparable.

## 14. Risk review (25 Nov 2026 evening, user: "review as a Wall Street trader, grow capital, don't blow up; plan MCX")

- **Headline:** gap-and-go's edge doesn't survive a point-in-time universe (RESEARCH.md §13). On NSE bhavcopies,
  top 500 by turnover on the signal day: +0.09 % per trade (7 / 15 %), −0.45 % excess (20-day exit), against
  +0.84 % on today's Nifty 500. Every equity backtest so far used today's members, so all of them are biased.
- 2 slots carried a 1-in-3 chance of a 30 % drawdown even on the biased numbers. At 25 bps fills, all variants
  without SMA200 lost money.
- MCX (RESEARCH.md §14): Neo has live MCX quotes but no history. Trend following on INR proxies had no edge beyond
  gold's drift. Gold is the useful piece, as a hedge.
- Code:
  - `studies/survivorship_check.py`, `risk_report.py` and `mcx_trend.py` added.
  - Broker: opt-in drawdown brake `dd_cut_pct` / `dd_size_mult`, off by default and unused (it didn't help).
  - 62 tests pass.
- **`config.json` unchanged.** The paper accounts keep running: forward paper is point-in-time by construction, so
  it is now the only clean test of gap-and-go. Expect results near zero, not +1 % a trade.
- Proposed, awaiting the user:
  1. Move all equity backtests to a point-in-time universe built from bhavcopies.
  2. Re-test earnings drift and the other "watch" ideas on it.
  3. Measure real opening spreads on gap stocks from Neo quotes.
  4. No real money on any strategy before (1)–(3).
- Same evening (user: "ITM / deep ITM NIFTY options, intraday or swing? check Varsity"), RESEARCH.md §15–15b:
  - Swing ITM / deep ITM on real bhavcopy closes: no rule works. Deep ITM ≈ futures minus about 30 pts a month,
    and no daily signal worked on futures.
  - Intraday MACD puts-only held up at 6 and 10 ITM (PF 1.14 / 1.11), weaker than 2 ITM. ORB puts failed.
  - `config.json` unchanged.
- Same evening (user: "follow other markets / GIFT NIFTY; end goal: a stock strategy that works, and NIFTY
  intraday options"):
  - RESEARCH.md §16: no global cue predicts NIFTY's direction after the open. India VIX predicts the range, but
    options already price it.
  - RESEARCH.md §17: point-in-time 2019–23 out-of-sample, gap-and-go t −4.7, so it is dead. Earnings drift is
    positive in both periods but weak out-of-sample.
  - Candidates: `earnings_drift` (stocks) and `opt_macd_trend_itm_puts` (options), both already in paper.
  - `survivorship_check.py` now reads pre-2024 bhavcopies (split-detected); the cache is
    `cache/nse/eq/` 2018-06 .. 2026-11.
- **Added to `config.json` (user, 25 Nov night; paper from 26 Nov):** `earn_50k_x10_d20`.
  - Rules: earnings ≥ 8 %, ≥ 2× volume; ₹50K in 10 equal slots; biggest reaction first; 20-session time exit;
    25 % disaster stop only.
  - Engine replay 2024–26 (`bt_earn50k`, today's Nifty 500 so optimistic): +23 %, 145 trades, all but one exited
    on time, about ₹5K a position.
- **Dashboard (rebuilt 25 Nov night, user: "simple enough for a kid, professional"):** no sidebar; tabs "Today's paper month" / "Past tests"; one row of buttons (Everything / Stocks / NIFTY options / ₹50K accounts); plain-language account cards (MAIN = research candidates, TEST = comparisons) with green / red P&L; details in tabs (Growth %, Open now, Closed trades, Engine log). Theme in `.streamlit/config.toml` (start streamlit from the project root). Earlier same-night version:
  - Sidebar "Book": the live month or any saved backtest.
  - Sidebar "Show": All / Stocks / Options / ₹50K accounts / pick strategies. Every panel filters to the choice.
  - Equity chart can show % return so ₹50K and ₹10L accounts compare.
  - Net P&L by month.
  - The log panel is live only.
- Gap shorts (RESEARCH.md §18):
  - Swing shorts were good 2015–23 but failed 2024–26, and need about ₹3–4 lakh futures margin per position, so
    they are not deployable.
  - Intraday short the morning after a gap-up was positive in all three periods, but small (≈ +0.4 %, t ≈ 1.7).
  - Proposed to the user as an optional paper account. That needs a SHORT/MIS option in `EventMomentum` (not
    built), so `config.json` is unchanged.
- **Added to `config.json` (user, 27 Nov; TEST account, paper from 27 Nov's close):** `opt_spread_swing`, the swing
  NIFTY debit spread from RESEARCH.md §19: EMA20/50 on daily closes, buy 1000 ITM / sell 100 OTM, monthly expiry,
  roll at <= 5 days, 1 lot, Rs 2L account. Trades once a day in the EOD close hook.
  - New: `strategies.OptionSpreadSwing`, `NRML` product (never squared off, OPT charges), short legs via
    `Broker.open(..., sign=-1)`, `HybridData.option_close` (last traded minute: deep ITM monthlies trade thinly).
  - Short-leg margin isn't tracked. 66 tests pass; live Neo dry run on 26 Nov priced the 24900/25900 CE spread at
    a Rs 706 debit.
