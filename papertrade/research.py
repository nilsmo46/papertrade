"""Strategy research on Nifty 500 daily bars: many entry signals x many exits,
judged per trade, after costs, against the equal-weight universe, with an
in-sample / out-of-sample split. Fast and approximate on purpose. Survivors go
on to the real engine backtest (backtest.py) before any paper money.

    python -m papertrade research                        # ~3 years, split 2025-06-01
    python -m papertrade research --start 2023-01-01 --split 2025-06-01

Rules that keep it honest:
- signals use only data up to the signal day's close; entries are at the NEXT
  open (or a stop-entry above a level on later days)
- a stop-entry filled on a day whose low is also below the stop is "ambiguous"
  (daily bars can't say which came first); it is booked as a loss and counted
- stop before target on the same bar; a gap through the stop exits at the open
- costs: Zerodha CNC charges on Rs 1L notional + 5 bps slippage per side
- `excess` = trade return minus an equal-weight buy-and-hold of all liquid
  stocks over exactly the same open-to-close window, so a bull market alone
  does not make a strategy look good (a random-entry control scores about -costs)
- universe is *current* Nifty 500 membership (survivorship bias): trust excess
  and the OOS column more than raw returns
"""

from __future__ import annotations

import argparse
import logging
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from experiment import market_data as md

from .charges import round_trip
from .core import LEDGER_ROOT
from . import news

log = logging.getLogger("papertrade.research")
OUT_ROOT = LEDGER_ROOT / "research"
NOTIONAL = 100_000
SLIP = 0.0005
MIN_TURNOVER = 1e8  # Rs 10 Cr / day, 20-day average
WARMUP_DAYS = 400


# ---------------------------------------------------------------- data + indicators

def _ema(x, n):
    return x.ewm(span=n, adjust=False).mean()


def _rsi(c, n):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


class Panel:
    """Wide (date x symbol) frames on the NIFTY session calendar plus indicators."""

    def __init__(self, start: date, end: date):
        tickers, _ = md.universe()
        raw = md.download(tickers, start - timedelta(days=WARMUP_DAYS), end)
        bench = md.benchmark("^NSEI", start - timedelta(days=WARMUP_DAYS), end)
        idx = md.trading_days(bench)
        f = {k: pd.DataFrame({t.removesuffix(".NS"): df[col].astype(float) for t, df in raw.items()}).reindex(idx)
             for k, col in (("o", "Open"), ("h", "High"), ("l", "Low"), ("c", "Close"), ("v", "Volume"))}
        self.start, self.end, self.idx = start, end, idx
        self.o, self.h, self.l, self.c, self.v = f["o"], f["h"], f["l"], f["c"], f["v"]
        self.syms = list(self.c.columns)
        self.nifty = bench["Close"].astype(float).reindex(idx)
        c, h, l = self.c, self.h, self.l
        pc = c.shift()
        tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()]).groupby(level=0).max().reindex(idx)
        self.atr = tr.rolling(14).mean()
        self.ema20, self.ema50 = _ema(c, 20), _ema(c, 50)
        self.sma5, self.sma200 = c.rolling(5).mean(), c.rolling(200).mean()
        self.rsi2, self.rsi14 = _rsi(c, 2), _rsi(c, 14)
        self.macd = _ema(c, 12) - _ema(c, 26)
        self.macd_sig = _ema(self.macd, 9)
        self.vavg = self.v.rolling(20).mean().shift()  # prior 20 days, excludes today
        self.liquid = ((c * self.v).rolling(20).mean() > MIN_TURNOVER) & (c > 50)
        self.rng = h - l
        self.regime_bull = self.nifty > self.nifty.rolling(200).mean()
        self.in_range = pd.Series((idx.date >= start) & (idx.date <= end), index=idx)


# ---------------------------------------------------------------- signals

@dataclass
class Signal:
    name: str
    idea: str
    fire: pd.DataFrame  # bool, at the signal day's close
    stop: pd.DataFrame  # initial stop level known at that close
    trigger: pd.DataFrame | None = None  # stop-entry level; None = buy next open
    window: int = 1  # sessions the stop-entry stays live
    exits: list[str] = field(default_factory=lambda: list(EXITS_TREND))
    own_exit: pd.DataFrame | None = None  # bool at close -> exit at that close (signal-specific)
    target: pd.DataFrame | None = None  # level for the "measured" exit (chart patterns)
    side: str = "LONG"  # SHORT: simulated on mirrored prices; excess is vs being short the market


# every trend signal is run with every exit, so exits can be compared on the same entries
EXITS_TREND = ["fixed_2r", "half_2r_trail3", "be1r_trail2", "trail_atr2", "trail_atr3", "trail_atr4",
               "trail_atr5", "trail_pct10", "ema20_close", "time_10", "time_20", "no_stop_20"]


