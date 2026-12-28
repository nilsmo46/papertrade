"""Do other markets tell us anything about NIFTY's day that the open doesn't already?

    .venv/bin/python papertrade/studies/global_cues.py

GIFT NIFTY has no free history, but what it tells you by 09:00 is where NIFTY will open, so its
information is the opening gap, and that is known at 09:15. The other cues are the ones that have
finished trading before NSE opens: the US session (S&P 500, Nasdaq, VIX, crude), USD/INR and India
VIX at the previous close. Asian indices close during NSE hours (look-ahead), so they are left out.

Part 1, 2008-2026 daily (Yahoo): do the cues predict NIFTY's open -> close direction, or its range?
Part 2, Dec 2023 - Nov 2026: do the same cues, as filters, improve the 3-year option-buying trades
(bt_fno_3y_real_iv + bt_fno_puts_deep)? Filters are fixed in advance; in-sample before 2025-06-01.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from papertrade.core import CACHE_DIR  # noqa: E402

TICKERS = {"nifty": "^NSEI", "ivix": "^INDIAVIX", "spx": "^GSPC", "ndx": "^IXIC", "vix": "^VIX", "crude": "CL=F",
           "inr": "INR=X"}
SPLIT_DAILY, SPLIT_OPT = "2018-01-01", "2025-06-01"
RUNS = ["bt_fno_3y_real_iv", "bt_fno_puts_deep"]


def load() -> pd.DataFrame:
    p = CACHE_DIR / "global_cues_2007_2026.pkl"
    if p.exists():
        return pd.read_pickle(p)
    raw = {k: yf.download(v, start="2007-01-01", end="2026-11-25", progress=False, auto_adjust=False)
           for k, v in TICKERS.items()}
    for k in raw:
        raw[k].columns = raw[k].columns.get_level_values(0)
        raw[k].index = pd.to_datetime(raw[k].index).normalize()
    n = raw["nifty"][["Open", "High", "Low", "Close"]].rename(columns=str.lower)
    df = pd.DataFrame(index=n.index)
    df["gap"] = n["open"] / n["close"].shift() - 1
    df["intraday"] = n["close"] / n["open"] - 1
    df["range"] = (n["high"] - n["low"]) / n["open"]
    df["prev_intraday"] = df["intraday"].shift()
    df["ivix"] = raw["ivix"]["Close"].reindex(n.index).ffill().shift()  # previous NSE close
    for k in ("spx", "ndx", "vix", "crude", "inr"):
        c = raw[k]["Close"]
        r = c.pct_change() if k != "vix" else c.diff()
        # last session that ended strictly before this NSE date (the US close is ~02:00 IST)
        df[k] = [r[r.index < d].iloc[-1] if (r.index < d).any() else np.nan for d in n.index]
    df = df.dropna()
    df.to_pickle(p)
    return df


def ic(x: pd.Series, y: pd.Series) -> float:
    return round(x.corr(y, method="spearman"), 3)


def part1(df: pd.DataFrame) -> None:
    print("Part 1. NIFTY daily 2008-2026: rank correlation of each cue with today's NIFTY moves")
    rows = []
    for k in ("gap", "spx", "ndx", "vix", "crude", "inr", "ivix", "prev_intraday"):
        a, b = df[df.index < SPLIT_DAILY], df[df.index >= SPLIT_DAILY]
        rows.append({"cue": k, "-> gap": ic(df[k], df["gap"]) if k != "gap" else "",
                     "-> open..close 2008-17": ic(a[k], a["intraday"]), "-> open..close 2018-26": ic(b[k], b["intraday"]),
                     "-> |range| 2008-17": ic(a[k].abs() if k not in ("ivix",) else a[k], a["range"]),
                     "-> |range| 2018-26": ic(b[k].abs() if k not in ("ivix",) else b[k], b["range"])})
    print(pd.DataFrame(rows).to_string(index=False))
    print("\n(|cue| for range, except India VIX, which is a level; |IC| < 0.03 is noise at this sample size)")
    # gap buckets: does NIFTY continue or fade the open?
    df = df.assign(gapq=pd.qcut(df["gap"], 5, labels=["big down", "down", "flat", "up", "big up"]))
    g = df.groupby(["gapq", df.index >= SPLIT_DAILY], observed=True)["intraday"].agg(["count", "mean"])
    g["mean"] = (g["mean"] * 1e4).round(1)
    print("\nopen -> close (bps) by opening gap, 2008-17 (False) vs 2018-26 (True)\n" + g.unstack().to_string())


def option_trades() -> pd.DataFrame:
    out = []
    for run in RUNS:
        p = Path(f"papertrade/ledger/backtests/{run}/backtest/trades.jsonl")
        if p.exists():
            t = pd.DataFrame([json.loads(x) for x in open(p)])
            t["side"] = t["meta"].map(lambda m: m["side"])
            out.append(t[["strategy", "entry_ts", "side", "net_pnl"]])
    t = pd.concat(out).drop_duplicates()
    t["day"] = pd.to_datetime(t["entry_ts"].str[:10])
    return t


def part2(df: pd.DataFrame) -> None:
    t = option_trades().merge(df, left_on="day", right_index=True, how="inner")
    s = np.where(t["side"] == "LONG", 1, -1)
    med_ivix = df.loc[df.index < SPLIT_OPT, "ivix"].median()
    filters = {
        "all trades": np.ones(len(t), bool),
        "trade WITH the gap": s * t["gap"] > 0,
        "trade AGAINST the gap": s * t["gap"] < 0,
        "trade WITH the S&P": s * t["spx"] > 0,
        "trade AGAINST the S&P": s * t["spx"] < 0,
        "|gap| > 0.3 %": t["gap"].abs() > 0.003,
        "|gap| <= 0.3 %": t["gap"].abs() <= 0.003,
        "India VIX above median": t["ivix"] > med_ivix,
        "India VIX below median": t["ivix"] <= med_ivix,
        "US VIX rose overnight": t["vix"] > 0,
    }
    rows = []
    for (strat), g in t.groupby("strategy"):
        gs = np.where(g["side"] == "LONG", 1, -1)
        for name, f in filters.items():
            m = np.asarray(f)[t["strategy"].values == strat] if name != "all trades" else np.ones(len(g), bool)
            x = g[m]
            if len(x) < 20:
                continue
            a, b = x[x["day"] < SPLIT_OPT]["net_pnl"], x[x["day"] >= SPLIT_OPT]["net_pnl"]
            pf = lambda r: round(r[r > 0].sum() / -r[r <= 0].sum(), 2) if (r <= 0).any() else None  # noqa: E731
            rows.append({"strategy": strat, "filter": name, "trades": len(x), "PF": pf(x["net_pnl"]),
                         "PF before Jun 25": pf(a), "PF after": pf(b), "net_Rs": round(x["net_pnl"].sum())})
        del gs
    r = pd.DataFrame(rows)
    pd.set_option("display.width", 220)
    print("\nPart 2. 3-year option-buying trades split by cue (PF = profit factor, after charges)")
    print(r.to_string(index=False))
    r.to_csv(CACHE_DIR / "global_cues_options.csv", index=False)


def main() -> int:
    df = load()
    pd.set_option("display.width", 220)
    part1(df)
    part2(df)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
