"""MCX feasibility: does trend following work on the commodities MCX lists, in rupees, after costs?

    .venv/bin/python papertrade/studies/mcx_trend.py

Kotak Neo serves live MCX quotes but no MCX history (minute: "not supported for this exchange",
daily: empty), so history here is the international front-month future x USDINR (Yahoo:
GC, SI, CL, NG, HG). MCX prices follow these closely, except for import-duty changes (gold and
silver jumped on budget days) and the continuous series' roll gaps, which are not tradeable P&L.

Rules, decided on day t's close, earning day t+1's return (no look-ahead):
- tsmom: sign of the 12-month return (Moskowitz, Ooi, Pedersen 2012)
- ema: EMA 50 above / below EMA 200
- donchian: long on a 55-day high, short on a 55-day low, out on the opposite 20-day extreme
- blend: average of the three (-1 .. +1)
Each rule long/short and long-only. Positions are vol-targeted per market (60-day realised
vol, 15 % a year each, at most 2x notional); the portfolio is the equal-risk average.
Costs: 0.06 % of notional per unit of turnover (brokerage, CTT, exchange fees, slippage) plus
0.04 % a month for rolling.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from papertrade.core import CACHE_DIR  # noqa: E402

MARKETS = {"gold": "GC=F", "silver": "SI=F", "crude": "CL=F", "natgas": "NG=F", "copper": "HG=F"}
COST, ROLL_PM, TARGET_VOL, MAX_LEV = 0.0006, 0.0004, 0.15, 2.0
SPLIT = "2017-01-01"  # in-sample before, out-of-sample after: rules were fixed in advance (literature defaults)


def prices() -> pd.DataFrame:
    p = CACHE_DIR / "mcx_proxy_2005_2026.pkl"
    if p.exists():
        return pd.read_pickle(p)
    raw = yf.download(list(MARKETS.values()) + ["INR=X"], start="2005-01-01", end="2026-11-25",
                      auto_adjust=False, progress=False)["Close"]
    inr = raw["INR=X"].ffill()
    df = pd.DataFrame({k: raw[v] * inr for k, v in MARKETS.items()}).dropna(how="all")
    df = df.where(df > 0).ffill(limit=3)  # CL settled negative on 20 Apr 2020: drop, don't trade it
    df.to_pickle(p)
    return df


def rules(c: pd.Series) -> dict[str, pd.Series]:
    tsmom = np.sign(c / c.shift(252) - 1)
    ema = np.sign(c.ewm(span=50).mean() - c.ewm(span=200).mean())
    hi55, lo55 = c.rolling(55).max(), c.rolling(55).min()
    hi20, lo20 = c.rolling(20).max(), c.rolling(20).min()
    don, pos = [], 0.0
    for x, a, b, e, f in zip(c, hi55, lo55, hi20, lo20):
        if np.isnan(a):
            don.append(0.0)
            continue
        if pos <= 0 and x >= a:
            pos = 1.0
        elif pos >= 0 and x <= b:
            pos = -1.0
        elif (pos > 0 and x <= f) or (pos < 0 and x >= e):
            pos = 0.0
        don.append(pos)
    don = pd.Series(don, index=c.index)
    blend = (tsmom + ema + don) / 3
    return {"tsmom": tsmom, "ema": ema, "donchian": don, "blend": blend}


def run(c: pd.Series, sig: pd.Series) -> pd.Series:
    """Daily net return of one market under one signal, vol-targeted."""
    r = c.pct_change()
    vol = r.rolling(60).std() * np.sqrt(252)
    w = (sig * (TARGET_VOL / vol).clip(upper=MAX_LEV)).fillna(0)
    gross = w.shift(1) * r
    cost = w.diff().abs() * COST + w.abs() * ROLL_PM / 21
    return (gross - cost.shift(1).fillna(0)).fillna(0)


def stats(r: pd.Series) -> dict:
    r = r[r.index >= r.ne(0).idxmax()]  # from the first traded day
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    dd = (eq / eq.cummax() - 1).min()
    return {"CAGR_%": round((eq.iloc[-1] ** (1 / yrs) - 1) * 100, 1), "vol_%": round(r.std() * np.sqrt(252) * 100, 1),
            "sharpe": round(r.mean() / r.std() * np.sqrt(252), 2) if r.std() else 0, "maxDD_%": round(dd * 100, 1)}


def main() -> int:
    px = prices()
    pd.set_option("display.width", 220)
    res, port = [], {}
    for side in ("long_short", "long_only"):
        for rule in ("tsmom", "ema", "donchian", "blend"):
            legs = {}
            for m in MARKETS:
                c = px[m].dropna()
                s = rules(c)[rule]
                legs[m] = run(c, s if side == "long_short" else s.clip(lower=0))
            legs = pd.DataFrame(legs).fillna(0)
            # equal-risk portfolio, scaled so the blend of 5 roughly diversified legs targets ~15 % too
            pf = legs.mean(axis=1) * np.sqrt(len(MARKETS)) / 1.6
            port[(side, rule)] = pf
            for name, r in [("PORTFOLIO", pf), *legs.items()]:
                res.append({"side": side, "rule": rule, "market": name, **stats(r),
                            "IS_sharpe": stats(r[r.index < SPLIT])["sharpe"],
                            "OOS_sharpe": stats(r[r.index >= SPLIT])["sharpe"],
                            "last3y_sharpe": stats(r[r.index >= "2023-11-24"])["sharpe"]})
    t = pd.DataFrame(res)
    print("Vol-targeted trend following on MCX-listed commodities, INR proxy 2006-2026, after costs")
    print(t[t.market == "PORTFOLIO"].drop(columns="market").to_string(index=False))
    print("\nper market, blend rule\n" + t[t.rule == "blend"].to_string(index=False))
    bh = {m: stats(px[m].dropna().pct_change().fillna(0)) for m in MARKETS}
    print("\nbuy and hold, unlevered, INR\n" + pd.DataFrame(bh).T.to_string())
    best = port[("long_short", "blend")]
    yr = best.groupby(best.index.year).apply(lambda r: (1 + r).prod() - 1) * 100
    print("\nblend long/short portfolio by year (%)\n" + yr.round(1).to_frame("ret").T.to_string())
    eq_nifty = None
    try:
        n = yf.download("^NSEI", start="2007-01-01", end="2026-11-25", progress=False, auto_adjust=False)["Close"]
        n = n.squeeze().pct_change().reindex(best.index).fillna(0)
        eq_nifty = round(best.corr(n), 2)
    except Exception:
        pass
    print(f"\ncorrelation of daily returns with NIFTY: {eq_nifty}")
    t.to_csv(CACHE_DIR / "mcx_trend_results.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