def signals(P: Panel, events: dict[str, pd.DataFrame]) -> list[Signal]:
    c, o, h, l, v, atr = P.c, P.o, P.h, P.l, P.v, P.atr
    up = c > P.sma200
    liq = P.liquid
    S: list[Signal] = []

    rnd = np.random.default_rng(7).random(c.shape) < 0.01
    S.append(Signal("random_control", "Control: random 1% of liquid stock-days, 2 ATR stop. Any exit's score here "
                    "is the exit's own effect, with no entry edge", pd.DataFrame(rnd, index=c.index,
                                                                               columns=c.columns) & liq,
                    c - 2 * atr))

    nr7 = P.rng <= P.rng.rolling(7).min()
    S.append(Signal("nr7_breakout", "NR7 day in an uptrend (close > EMA50), buy-stop above its high for 3 days, "
                    "stop at its low", nr7 & (c > P.ema50) & liq, l, trigger=h, window=3))
    inside = (h < h.shift()) & (l > l.shift())
    S.append(Signal("inside_breakout", "Inside day in an uptrend, buy-stop above its high, stop at its low",
                    inside & (c > P.ema50) & liq, l, trigger=h, window=3))
    S.append(Signal("nr7_close_confirm", "NR7 in an uptrend; enter next open only after a later CLOSE above the NR7 "
                    "high (one-day confirmation)", _confirmed(nr7 & (c > P.ema50) & liq, h, c, 3), l.rolling(4).min(),
                    trigger=None))

    S.append(Signal("rsi2_pullback", "Connors RSI(2) < 10 above SMA200; exit on close > SMA5 (or 10 days); "
                    "3 ATR disaster stop", (P.rsi2 < 10) & up & liq, c - 3 * atr,
                    exits=["own_exit", "time_5", "trail_atr3", "no_stop_20"], own_exit=c > P.sma5))
    S.append(Signal("rsi14_reclaim", "RSI(14) crosses back above 40 while above SMA200 (pullback ends)",
                    (P.rsi14 > 40) & (P.rsi14.shift() <= 40) & up & liq, c - 2 * atr))

    cross = (P.macd > P.macd_sig) & (P.macd.shift() <= P.macd_sig.shift())
    S.append(Signal("macd_cross_below0", "MACD crosses its signal below zero while price > SMA200 (dip buy)",
                    cross & (P.macd < 0) & up & liq, c - 2 * atr))
    S.append(Signal("macd_zero_cross", "MACD crosses above zero, price > SMA200 (trend resumes)",
                    (P.macd > 0) & (P.macd.shift() <= 0) & up & liq, c - 2 * atr))

    don55 = c > h.rolling(55).max().shift()
    S.append(Signal("donchian55", "Close above the prior 55-day high, price > SMA200 (Turtle breakout)",
                    _first(don55 & up & liq, 20), c - 2 * atr))
    hi252 = c >= h.rolling(252).max().shift()
    S.append(Signal("high52w_volume", "New 52-week closing high on >= 1.5x volume (52-week-high momentum)",
                    _first(hi252 & (v > 1.5 * P.vavg) & liq, 20), c - 2 * atr))

    stacked = (P.ema20 > P.ema50) & (P.ema50 > P.sma200)
    touch = (l <= P.ema20) & (c > P.ema20) & (P.rsi14 >= 40) & (P.rsi14 <= 60)
    S.append(Signal("ema20_pullback", "Stacked EMAs (20>50>200), low tags EMA20 and closes above it, RSI14 40-60",
                    touch & stacked & liq, l - 0.5 * atr))

    mid = c.rolling(20).mean()
    sd = c.rolling(20).std()
    width = 4 * sd / mid
    squeeze = width <= width.rolling(120).min().shift().mul(1.05)
    S.append(Signal("bb_squeeze_break", "Bollinger width near its 6-month low in the last 5 days, then a close "
                    "above the upper band", squeeze.rolling(5).max().astype(bool) & (c > mid + 2 * sd) & up & liq,
                    mid))

    near_high = c >= 0.85 * h.rolling(252).max()
    tight = (h.rolling(10).max() / l.rolling(10).min() - 1) < 0.08
    contract = atr.rolling(10).mean() / atr.rolling(50).mean() < 0.75
    S.append(Signal("vcp_breakout", "Volatility contraction near the 52w high (10-day range < 8%, ATR shrinking), "
                    "close above the 10-day high on 1.5x volume",
                    (tight & contract & near_high).shift().fillna(False).astype(bool) &
                    (c > h.rolling(10).max().shift()) & (v > 1.5 * P.vavg) & liq, l.rolling(10).min()))

    pole = c.shift(5) / c.shift(15) - 1
    flag_hi, flag_lo = h.rolling(5).max().shift(), l.rolling(5).min().shift()
    flag_ok = (flag_hi / flag_lo - 1) < pole * 0.5
    S.append(Signal("bull_flag", "Pole: +15% in 10 days, then a 5-day flag less than half the pole's height; close "
                    "above the flag high", (pole > 0.15) & flag_ok & (c > flag_hi) & liq, flag_lo))

    gap = o / c.shift() - 1
    strong = (c - l) / (h - l).replace(0, np.nan) > 0.7
    S.append(Signal("gap_and_go", "News proxy: gap up > 3% on > 3x volume, closes in the top 30% and above the open",
                    (gap > 0.03) & (v > 3 * P.vavg) & strong & (c > o) & liq, l))

    if "results" in events:
        fire, stop = _event_signal(P, events["results"], min_ret=0.05, min_vol=2.0)
        S.append(Signal("earnings_gap_up", "PEAD: results day(s) move > +5% with > 2x volume; buy next open, hold for "
                        "the drift", fire & liq, stop, exits=EXITS_TREND + ["time_40"]))
        fire, stop = _event_signal(P, events["results"], min_ret=0.0, min_vol=0.0, max_ret=1.0)
        S.append(Signal("earnings_any", "Control: buy after every results event regardless of reaction",
                        fire & liq, stop, exits=["time_10", "time_20", "time_40"]))
    turnover_rank = (c * v).rolling(20).mean().rank(axis=1, ascending=False)
    large = turnover_rank <= 150  # roughly the NIFTY 100 + next 50 by traded value
    r5 = c / c.shift(5) - 1
    loser = r5.where(large).rank(axis=1, pct=True) <= 0.03
    rev_exits = ["own_exit", "time_5", "time_10", "trail_atr3", "no_stop_20"]
    S.append(Signal("reversal_5d_large", "Short-term reversal: the worst 3% 5-day returns among the 150 most traded "
                    "stocks; exit on a close above SMA5 (or 10 days), 3 ATR disaster stop",
                    loser & liq, c - 3 * atr, exits=rev_exits, own_exit=c > P.sma5))
    S.append(Signal("reversal_5d_large_uptrend", "Same, only stocks above their SMA200",
                    loser & up & liq, c - 3 * atr, exits=rev_exits, own_exit=c > P.sma5))
    mom6 = (c.shift(21) / c.shift(126) - 1).where(liq).rank(axis=1, pct=True)  # 6-1 month momentum
    S.append(Signal("momentum_leader_dip", "Top-decile 6-1 month momentum stock with RSI(2) < 10: buy the dip in a "
                    "leader; exit on a close above SMA5", (mom6 >= 0.9) & (P.rsi2 < 10) & liq, c - 3 * atr,
                    exits=rev_exits + ["trail_atr5", "time_20"], own_exit=c > P.sma5))
    rs_line = c.div(P.nifty, axis=0)
    rs_high = rs_line >= rs_line.rolling(126).max().shift()
    S.append(Signal("rs_line_high_leads", "Relative-strength line (stock / NIFTY) makes a 6-month high while price "
                    "is still below its own 6-month high: leadership before the breakout",
                    _first(rs_high & (c < h.rolling(126).max().shift()) & up & liq, 20), c - 2 * atr))
    if "bulk" in events:
        fire, stop = _bulk_signal(P, events["bulk"])
        S.append(Signal("bulk_deal_buy", "Bulk deal (>= 0.5% of equity) where a client bought and did not sell the "
                        "same day; buy next open", fire & liq, stop))
        S.append(Signal("bulk_deal_buy_up", "Same, and the stock closed up on the deal day",
                        fire & (c > c.shift()) & liq, stop))
    for k in (5, 10):
        for name, (fire, stop, target, bull) in _chart_patterns(P, k).items():
            idea, side = PATTERN_IDEAS[name], "LONG" if bull else "SHORT"
            S.append(Signal(f"{name}_k{k}", f"{idea} (swings of {k} sessions)", fire & liq, stop, target=target,
                            side=side, exits=EXITS_PATTERN if bull else EXITS_SHORT))
            if bull:
                S.append(Signal(f"{name}_vol_k{k}", f"{idea}, breakout on >= 1.5x volume (swings of {k} sessions)",
                                fire & (v > 1.5 * P.vavg) & liq, stop, target=target, exits=EXITS_PATTERN))
    for kind, df in events.get("announcements", {}).items():
        fire, stop = _event_signal(P, df, min_ret=0.02, min_vol=1.5, timed=True)
        S.append(Signal(f"news_{kind.lower()}", f"{kind} announcement, reaction session +2% on 1.5x volume (data "
                        "covers the OOS period only)", fire & liq, stop))
    return S


