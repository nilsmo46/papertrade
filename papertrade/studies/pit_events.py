"""Stock event ideas on a point-in-time universe (no survivorship bias), after charges.

    .venv/bin/python papertrade/studies/pit_events.py

Universe on each signal day: the top 500 NSE EQ stocks by 120-day average turnover that day
(survivorship_check.py; NSE bhavcopies, Oct 2023 - Nov 2026), price >= 50, 20-day turnover >= Rs 10 Cr.
Signals, all decided on closes and bought at the next open (+5 bps):
- earnings: the live rule. Results on day D (NSE board-meeting calendar), close of D+1 >= 8 % above the
  close of D-1, peak volume over D, D+1 >= 2x the 20-day average.
- earnings_5: the same at >= 5 %.
- gap: the live gap-and-go rule (gap >= 3 %, vol >= 3x, close in top 30 % and above the open).
- gap_idio: gap-and-go where the stock's gap minus NIFTY's gap is >= 3 % (a stock-specific move).
- gap_quiet_mkt: gap-and-go only on days NIFTY itself opened within +-0.3 %.
Exits: 20 sessions, no stop (the research exit for events), and 7 % stop / 15 % target / 60 sessions.
Run with --oos for 2019-01 .. 2023-11 (pre-2024 bhavcopies), which no rule here was tuned on.
Excess = trade return minus the equal-weight universe over the same 20 sessions.
"""
import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import survivorship_check as sc  # noqa: E402
from papertrade import news  # noqa: E402
from papertrade.charges import round_trip  # noqa: E402
from papertrade.core import CACHE_DIR  # noqa: E402

TOP = 500
COST = round_trip("CNC", 100_000, 100_000) / 100_000 + 2 * sc.SLIP


def nifty_gap() -> pd.Series:
    df = pd.read_pickle(CACHE_DIR / "global_cues_2007_2026.pkl")
    return df["gap"]


def earnings_signals(px: pd.DataFrame, min_ret: float, start: date = date(2023, 12, 1), end: date = sc.END) -> list:
    cal = news.results_calendar(start, end)
    days = np.array(sorted(px["date"].unique()))
    out = []
    by = {s: d.reset_index() for s, d in px.groupby("sym", sort=False)}
    for r in cal.itertuples():
        d = by.get(r.symbol)
        if d is None:
            continue
        k = d.index[d["date"] >= pd.Timestamp(r.date)]
        if len(k) == 0 or k[0] < 21 or k[0] + 1 >= len(d):
            continue
        k = k[0]
        if d.at[k, "date"] - pd.Timestamp(r.date) > pd.Timedelta(days=4):
            continue
        ret = d.at[k + 1, "c"] / d.at[k - 1, "c"] - 1
        vavg = d["v"].iloc[k - 20:k].mean()
        rv = max(d.at[k, "v"], d.at[k + 1, "v"]) / vavg if vavg else 0
        if ret >= min_ret and rv >= 2 and d.at[k + 1, "c"] >= 50 and d.at[k + 1, "turn"] >= 10e7:
            out.append(d.at[k + 1, "index"])
    del days
    return out


def simulate(px: pd.DataFrame, idx, mkt: pd.Series) -> pd.DataFrame:
    by = {s: d for s, d in px.groupby("sym", sort=False)}
    rows = []
    for i in idx:
        sym, day = px.at[i, "sym"], px.at[i, "date"]
        if px.at[i, "rank"] > TOP:
            continue
        d = by[sym]
        fut = d[d["date"] > day].head(60)
        if len(fut) < 20 or fut["date"].iloc[0] > day + pd.Timedelta(days=10):
            continue
        f = fut["pc"].values / np.r_[d.loc[i, "c"], fut["c"].values[:-1]]
        adj = np.cumprod(f) / np.cumprod(f)[0]
        o, h, l, c = (fut[k].values / adj for k in ("o", "h", "l", "c"))
        entry = o[0]
        r20 = c[19] / entry - 1 - COST
        if day not in mkt.index:
            continue
        m20 = mkt.loc[fut["date"].iloc[19]] / mkt.loc[day] - 1  # signal-day close to the exit close
        stop, tgt, ex = entry * 0.93, entry * 1.15, c[-1]
        for k in range(len(fut)):
            if l[k] <= stop:
                ex = min(stop, o[k]) if k else stop
                break
            if k and h[k] >= tgt:
                ex = max(tgt, o[k])
                break
        rows.append({"sym": sym, "signal": day, "r20": r20 * 100, "x20": (r20 - m20) * 100,
                     "r715": (ex / entry - 1 - COST) * 100})
    return pd.DataFrame(rows)


