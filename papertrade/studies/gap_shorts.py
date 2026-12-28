"""Short the gap-ups: the mirror of gap-and-go, which lagged the market point-in-time (RESEARCH.md §17).

    .venv/bin/python papertrade/studies/gap_shorts.py

The idea came from 2019-26 data, so those years can't confirm it. 2015-01 .. 2018-05 was never looked
at by any study here: it is the real test. Same signal as the live gap rule (gap >= 3 %, vol >= 3x,
close in top 30 % and above the open, liquid), universe = top N by 120-day turnover on the signal day
(top 200 ~ the F&O list, which a multi-day short needs).

Trades, all from the next session's open:
- intraday: short at the open, cover at that day's close (cash MIS: possible with Rs 50K)
- swing H: short at the open, cover at the close H sessions later (stock futures: about Rs 3-4 lakh margin
  per position since SEBI's Rs 15 lakh minimum contract, Nov 2024), with and without a NIFTY hedge
  (long NIFTY for the same days and notional) and with a 10 % stop on closes
Costs: kotak_neo FUT (or MIS) charges, 5 bps slippage a side, 5 bps extra spread; borrow/basis ignored.
"""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import survivorship_check as sc  # noqa: E402
from papertrade.charges import round_trip  # noqa: E402

PERIODS = {"2015-18 (untouched)": (date(2014, 9, 1), date(2018, 5, 31), "2015-01-01"),
           "2019-23": (date(2018, 6, 1), date(2023, 12, 31), "2019-01-01"),
           "2024-26": (sc.START, sc.END, "2024-01-01")}
SLIP = 10 / 10_000  # per side: 5 bps slippage + 5 bps spread


def cost(product: str) -> float:
    return round_trip(product, 1_000_000, 1_000_000, "kotak_neo") / 1_000_000 + 2 * SLIP


def nifty() -> pd.DataFrame:
    n = yf.download("^NSEI", start="2014-06-01", end="2026-11-25", progress=False, auto_adjust=False)
    n.columns = n.columns.get_level_values(0)
    n.index = pd.to_datetime(n.index).normalize()
    return n[["Open", "Close"]].rename(columns=str.lower)


def trades(px: pd.DataFrame, idx, nf: pd.DataFrame, top: int) -> pd.DataFrame:
    by = {s: d for s, d in px.groupby("sym", sort=False)}
    rows = []
    for i in idx:
        if px.at[i, "rank"] > top:
            continue
        sym, day = px.at[i, "sym"], px.at[i, "date"]
        d = by[sym]
        fut = d[d["date"] > day].head(20)
        if len(fut) < 20 or fut["date"].iloc[0] > day + pd.Timedelta(days=10):
            continue
        f = fut["pc"].values / np.r_[d.loc[i, "c"], fut["c"].values[:-1]]
        adj = np.cumprod(f) / np.cumprod(f)[0]
        o0, c = fut["o"].values[0], fut["c"].values / adj
        r = {"sym": sym, "signal": day, "intraday": -(c[0] / o0 - 1) - cost("MIS")}
        d0 = fut["date"].iloc[0]
        for h in (5, 10, 20):
            short = -(c[h - 1] / o0 - 1)
            dh = fut["date"].iloc[h - 1]
            hedge = nf["close"].asof(dh) / nf["open"].asof(d0) - 1 if d0 in nf.index else np.nan
            r[f"swing{h}"] = short - cost("FUT")
            r[f"hedged{h}"] = short + hedge - 2 * cost("FUT")
            hit = np.where(c[:h] / o0 - 1 >= 0.10)[0]  # stop on a close 10 % above the entry
            r[f"stop10_{h}"] = (-(c[hit[0]] / o0 - 1) if len(hit) else short) - cost("FUT")
        rows.append(r)
    return pd.DataFrame(rows)


def stats(x: pd.Series) -> str:
    x = x.dropna() * 100
    t = x.mean() / x.std() * len(x) ** .5
    return f"{x.mean():+.2f} % (t {t:+.1f}, win {(x > 0).mean() * 100:.0f} %)"


def main() -> int:
    nf = nifty()
    out = []
    for name, (lo, hi, first) in PERIODS.items():
        px, idx = sc.signals(sc.load(lo, hi))
        for top in (200, 500):
            t = trades(px, idx, nf, top)
            t = t[t["signal"] >= pd.Timestamp(first)]
            row = {"period": name, "universe": f"top {top}", "trades": len(t)}
            for k in ("intraday", "swing5", "swing20", "hedged5", "hedged20", "stop10_20"):
                row[k] = stats(t[k])
            out.append(row)
            if top == 200:
                worst = t["swing20"].min() * 100
                print(f"{name}, top 200: worst 20-day short {worst:+.1f} %, "
                      f"trades per year {len(t) / max(1, t['signal'].dt.year.nunique()):.0f}")
    pd.set_option("display.width", 260)
    pd.set_option("display.max_colwidth", 40)
    print("\nShort gap-ups at the next open, after costs, per trade (positive = the short made money)")
    print(pd.DataFrame(out).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