def _first(x: pd.DataFrame, n: int) -> pd.DataFrame:
    """True only if it was not already true in the previous n sessions (fresh events)."""
    prev = x.shift().rolling(n, min_periods=1).max().fillna(0).astype(bool)
    return x & ~prev


def _confirmed(setup, level, c, window) -> pd.DataFrame:
    """Close above the setup day's `level` within `window` sessions after it."""
    out = pd.DataFrame(False, index=c.index, columns=c.columns)
    for k in range(1, window + 1):
        out |= setup.shift(k).fillna(False).astype(bool) & (c > level.shift(k))
    return _first(out, window)


def _event_signal(P: Panel, ev: pd.DataFrame, min_ret, min_vol, max_ret=np.inf, timed=False):
    """Reaction window: the session(s) after the event became public. Fires at the
    close of the last reaction session when its return (vs the close before the
    event) and peak relative volume pass the thresholds."""
    sessions = list(P.idx.date)
    pos = {d: i for i, d in enumerate(sessions)}
    cols = {s: j for j, s in enumerate(P.syms)}
    c, v, l, vavg, atr = (x.to_numpy() for x in (P.c, P.v, P.l, P.vavg, P.atr))
    F, St = np.zeros(c.shape, bool), np.full(c.shape, np.nan)
    for e in ev.itertuples():
        j = cols.get(e.symbol)
        if j is None:
            continue
        if timed:
            r = news.reaction_session(e.ts.to_pydatetime(), sessions)
            if r is None:
                continue
            i0 = i1 = pos[r]
        else:  # date only: results can land in market hours or after the close
            r = next((s for s in sessions if s >= e.date), None)
            if r is None or pos[r] + 1 >= len(sessions):
                continue
            i0, i1 = pos[r], pos[r] + 1
        if i0 < 1 or np.isnan(c[i0 - 1, j]) or np.isnan(c[i1, j]):
            continue
        ret = c[i1, j] / c[i0 - 1, j] - 1
        rv = np.nanmax(v[i0:i1 + 1, j]) / vavg[i0, j] if vavg[i0, j] > 0 else 0
        if min_ret <= ret <= max_ret and rv >= min_vol:
            F[i1, j] = True
            St[i1, j] = max(np.nanmin(l[i0:i1 + 1, j]), c[i1, j] - 3 * atr[i1, j])
    return pd.DataFrame(F, index=P.idx, columns=P.syms), pd.DataFrame(St, index=P.idx, columns=P.syms)


def _bulk_signal(P: Panel, deals: pd.DataFrame):
    """Fires on the deal date (disclosed after the close) for net buyers who did not
    also sell that stock that day, i.e. not an intraday flipper."""
    d = deals.copy()
    d["signed"] = np.where(d.side == "BUY", d.qty, -d.qty)
    g = d.groupby(["symbol", "date", "client"]).agg(net=("signed", "sum"), sold=("side", lambda x: (x == "SELL").any()))
    buys = g[(g.net > 0) & ~g.sold].reset_index()[["symbol", "date"]].drop_duplicates()
    F = pd.DataFrame(False, index=P.idx, columns=P.syms)
    for e in buys.itertuples():
        t = pd.Timestamp(e.date)
        if e.symbol in F.columns and t in F.index:
            F.loc[t, e.symbol] = True
    return F, P.c - 2 * P.atr