def stats(t: pd.DataFrame) -> pd.Series:
    t20 = t["x20"].mean() / t["x20"].std() * len(t) ** .5
    yr = t.groupby(t["signal"].dt.year)["x20"].mean().round(2)
    return pd.Series({"trades": len(t), "20d ret %": round(t["r20"].mean(), 2), "20d excess %": round(t["x20"].mean(), 2),
                      "t": round(t20, 2), "excess ex best 5": round(t["x20"].sort_values().iloc[:-5].mean(), 2),
                      "7/15 ret %": round(t["r715"].mean(), 2),
                      **{f"excess {y}": v for y, v in yr.items()}})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--oos", action="store_true", help="2019-01 .. 2023-11 instead (results calendar has no Apr-Dec 2022)")
    a = ap.parse_args()
    lo, hi, first = ((date(2018, 6, 1), date(2023, 12, 31), date(2019, 1, 1)) if a.oos
                     else (sc.START, sc.END, date(2024, 1, 1)))
    px, gap_idx = sc.signals(sc.load(lo, hi))
    px["r"] = px["c"] / px["pc"] - 1
    mkt = (1 + px[px["rank"] <= TOP].groupby("date")["r"].mean()).cumprod()
    ng = nifty_gap()
    sgap = px.loc[gap_idx, "o"] / px.loc[gap_idx, "pc"] - 1
    mgap = px.loc[gap_idx, "date"].map(ng).fillna(0)
    cal = (first - timedelta(days=31), date(2023, 11, 30) if a.oos else sc.END)
    sets = {
        "earnings >= 8 %": earnings_signals(px, 0.08, *cal),
        "earnings >= 5 %": earnings_signals(px, 0.05, *cal),
        "earnings >= 10 %": earnings_signals(px, 0.10, *cal),
        "gap (live rule)": list(gap_idx),
        "gap, stock gap - NIFTY gap >= 3 %": list(gap_idx[(sgap - mgap >= 0.03).values]),
        "gap, NIFTY opened within +-0.3 %": list(gap_idx[(mgap.abs() <= 0.003).values]),
    }
    res = {}
    for k, idx in sets.items():
        t = simulate(px, idx, mkt)
        t = t[(t["signal"] >= pd.Timestamp(first)) & (t["signal"] <= pd.Timestamp(cal[1]))]
        res[k] = stats(t)
    pd.set_option("display.width", 250)
    print(f"Point-in-time top {TOP} by turnover, {first} .. {cal[1]}, after charges, per trade")
    print(pd.DataFrame(res).T.to_string())
    m = mkt[mkt.index >= pd.Timestamp(first)]
    print("equal-weight universe by year (%):",
          (m.groupby(m.index.year).last() / m.groupby(m.index.year).first() - 1).mul(100).round(1).to_dict())
    if a.oos:
        e8 = earnings_signals(px, 0.08, *cal)
        rows = [portfolio(px, e8, cap, slots, 20, first=pd.Timestamp(first)) for cap in (50_000, 200_000) for slots in (10, 15)]
        print("\nearnings >= 8 %, 20 sessions, portfolio\n" + pd.DataFrame(rows).to_string(index=False))
    return 0


def robustness(px: pd.DataFrame, mkt: pd.Series) -> pd.DataFrame:
    """Neighbouring earnings thresholds and holding periods: a real effect shouldn't hinge on one setting."""
    rows = []
    for ret in (0.06, 0.08, 0.10, 0.12):
        idx = earnings_signals(px, ret)
        t = simulate(px, idx, mkt)
        t = t[t["signal"] >= pd.Timestamp(2024, 1, 1)]
        rows.append({"min reaction": f"{ret:.0%}", **stats(t).to_dict()})
    return pd.DataFrame(rows)


def portfolio(px: pd.DataFrame, idx, capital: float, slots: int, hold: int, stop: float | None = None,
              first: pd.Timestamp = pd.Timestamp(2024, 1, 1)) -> dict:
    """Equal slots of equity, marked daily; when slots are full the biggest reactions go first.
    Real per-trade charges (the Rs 15 DP charge matters for small positions)."""
    by = {s: d.set_index("date") for s, d in px.groupby("sym", sort=False)}
    sig = px.loc[[i for i in idx if px.at[i, "rank"] <= TOP]]
    sig = sig.assign(react=sig["c"] / sig["pc"]).sort_values(["date", "react"], ascending=[True, False])
    want = sig.groupby("date")["sym"].apply(list)
    days = sorted(px["date"].unique())
    days = [d for d in days if d >= first]
    cash, pos, curve, trades = capital, {}, [], []
    queue = []
    for d in days:
        # exits first (time stop at the close, or catastrophic stop at the close), then entries at the open
        for s in list(pos):
            p = pos[s]
            bar = by[s].loc[d] if d in by[s].index else None
            if bar is None:
                continue
            if p["n"] > 0:  # PREV_CLOSE is split-adjusted, so c / pc is the true daily return
                p["mark"] *= bar["c"] / bar["pc"]
            p["n"] += 1
            if p["n"] >= hold or (stop and p["mark"] <= p["entry"] * (1 - stop)):
                val = p["qty"] * p["mark"] * (1 - sc.SLIP)
                cash += val - round_trip("CNC", p["qty"] * p["entry"], val)
                trades.append(val / (p["qty"] * p["entry"]) - 1)
                del pos[s]
        for s in queue:
            if s in pos or len(pos) >= slots or d not in by[s].index:
                continue
            bar = by[s].loc[d]
            eq = cash + sum(p["qty"] * p["mark"] for p in pos.values())
            px_in = bar["o"] * (1 + sc.SLIP)
            qty = int(min(eq / slots, cash) // px_in)
            if qty < 1:
                continue
            cash -= qty * px_in
            # mark from the open to today's close
            pos[s] = {"qty": qty, "entry": px_in, "mark": bar["c"], "n": 1}
        queue = want.get(d, [])
        curve.append(cash + sum(p["qty"] * p["mark"] for p in pos.values()))
    e = pd.Series(curve, index=days)
    yrs = len(e) / 248
    yr = e.groupby(e.index.year).last() / pd.concat([pd.Series([capital]), e.groupby(e.index.year).last().iloc[:-1]]).values - 1
    return {"capital": capital, "slots": slots, "hold": hold, "stop": stop or "-", "trades": len(trades),
            "CAGR_%": round(((e.iloc[-1] / capital) ** (1 / yrs) - 1) * 100, 1),
            "maxDD_%": round((e / e.cummax() - 1).min() * 100, 1),
            "worst_trade_%": round(min(trades) * 100, 1) if trades else None,
            **{f"y{y}": round(v * 100, 1) for y, v in yr.items()}}


if __name__ == "__main__":
    raise SystemExit(main())
