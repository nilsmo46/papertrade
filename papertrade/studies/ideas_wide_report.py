"""Per-trade view of every gap / earnings signal (bt_ideas_wide: 25 slots, so no slot luck).
Answers: does ranking pick better trades on crowded days, and does a NIFTY trend filter help?
    python papertrade/studies/ideas_wide_report.py bt_ideas_wide"""
import json, sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experiment import market_data as md  # noqa: E402

d = f"papertrade/ledger/backtests/{sys.argv[1] if len(sys.argv) > 1 else 'bt_ideas_wide'}"
t = pd.DataFrame([json.loads(l) for l in open(f"{d}/backtest/trades.jsonl")])
t["ret"] = t.net_pnl / (t.entry * t.qty) * 100  # after charges
t["sig"] = pd.to_datetime(t.meta.map(lambda m: m["signal_date"]))
t["gap"] = t.meta.map(lambda m: m["why"]).str.extract(r"gap ([+-][\d.]+)%")[0].astype(float)
t["vol"] = t.meta.map(lambda m: m["why"]).str.extract(r"vol ([\d.]+)x")[0].astype(float)

start, end = date(2024, 1, 1), date(2026, 11, 20)
hist = start - timedelta(days=400)  # same range as the backtest: cache hit
nifty = md.benchmark("^NSEI", hist, end)["Close"].astype(float)
nifty.index = pd.to_datetime(nifty.index).tz_localize(None).normalize()
for n in (50, 200):
    above = nifty > nifty.rolling(n).mean()
    t[f"sma{n}"] = t.sig.map(lambda x: bool(above.asof(x))).map({True: "above", False: "below"})

raw = md.download([f"{s}.NS" for s in t.symbol.unique()], hist, end)
def close_pos(r):
    df = raw.get(f"{r.symbol}.NS")
    if df is None or r.sig not in pd.to_datetime(df.index).tz_localize(None).normalize():
        return None
    b = df.set_axis(pd.to_datetime(df.index).tz_localize(None).normalize()).loc[r.sig]
    return float((b["Close"] - b["Low"]) / (b["High"] - b["Low"]))
t["close"] = t.apply(close_pos, axis=1)


def stats(g):
    return pd.Series({"trades": len(g), "avg_%": round(g.ret.mean(), 2), "win_%": round((g.ret > 0).mean() * 100),
                      "median_%": round(g.ret.median(), 2)})


for s, g in t.groupby("strategy"):
    print(f"\n===== {s}: every signal, 7 % stop / 15 % target, after charges")
    print(stats(g).to_frame("all").T.to_string())
    print("\nby year\n" + g.groupby(g.sig.dt.year).apply(stats).to_string())
    for n in (200, 50):
        print(f"\nNIFTY vs SMA{n} on the signal day\n" + g.groupby(f"sma{n}").apply(stats).to_string())
        print(g.groupby([g.sig.dt.year, f"sma{n}"]).ret.agg(["count", "mean"]).round(2).unstack().to_string())
    if g.gap.notna().any():
        for k in ("gap", "vol", "close"):
            q = pd.qcut(g[k], 3, labels=["low", "mid", "high"], duplicates="drop")
            print(f"\nterciles of {k}\n" + g.groupby(q, observed=True).apply(stats).to_string())
        crowd = g[g.groupby("sig").symbol.transform("size") >= 3]
        if not crowd.empty:
            print(f"\ncrowded days (≥ 3 signals): {crowd.sig.nunique()} days, {len(crowd)} trades. "
                  "Top 2 by each rank vs the rest:")
            rows = {}
            for k in ("vol", "gap", "close"):
                top = crowd.groupby("sig", group_keys=False).apply(lambda x: x.nlargest(2, k))
                rest = crowd.drop(top.index)
                rows[f"top2 by {k}"] = stats(top)
                rows[f"rest by {k}"] = stats(rest)
            print(pd.DataFrame(rows).T.to_string())
