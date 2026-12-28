"""Swing NIFTY option buying with ITM / deep ITM monthly options, at REAL NSE closing prices.

    .venv/bin/python papertrade/studies/swing_itm.py

Varsity (Module 5, ch. 22) says: for a move expected over days to weeks, buy ITM options, and deep ITM
"is as good as buying the underlying". So every rule is run three ways: rolled near-month futures (the
underlying), and calls / puts 1, 3 and 5 strikes of 100 points in the money.

Mechanics, all at the 15:30 bhavcopy close (cache/nse/fo, Jan 2023 - Nov 2026):
- Signals use NIFTY's close of the previous session; trades happen at today's close (no look-ahead).
- Contract: the monthly expiry (last expiry of its month) with >= 10 days left; roll at <= 5 days left.
- Strike: nearest 100 that is k x 100 points ITM vs that day's spot, among strikes with volume > 0.
  The position is marked daily on the same contract (close if it traded, else NSE's settle price).
- Costs: 3 points per side for options (deep ITM spreads are wider than ATM), 1 point for futures,
  plus kotak_neo charges (STT on premium, exchange, stamp, GST, Rs 10 an order). 1 lot = 65 for the Rs
  figures, whatever the lot size was at the time.
"""
import glob
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from papertrade.charges import round_trip  # noqa: E402
from papertrade.core import CACHE_DIR  # noqa: E402

LOT, OPT_COST, FUT_COST = 65, 3.0, 1.0
ITM = (1, 3, 5)  # strikes of 100 points in the money
SPLIT = "2025-01-01"


def chains() -> dict:
    out = {}
    for f in sorted(glob.glob(str(CACHE_DIR / "nse" / "fo" / "nifty_*.csv"))):
        d = pd.read_csv(f, parse_dates=["expiry"])
        d["px"] = np.where(d["volume"] > 0, d["close"], d["settle"])
        out[pd.Timestamp(Path(f).stem.split("_")[1])] = d
    return out


def spot() -> pd.Series:
    s = yf.download("^NSEI", start="2021-06-01", end="2026-11-25", progress=False, auto_adjust=False)["Close"]
    return s.squeeze().rename("c")


def rules(c: pd.Series) -> dict[str, pd.Series]:
    """+1 long, -1 short, 0 flat, decided on the close of the day it's stamped (lagged by the caller)."""
    sma200 = c.rolling(200).mean()
    e20, e50 = c.ewm(span=20).mean(), c.ewm(span=50).mean()
    hi20, lo20, hi10, lo10 = c.rolling(20).max(), c.rolling(20).min(), c.rolling(10).max(), c.rolling(10).min()
    d = c.diff()
    rsi2 = 100 - 100 / (1 + d.clip(lower=0).ewm(alpha=.5).mean() / (-d.clip(upper=0)).ewm(alpha=.5).mean())
    don, pos = [], 0
    for x, a, b, e, f in zip(c, hi20, lo20, hi10, lo10):
        if pos <= 0 and x >= a:
            pos = 1
        elif pos >= 0 and x <= b:
            pos = -1
        elif (pos > 0 and x <= f) or (pos < 0 and x >= e):
            pos = 0
        don.append(pos)
    rsi, pos, held = [], 0, 0
    for x, r, s in zip(c, rsi2, sma200):
        if pos == 0 and r < 10 and x > s:
            pos, held = 1, 0
        elif pos == 1:
            held += 1
            if r > 70 or held >= 5:
                pos = 0
        rsi.append(pos)
    ema = np.sign(e20 - e50)
    return {"always_long": pd.Series(1, index=c.index), "above_sma200": (c > sma200).astype(int),
            "ema20_50": ema, "ema20_50_puts_only": ema.clip(upper=0), "donchian20": pd.Series(don, index=c.index),
            "rsi2_dip": pd.Series(rsi, index=c.index)}


def monthly(ch: pd.DataFrame, day: pd.Timestamp) -> pd.Timestamp | None:
    ex = pd.Series(sorted(ch["expiry"].unique()))
    ex = ex[ex.groupby(ex.dt.to_period("M")).transform("max") == ex]  # last expiry of each month
    ok = ex[(ex - day).dt.days >= 10]
    return ok.iloc[0] if not ok.empty else None