# ---------------------------------------------------------------- chart patterns

EXITS_PATTERN = EXITS_TREND + ["measured", "pct_s7_t15_h60", "pct_s10_t20_h60"]
EXITS_SHORT = ["measured", "trail_atr3", "time_10", "time_20", "no_stop_20"]
PATTERN_IDEAS = {
    "double_bottom": "W: two lows within 3%, peak between >= 8% above, after a 10% decline; close above the peak "
                     "(neckline). Stop at the lower low, measured target = neckline + depth",
    "double_top": "M: two highs within 3%, trough between >= 8% below, after a 10% rise; close below the trough",
    "asc_triangle": "Ascending triangle: two swing highs within 2% (flat top), higher lows (+3%); close above the top",
    "sym_triangle_up": "Symmetric triangle: lower highs and higher lows (3% each); close above the falling top line",
    "sym_triangle_down": "Symmetric triangle: lower highs and higher lows; close below the rising bottom line",
    "desc_triangle": "Descending triangle: two swing lows within 2% (flat floor), lower highs; close below the floor",
    "inv_head_shoulders": "Inverse H&S: head 3% below two shoulders (within 5%) after a decline; close above the "
                          "neckline through the two peaks. Stop at the right shoulder",
    "head_shoulders": "H&S top: head 3% above two shoulders after a rise; close below the neckline",
}


def _pivots(x: pd.DataFrame, k: int, high: bool) -> np.ndarray:
    """Swing points: the extreme of a 2k+1 window centred on the bar. Only known k
    sessions later, so a pattern uses pivot t from session t + k on."""
    w = x.rolling(2 * k + 1, center=True)
    return (x == (w.max() if high else w.min())).to_numpy()