def pick(ch, day, s, side, k, expiry=None):
    expiry = expiry or monthly(ch, day)
    if expiry is None:
        return None
    if side == "FUT":
        r = ch[(ch["type"] == "FUT") & (ch["expiry"] == expiry)]
        return (expiry, 0.0, "FUT") if not r.empty else None
    typ = "CE" if side > 0 else "PE"
    want = (np.floor(s / 100) * 100 - (k - 1) * 100) if side > 0 else (np.ceil(s / 100) * 100 + (k - 1) * 100)
    r = ch[(ch["type"] == typ) & (ch["expiry"] == expiry) & (ch["volume"] > 0) & (ch["strike"] % 100 == 0)]
    if r.empty:
        return None
    strike = float(r.iloc[(r["strike"] - want).abs().argmin()]["strike"])
    return expiry, strike, typ


def price(ch, c):
    r = ch[(ch["expiry"] == c[0]) & (ch["strike"] == c[1]) & (ch["type"] == c[2])]
    return float(r["px"].iloc[0]) if not r.empty else None


def run(sig: pd.Series, ch: dict, sp: pd.Series, how: str, k: int) -> pd.DataFrame:
    """Trades for one rule; how = 'FUT' or 'OPT'."""
    days = sorted(d for d in ch if d in sp.index)
    want = sig.shift(1).reindex(days).fillna(0)  # yesterday's decision, traded at today's close
    trades, pos = [], None  # pos: dict(contract, side, entry, entry_day, last)
    cost = FUT_COST if how == "FUT" else OPT_COST
    prod = "FUT" if how == "FUT" else "OPT"

    def close(day, px, why):
        q = pos["side"] if how == "FUT" else 1
        gross = (px - pos["entry"]) * q - 2 * cost
        bv, sv = (pos["entry"], px) if q > 0 else (px, pos["entry"])
        ch_ = round_trip(prod, bv * LOT, sv * LOT, "kotak_neo") / LOT
        trades.append({"side": pos["side"], "entry_day": pos["day"], "exit_day": day, "entry": pos["entry"],
                       "exit": px, "pts": gross - ch_, "why": why, "contract": pos["c"]})

    for day in days:
        c_ = ch[day]
        s = float(sp[day])
        w = int(want[day])
        if pos:
            px = price(c_, pos["c"])
            if px is None:  # contract missing from the file: carry the last mark
                px = pos["last"]
            pos["last"] = px
            roll = (pos["c"][0] - day).days <= 5
            if w != pos["side"] or roll:
                close(day, px, "roll" if (roll and w == pos["side"]) else "signal")
                pos = None
        if w != 0 and pos is None:
            c = pick(c_, day, s, "FUT" if how == "FUT" else w, k)
            px = price(c_, c) if c else None
            if px:
                pos = {"c": c, "side": w, "entry": px, "day": day, "last": px}
    return pd.DataFrame(trades)


def summary(t: pd.DataFrame, label: str) -> dict:
    if t.empty:
        return {"variant": label, "trades": 0}
    rs = t["pts"] * LOT
    eq = rs.cumsum()
    yr = t.groupby(pd.to_datetime(t["exit_day"]).dt.year)["pts"].sum() * LOT
    w, l = rs[rs > 0].sum(), -rs[rs <= 0].sum()
    return {"variant": label, "trades": len(t), "win_%": round((rs > 0).mean() * 100), "PF": round(w / l, 2) if l else None,
            "net_Rs": round(rs.sum()), "ex_best3": round(rs.sort_values().iloc[:-3].sum()),
            "maxDD_Rs": round((eq - eq.cummax()).min()), "avg_prem": round(t["entry"].mean()),
            "IS_Rs": round(rs[pd.to_datetime(t["exit_day"]) < SPLIT].sum()),
            "OOS_Rs": round(rs[pd.to_datetime(t["exit_day"]) >= SPLIT].sum()),
            **{str(y): round(v) for y, v in yr.items()}}


def main() -> int:
    ch, sp = chains(), spot()
    sp.index = pd.to_datetime(sp.index).normalize()
    rows = []
    days = sorted(d for d in ch if d in sp.index)
    bh = (float(sp[days[-1]]) - float(sp[days[1]])) * LOT
    for name, sig in rules(sp).items():
        rows.append(summary(run(sig, ch, sp, "FUT", 0), f"{name} | futures"))
        for k in ITM:
            rows.append(summary(run(sig, ch, sp, "OPT", k), f"{name} | {k * 100} pts ITM"))
    pd.set_option("display.width", 250)
    print(f"Swing NIFTY, real bhavcopy closes, {days[0].date()} .. {days[-1].date()}, Rs per 1 lot of {LOT}, after costs")
    print(f"(NIFTY spot moved {bh:+,.0f} Rs per lot over the period)\n")
    print(pd.DataFrame(rows).fillna("").to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