def _chart_patterns(P, k: int) -> dict[str, tuple]:
    """Patterns on swing points of scale k, spanning 3k-24k sessions. Fires on the
    first close through the breakout level. name -> (fire, stop, target, bullish)."""
    H, L, C = (x.to_numpy() for x in (P.h, P.l, P.c))
    PH, PL = _pivots(P.h, k, True), _pivots(P.l, k, False)
    n, m = C.shape
    out = {x: (np.zeros((n, m), bool), np.full((n, m), np.nan), np.full((n, m), np.nan)) for x in PATTERN_IDEAS}
    lo_span, hi_span = 3 * k, 24 * k
    first = max(int(np.argmax(P.in_range.to_numpy())), hi_span)

    def mark(name, s, j, stop, target):
        F, S_, T = out[name]
        F[s, j], S_[s, j], T[s, j] = True, stop, target

    def fresh(c, a, s, level, above):
        """c[s] is the first close beyond `level` (scalar or per-session array) since a."""
        lv = np.broadcast_to(level, (s - a + 1,))
        return c[s] > lv[-1] and (c[a:s] <= lv[:-1]).all() if above else c[s] < lv[-1] and (c[a:s] >= lv[:-1]).all()

    for j in range(m):
        h, l, c = H[:, j], L[:, j], C[:, j]
        ph, pl = np.flatnonzero(PH[:, j]), np.flatnonzero(PL[:, j])
        for s in range(first, n):
            if np.isnan(c[s]):
                continue
            a, b = np.searchsorted(ph, s - k, "right"), np.searchsorted(pl, s - k, "right")
            hs, ls = ph[max(0, a - 3):a], pl[max(0, b - 3):b]
            if len(ls) >= 2:  # W
                l1, l2 = ls[-2], ls[-1]
                low = min(l[l1], l[l2])
                if lo_span <= l2 - l1 <= hi_span and abs(l[l2] / l[l1] - 1) <= 0.03 and s - l2 <= hi_span // 2:
                    neck = h[l1:l2 + 1].max()
                    if (neck >= 1.08 * low and h[max(0, l1 - hi_span):l1].max() >= 1.1 * l[l1]
                            and l[l2 + 1:s + 1].min() > 0.99 * low and fresh(c, l2, s, neck, True)):
                        mark("double_bottom", s, j, low, 2 * neck - low)
            if len(hs) >= 2:  # M
                h1, h2 = hs[-2], hs[-1]
                top = max(h[h1], h[h2])
                if lo_span <= h2 - h1 <= hi_span and abs(h[h2] / h[h1] - 1) <= 0.03 and s - h2 <= hi_span // 2:
                    neck = l[h1:h2 + 1].min()
                    if (neck <= 0.92 * top and l[max(0, h1 - hi_span):h1].min() <= 0.9 * h[h1]
                            and h[h2 + 1:s + 1].max() < 1.01 * top and fresh(c, h2, s, neck, False)):
                        mark("double_top", s, j, top, 2 * neck - top)
            if len(hs) >= 2 and len(ls) >= 2:  # triangles: last two swing highs and lows
                h1, h2, l1, l2 = hs[-2], hs[-1], ls[-2], ls[-1]
                begin, since = min(h1, l1), max(h2, l2)
                if (s - begin <= hi_span and since - begin >= lo_span and h2 - h1 >= 2 * k and l2 - l1 >= 2 * k
                        and s - since <= hi_span // 2):
                    t = np.arange(since, s + 1)
                    top = h[h2] + (h[h2] - h[h1]) / (h2 - h1) * (t - h2)
                    bot = l[l2] + (l[l2] - l[l1]) / (l2 - l1) * (t - l2)
                    height = max(h[h1], h[h2]) - min(l[l1], l[l2])
                    flat_top, flat_bot = abs(h[h2] / h[h1] - 1) <= 0.02, abs(l[l2] / l[l1] - 1) <= 0.02
                    rising, falling = l[l2] >= 1.03 * l[l1], h[h2] <= 0.97 * h[h1]
                    if top[-1] > bot[-1]:  # apex not reached
                        res, sup = max(h[h1], h[h2]), min(l[l1], l[l2])
                        if flat_top and rising and fresh(c, since, s, res, True):
                            mark("asc_triangle", s, j, l[l2], res + height)
                        if flat_bot and falling and fresh(c, since, s, sup, False):
                            mark("desc_triangle", s, j, h[h2], sup - height)
                        if falling and rising and fresh(c, since, s, top, True):
                            mark("sym_triangle_up", s, j, l[l2], top[-1] + height)
                        if falling and rising and fresh(c, since, s, bot, False):
                            mark("sym_triangle_down", s, j, h[h2], bot[-1] - height)
            for pts, inv in ((ls, True), (hs, False)):  # head and shoulders: inverse (lows) and top (highs)
                if len(pts) < 3:
                    continue
                p1, p2, p3 = pts[-3:]
                x, nk = (l, h) if inv else (h, l)  # x: the swing series, nk: the neckline series
                head_ok = x[p2] < 0.97 * min(x[p1], x[p3]) if inv else x[p2] > 1.03 * max(x[p1], x[p3])
                if not (head_ok and lo_span <= p3 - p1 <= hi_span and s - p3 <= hi_span // 2
                        and abs(x[p3] / x[p1] - 1) <= 0.05):
                    continue
                pick = np.argmax if inv else np.argmin
                q1, q2 = p1 + pick(nk[p1:p2 + 1]), p2 + pick(nk[p2:p3 + 1])
                if q1 == q2:
                    continue
                slope = (nk[q2] - nk[q1]) / (q2 - q1)
                neck = nk[q2] + slope * (np.arange(p3, s + 1) - q2)
                depth = abs(nk[q1] + slope * (p2 - q1) - x[p2])
                if inv:
                    if (h[max(0, p1 - hi_span):p1].max() >= 1.1 * l[p1] and l[p3 + 1:s + 1].min() > l[p2]
                            and fresh(c, p3, s, neck, True)):
                        mark("inv_head_shoulders", s, j, l[p3], neck[-1] + depth)
                elif (l[max(0, p1 - hi_span):p1].min() <= 0.9 * h[p1] and h[p3 + 1:s + 1].max() < h[p2]
                        and fresh(c, p3, s, neck, False)):
                    mark("head_shoulders", s, j, h[p3], neck[-1] - depth)
    bear = {"double_top", "desc_triangle", "sym_triangle_down", "head_shoulders"}
    return {name: tuple(pd.DataFrame(a, index=P.idx, columns=P.syms) for a in arrs) + (name not in bear,)
            for name, arrs in out.items()}


# ---------------------------------------------------------------- trade simulation

def _exit(kind, o, h, l, c, atr, ema20, own, i, entry, stop0, max_hold=60, target0=np.nan):
    """Walk forward from fill day i. Returns (exit index, exit price, reason)."""
    n = len(c)
    R = entry - stop0
    stop, target, peak, be = stop0, None, h[i], False
    hold, atr_mult = max_hold, None
    if kind == "fixed_2r":
        target, hold = entry + 2 * R, 20
    elif kind == "trail_2r_leg":  # the trailed half of half_2r_trail3: stop to breakeven once 2R prints
        atr_mult = 3.0
    elif kind.startswith("trail_atr"):  # chandelier: highest high since entry - N x ATR14
        atr_mult = float(kind[9:])
    elif kind.startswith("time_"):
        hold = int(kind.split("_")[1])
    elif kind == "own_exit":
        hold = 10
    elif kind == "measured":  # chart pattern: its own stop and measured-move target
        target = target0 if target0 > entry else None
    elif kind == "no_stop_20":  # control: what the stop itself costs
        stop, hold = -np.inf, 20
    elif kind.startswith("pct_"):  # pct_s5_t15_h60: fixed % stop and target from entry, max hold days
        s_, t_, h_ = (float(x[1:]) for x in kind.split("_")[1:])
        stop, target, hold = entry * (1 - s_ / 100), entry * (1 + t_ / 100), int(h_)
    last = min(i + hold - 1, n - 1)
    for k in range(i, last + 1):
        if np.isnan(c[k]):
            return k - 1, c[k - 1], "DATA_END"
        if k > i and o[k] <= stop:
            return k, o[k], "GAP_STOP"
        if l[k] <= stop:
            return k, stop, "STOP"
        if target is not None and h[k] >= target:
            return k, max(target, o[k]) if k > i else target, "TARGET"
        peak = max(peak, h[k])
        if kind == "ema20_close" and c[k] < ema20[k]:
            return k, c[k], "EMA20"
        if kind == "own_exit" and own is not None and own[k]:
            return k, c[k], "SIGNAL"
        if atr_mult is not None:
            stop = max(stop, peak - atr_mult * atr[k])
            if kind == "trail_2r_leg" and peak >= entry + 2 * R:
                stop = max(stop, entry)
        elif kind.startswith("trail_pct"):
            stop = max(stop, peak * (1 - float(kind[9:]) / 100))
        elif kind == "be1r_trail2":
            be = be or c[k] >= entry + R
            if be:
                stop = max(stop, entry, peak - 2 * atr[k])
    return last, c[last], "TIME"


def _net(entry, exit_, short=False):
    x = exit_ / entry
    buy, sell = (NOTIONAL * x, NOTIONAL) if short else (NOTIONAL, NOTIONAL * x)
    gross = (1 - x if short else x - 1) - 2 * SLIP
    return gross - round_trip("CNC", buy, sell) / NOTIONAL


def simulate(P: Panel, sig: Signal, cooldown: int = 10) -> pd.DataFrame:
    # a SHORT runs through the long logic on negated prices (high and low swap)
    short = sig.side == "SHORT"
    sg = -1.0 if short else 1.0
    O, C, E20 = (sg * x.to_numpy() for x in (P.o, P.c, P.ema20))
    H, L = (-P.l.to_numpy(), -P.h.to_numpy()) if short else (P.h.to_numpy(), P.l.to_numpy())
    ATR = P.atr.to_numpy()
    fire = sig.fire.fillna(False).to_numpy(bool) & P.in_range.to_numpy()[:, None]
    STOP = sg * sig.stop.to_numpy()
    TGT = None if sig.target is None else sg * sig.target.to_numpy()
    TRIG = None if sig.trigger is None else sig.trigger.to_numpy()
    OWN = None if sig.own_exit is None else sig.own_exit.to_numpy()
    bull = P.regime_bull.to_numpy()
    dates = P.idx
    rows = []
    n = len(dates)
    for j in range(len(P.syms)):
        last_sig = -10**9
        for s in np.flatnonzero(fire[:, j]):
            if s - last_sig < cooldown or s + 1 >= n:
                continue
            stop0 = STOP[s, j]
            if np.isnan(stop0):
                continue
            # entry
            fill_i, entry, ambiguous = None, None, False
            if TRIG is None:
                fill_i, entry = s + 1, O[s + 1, j]
            else:
                trig = TRIG[s, j]
                for k in range(s + 1, min(s + 1 + sig.window, n)):
                    if np.isnan(H[k, j]) or L[k, j] <= stop0 and H[k, j] < trig:
                        break  # stop hit before any entry: setup invalid
                    if H[k, j] >= trig:
                        fill_i, entry = k, max(trig, O[k, j])
                        ambiguous = L[k, j] <= stop0 and O[k, j] < trig
                        break
            if fill_i is None or np.isnan(entry) or entry <= stop0:
                continue
            last_sig = s
            own = None if OWN is None else OWN[:, j]
            base = {"signal": sig.name, "side": sig.side, "symbol": P.syms[j], "signal_date": dates[s].date(),
                    "entry_date": dates[fill_i].date(), "entry": sg * entry, "stop": sg * stop0,
                    "risk_pct": (entry - stop0) / abs(entry) * 100, "ambiguous": ambiguous,
                    "bull_regime": bool(bull[s])}
            tgt = np.nan if TGT is None else TGT[s, j]
            for kind in sig.exits:
                legs = ["fixed_2r", "trail_2r_leg"] if kind == "half_2r_trail3" else [kind]
                res = [_exit(k_, O[:, j], H[:, j], L[:, j], C[:, j], ATR[:, j], E20[:, j], own, fill_i, entry, stop0,
                             target0=tgt) for k_ in legs]
                net = float(np.mean([_net(sg * entry, sg * px, short) for _, px, _ in res]))
                xi = max(r_[0] for r_ in res)
                rows.append({**base, "exit": kind, "exit_date": dates[xi].date(), "days": xi - fill_i + 1,
                             "reason": res[-1][2], "net_pct": net * 100, "_fill": fill_i, "_xi": xi,
                             "R": net * abs(entry) / (entry - stop0)})
    df = pd.DataFrame(rows)
    if not df.empty:  # a short's benchmark is being short the market over the same window
        bench = _bench(P, df["_fill"].to_numpy(), df["_xi"].to_numpy()) * 100
        df["excess_pct"] = df["net_pct"] - np.where(df["side"] == "SHORT", -bench, bench)
    return df.drop(columns=["_fill", "_xi"], errors="ignore")


def _bench(P: Panel, fill: np.ndarray, xi: np.ndarray, chunk: int = 2000) -> np.ndarray:
    """Matched benchmark: equal-weight buy-and-hold of every liquid stock, bought at
    the same open and sold at the same close as the trade (no rebalancing bonus)."""
    O, C = P.o.to_numpy(), P.c.to_numpy()
    liq = P.liquid.shift().fillna(False).to_numpy(bool)
    out = np.empty(len(fill))
    for a in range(0, len(fill), chunk):
        f, x = fill[a:a + chunk], xi[a:a + chunk]
        r = np.where(liq[f], C[x] / O[f] - 1, np.nan)
        out[a:a + chunk] = np.nanmean(r, axis=1)
    return out


def summarize(trades: pd.DataFrame, split: date) -> pd.DataFrame:
    def stats(t):
        if t.empty:
            return {}
        pos, neg = t.net_pct[t.net_pct > 0].sum(), -t.net_pct[t.net_pct <= 0].sum()
        se = t.excess_pct.std(ddof=1) / math.sqrt(len(t)) if len(t) > 1 else np.nan
        is_, oos = t[t.signal_date < split], t[t.signal_date >= split]
        clean = t[~t.ambiguous]
        return {"n": len(t), "win_%": round((t.net_pct > 0).mean() * 100, 1), "avg_net_%": round(t.net_pct.mean(), 2),
                "avg_R": round(t.R.mean(), 2), "PF": round(pos / neg, 2) if neg > 0 else np.nan,
                "days": round(t.days.mean(), 1), "net_bps_per_day": round(t.net_pct.mean() / t.days.mean() * 100, 1),
                "excess_%": round(t.excess_pct.mean(), 2), "t_excess": round(t.excess_pct.mean() / se, 2) if se else np.nan,
                "IS_n": len(is_), "IS_excess_%": round(is_.excess_pct.mean(), 2) if len(is_) else np.nan,
                "OOS_n": len(oos), "OOS_excess_%": round(oos.excess_pct.mean(), 2) if len(oos) else np.nan,
                "OOS_avg_R": round(oos.R.mean(), 2) if len(oos) else np.nan,
                "bull_excess_%": round(t[t.bull_regime].excess_pct.mean(), 2) if t.bull_regime.any() else np.nan,
                "bear_excess_%": round(t[~t.bull_regime].excess_pct.mean(), 2) if (~t.bull_regime).any() else np.nan,
                "ambiguous": int(t.ambiguous.sum()),
                "avg_R_ex_ambig": round(clean.R.mean(), 2) if len(clean) else np.nan}
    rows = [{"signal": s, "exit": e, **stats(g)} for (s, e), g in trades.groupby(["signal", "exit"])]
    return pd.DataFrame(rows).sort_values(["signal", "excess_%"], ascending=[True, False])


def exit_matrix(trades: pd.DataFrame) -> pd.DataFrame:
    """Mean excess % per signal (rows) x exit (columns), same entries in every column:
    reading across a row isolates what the exit rule adds or costs."""
    return trades.pivot_table(index="signal", columns="exit", values="excess_pct", aggfunc="mean").round(2)


def best_exit(table: pd.DataFrame) -> pd.DataFrame:
    """Each signal's best exit by full-period excess. Picking the best of ~12 exits
    flatters it; the OOS column and t_excess are the guard."""
    cols = ["signal", "exit", "n", "win_%", "avg_net_%", "avg_R", "PF", "days", "excess_%", "t_excess",
            "IS_excess_%", "OOS_n", "OOS_excess_%", "bull_excess_%", "bear_excess_%", "ambiguous", "avg_R_ex_ambig"]
    t = table.dropna(subset=["excess_%"])
    return t.loc[t.groupby("signal")["excess_%"].idxmax(), cols].sort_values("excess_%", ascending=False)


# ---------------------------------------------------------------- momentum rotation (portfolio)

def momentum_rotation(P: Panel, top: int | None = 20, regime_filter: bool = False, rebalance: str = "M") -> dict:
    """Nifty200-Momentum-30-style: rank liquid stocks on vol-adjusted 6m + 12m
    return (z-scored), hold the top N equal weight, rebalance monthly. Costs =
    CNC charges + slippage on turnover. Optional: hold cash when NIFTY < SMA200.
    top=None holds every liquid stock: the fair (monthly-rebalanced) benchmark."""
    c = P.c
    ret = c.pct_change(fill_method=None)
    vol = ret.rolling(252).std() * math.sqrt(252)
    score = 0
    for n in (126, 252):
        m = (c / c.shift(n) - 1) / vol
        score = score + m.sub(m.mean(axis=1), axis=0).div(m.std(axis=1), axis=0)
    days = P.idx[P.in_range.to_numpy()]
    rebal = set(pd.Series(days, index=days).groupby(days.to_period(rebalance)).first())
    held: list[str] = []
    eq, curve, cost_rate = 1.0, [], 2 * SLIP + round_trip("CNC", NOTIONAL, NOTIONAL) / NOTIONAL / 2
    for i, d in enumerate(days):
        if i:
            r = ret.loc[d, held].fillna(0).mean() if held else 0.0
            eq *= 1 + r
        if d in rebal:
            prev = set(held)
            ok = P.liquid.loc[d] & score.loc[d].notna()
            pick = score.loc[d][ok].nlargest(top).index.tolist() if top else ok[ok].index.tolist()
            if regime_filter and not P.regime_bull.loc[d]:
                pick = []
            changed = len(set(pick) ^ prev) / max(len(pick), len(prev), 1)
            eq *= 1 - cost_rate * changed
            held = pick
        curve.append(eq)
    curve = pd.Series(curve, index=days)
    yrs = len(days) / 248
    nifty = P.nifty.loc[days] / P.nifty.loc[days[0]]

    def cagr(x):
        return round((x.iloc[-1] ** (1 / yrs) - 1) * 100, 1)

    def dd(x):
        return round(((x - x.cummax()) / x.cummax()).min() * 100, 1)

    name = f"momentum_top{top}" if top else "equal_weight_all_liquid"
    return {"strategy": name + ("_regime" if regime_filter else ""), "CAGR_%": cagr(curve),
            "max_dd_%": dd(curve), "nifty_CAGR_%": cagr(nifty), "nifty_dd_%": dd(nifty), "curve": curve}


# ---------------------------------------------------------------- pairs (market neutral)

def pairs_trading(P: Panel, formation: int = 250, trading: int = 125, n_pairs: int = 20, entry_z: float = 2.0,
                  top: int = 150) -> pd.DataFrame:
    """Distance method (Gatev, Goetzmann & Rouwenhorst): within an industry, the
    n_pairs most co-moving of the `top` most traded stocks over `formation`
    sessions. Over the next `trading` sessions, when the normalised spread is
    > entry_z formation SDs at a close, buy the laggard / short the leader at the
    next open, half the capital each. Close when the spread crosses zero or the
    window ends. The short leg needs stock futures; costs are futures-like."""
    _, industry = md.universe()
    industry = {k.removesuffix(".NS"): v for k, v in industry.items()}
    C, O = P.c, P.o
    turnover = (C * P.v).rolling(20).mean()
    cost = 4 * (round_trip("FUT", 1e6, 1e6) / 2e6 + 0.0002) / 2  # 2 legs x 2 sides, each half the capital
    first = int(np.argmax(P.in_range.to_numpy()))
    rows = []
    for f0 in range(first - formation, len(P.idx) - formation, trading):
        f1 = f0 + formation  # first trading session
        if f0 < 0:
            continue
        cands = turnover.iloc[f1 - 1].nlargest(top).index
        w = C.iloc[f0:f1][cands].dropna(axis=1)
        norm = w / w.iloc[0]
        by_ind: dict[str, list[str]] = {}
        for sym in norm.columns:
            by_ind.setdefault(industry.get(sym, "?"), []).append(sym)
        scored = []
        for syms in by_ind.values():
            for i in range(len(syms)):
                for j in range(i + 1, len(syms)):
                    d = norm[syms[i]] - norm[syms[j]]
                    scored.append(((d ** 2).sum(), syms[i], syms[j], d.std()))
        for _, a, b, sd in sorted(scored)[:n_pairs]:
            end = min(f1 + trading, len(P.idx)) - 1
            pa, pb = C[a].to_numpy() / C[a].iloc[f0], C[b].to_numpy() / C[b].iloc[f0]
            spread = pa - pb
            k = f1
            while k < end:
                z = spread[k] / sd
                if abs(z) < entry_z or np.isnan(z):
                    k += 1
                    continue
                lo, hi = (b, a) if z > 0 else (a, b)  # buy the laggard
                e = k + 1
                x = next((t for t in range(e, end + 1) if np.sign(spread[t]) != np.sign(spread[k])), end)
                r = 0.5 * (C[lo].iloc[x] / O[lo].iloc[e] - 1) - 0.5 * (C[hi].iloc[x] / O[hi].iloc[e] - 1)
                rows.append({"pair": f"{a}/{b}", "industry": industry.get(a), "long": lo, "short": hi,
                             "entry_date": P.idx[e].date(), "exit_date": P.idx[x].date(), "days": x - e + 1,
                             "z": round(z, 2), "net_pct": round((r - cost) * 100, 3),
                             "reason": "CONVERGED" if x < end else "WINDOW_END"})
                k = x + 1
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- driver

def load_events(start: date, end: date, ann_start: date | None = None) -> dict:
    ev = {}
    try:
        ev["results"] = news.results_calendar(start - timedelta(days=7), end)
    except Exception as e:  # research still runs on price-only signals
        log.warning("results calendar unavailable: %s", e)
    try:
        a = news.announcements(ann_start or max(start, end - timedelta(days=540)), end)
        ev["announcements"] = {k: g for k, g in a.groupby("kind")
                               if k in ("ORDER_WIN", "ACQUISITION", "BUYBACK", "CREDIT_RATING", "MERGER")}
    except Exception as e:
        log.warning("announcements unavailable: %s", e)
    try:
        ev["bulk"] = news.bulk_deals(start - timedelta(days=7), end)
    except Exception as e:
        log.warning("bulk deals unavailable: %s", e)
    return ev


def run(start: date, end: date, split: date, only: list[str] | None = None, tag: str = ""):
    P = Panel(start, end)
    ev = load_events(start, end)
    sigs = [s for s in signals(P, ev) if not only or s.name in only]
    trades = []
    for s in sigs:
        t = simulate(P, s)
        log.info("%-22s %5d trade-exits", s.name, len(t))
        trades.append(t)
    trades = pd.concat(trades, ignore_index=True)
    table = summarize(trades, split)
    mom = [momentum_rotation(P, top, rf) for top in (10, 20, None) for rf in (False, True)]
    pairs = pairs_trading(P)
    out = OUT_ROOT / f"{start}_{end}{tag and '_' + tag}"
    out.mkdir(parents=True, exist_ok=True)
    trades.to_csv(out / "trades.csv", index=False)
    table.to_csv(out / "summary.csv", index=False)
    best_exit(table).to_csv(out / "best_exit.csv", index=False)
    exit_matrix(trades).to_csv(out / "exit_matrix.csv")
    pd.DataFrame([{k: v for k, v in m.items() if k != "curve"} for m in mom]).to_csv(out / "momentum.csv", index=False)
    pd.DataFrame({m["strategy"]: m["curve"] for m in mom}).to_csv(out / "momentum_curves.csv")
    pairs.to_csv(out / "pairs.csv", index=False)
    (out / "signals.md").write_text("\n".join(f"- **{s.name}**: {s.idea}" for s in sigs) + "\n")
    return P, sigs, trades, table, mom, out


def _last_weekday() -> date:
    d = date.today() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="papertrade research")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2023, 12, 6))
    ap.add_argument("--end", type=date.fromisoformat, default=_last_weekday())
    ap.add_argument("--split", type=date.fromisoformat, default=date(2025, 6, 1))
    ap.add_argument("--only", type=lambda s: s.split(","))
    ap.add_argument("--tag", default="", help="suffix for the output folder, so a subset run keeps the full one")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    for n in ("yfinance", "urllib3", "peewee"):
        logging.getLogger(n).setLevel(logging.ERROR)
    _, _, _, table, mom, out = run(a.start, a.end, a.split, a.only, a.tag)
    trades = pd.read_csv(out / "trades.csv")
    with pd.option_context("display.width", 250, "display.max_columns", 30, "display.max_rows", 500):
        print("== Best exit per signal (excess % per trade vs matched equal-weight buy-and-hold, after costs)")
        print(best_exit(table).to_string(index=False))
        print("\n== Mean excess % by exit rule (same entries across a row)")
        print(exit_matrix(trades).to_string())
        print("\n== Portfolio rotations")
        print(pd.DataFrame([{k: v for k, v in m.items() if k != "curve"} for m in mom]).to_string(index=False))
        pairs = pd.read_csv(out / "pairs.csv")
        if len(pairs):
            print(f"\n== Pairs (distance method): {len(pairs)} trades, avg net {pairs.net_pct.mean():.2f}%, "
                  f"win {(pairs.net_pct > 0).mean() * 100:.0f}%, avg {pairs.days.mean():.0f} days")
            print(pairs.groupby(pairs.entry_date.str[:4]).net_pct.agg(["count", "mean"]).round(2).to_string())
    print(f"\nwritten to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
