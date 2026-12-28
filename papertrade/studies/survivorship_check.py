"""Is gap-and-go's edge a survivorship artefact? Re-run the signal on *every* NSE EQ stock
liquid at the time (NSE equity bhavcopies), not just today's Nifty 500, and compare.

    .venv/bin/python papertrade/studies/survivorship_check.py [--fetch-only]

Same rules as the live strategy, on daily bars: gap >= 3 % over the previous close, volume >= 3x
the 20-day average, close in the top 30 % of the day's range and above the open, 20-day turnover
>= Rs 10 Cr, price >= 50. Buy next open (+5 bps), 7 % stop / 15 % target off the fill, stop first
when both are touched, 60-session time stop, Zerodha CNC charges. Every signal is taken.
A point-in-time universe (top N by trailing turnover on the signal day) removes the look-ahead.
Bhavcopies are unadjusted, but PREV_CLOSE is adjusted on ex-dates, so returns chain correctly.
"""
import argparse
import io
import sys
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experiment import market_data as md  # noqa: E402
from papertrade import news  # noqa: E402
from papertrade.charges import round_trip  # noqa: E402

CACHE = Path(__file__).resolve().parents[1] / "cache" / "nse" / "eq"
START, END = date(2023, 10, 1), date(2026, 11, 20)
SLIP = 5 / 10_000
OLD_FORMAT_UNTIL = date(2023, 10, 1)  # every file this study used before is newer, so the cache stays valid


def bhav(d: date) -> pd.DataFrame | None:
    p = CACHE / f"eq_{d}.csv"
    if p.exists():
        return pd.read_csv(p) if p.stat().st_size else None
    CACHE.mkdir(parents=True, exist_ok=True)
    if d < OLD_FORMAT_UNTIL:
        return _bhav_old(d, p)
    url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"
    try:
        raw = pd.read_csv(io.StringIO(news._get(url, retries=2).text), skipinitialspace=True)
    except Exception:  # holiday (404) or NSE hiccup: remember holidays as empty files
        p.write_text("")
        return None
    raw.columns = raw.columns.str.strip()
    raw = raw[raw["SERIES"].str.strip() == "EQ"]
    df = pd.DataFrame({"date": raw["DATE1"].str.strip(), "sym": raw["SYMBOL"].str.strip(), "pc": raw["PREV_CLOSE"], "o": raw["OPEN_PRICE"],
                       "h": raw["HIGH_PRICE"], "l": raw["LOW_PRICE"], "c": raw["CLOSE_PRICE"],
                       "v": raw["TTL_TRD_QNTY"]})
    df.to_csv(p, index=False)
    time.sleep(0.3)
    return df


def _bhav_old(d: date, p: Path) -> pd.DataFrame | None:
    """The pre-2024 'cm' bhavcopy. Its PREVCLOSE is NOT adjusted on ex-dates (IRCTC 1:5 split, 28 Oct 2021:
    PREVCLOSE 4130, open 817). Price bands cap a normal move at 20 %, so an open more than 25 % below the
    previous close is a split or bonus: there the previous close is reset to the open (that day's gap is lost)."""
    mon = f"{d:%b}".upper()
    url = f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{d:%Y}/{mon}/cm{d:%d}{mon}{d:%Y}bhav.csv.zip"
    try:
        z = zipfile.ZipFile(io.BytesIO(news._get(url, retries=1).content))
        raw = pd.read_csv(z.open(z.namelist()[0]))
    except Exception:
        p.write_text("")
        return None
    raw = raw[raw["SERIES"].str.strip() == "EQ"].copy()
    raw["PREVCLOSE"] = raw["PREVCLOSE"].where(raw["OPEN"] >= 0.75 * raw["PREVCLOSE"], raw["OPEN"])
    df = pd.DataFrame({"date": pd.to_datetime(raw["TIMESTAMP"].str.strip(), format="mixed", dayfirst=True).dt.strftime("%d-%b-%Y"),
                       "sym": raw["SYMBOL"].str.strip(), "pc": raw["PREVCLOSE"], "o": raw["OPEN"], "h": raw["HIGH"],
                       "l": raw["LOW"], "c": raw["CLOSE"], "v": raw["TOTTRDQTY"]})
    df.to_csv(p, index=False)
    time.sleep(0.3)
    return df


def load(start: date = START, end: date = END) -> pd.DataFrame:
    frames, d = [], start
    while d <= end:
        if d.weekday() < 5:
            df = bhav(d)
            if df is not None and not df.empty:
                frames.append(df)
        d += timedelta(days=1)
    px = pd.concat(frames, ignore_index=True)  # on some holidays NSE serves the previous session's file
    px["date"] = pd.to_datetime(px["date"], format="%d-%b-%Y")
    return px.drop_duplicates(["sym", "date"]).reset_index(drop=True)


def signals(px: pd.DataFrame) -> pd.DataFrame:
    px = px.sort_values(["sym", "date"]).copy()
    g = px.groupby("sym", sort=False)
    px["vavg"] = g["v"].transform(lambda v: v.shift(1).rolling(20, min_periods=20).mean())
    px["turn"] = g["c"].transform(lambda c: c.rolling(20).mean()) * g["v"].transform(lambda v: v.rolling(20).mean())
    px["n"] = g.cumcount()
    # point-in-time size proxy (no look-ahead): rank by 120-day average turnover among all EQ stocks that day
    px["turn120"] = (px["c"] * px["v"]).groupby(px["sym"], sort=False).transform(lambda x: x.rolling(120, min_periods=60).mean())
    px["rank"] = px.groupby("date")["turn120"].rank(ascending=False)
    rng = px["h"] - px["l"]
    sig = ((px["o"] / px["pc"] - 1 >= 0.03) & (px["v"] >= 3 * px["vavg"]) & (rng > 0)
           & ((px["c"] - px["l"]) / rng >= 0.7) & (px["c"] > px["o"]) & (px["turn"] >= 10e7)
           & (px["c"] >= 50) & (px["n"] >= 30))
    return px, px.index[sig]


def simulate(px: pd.DataFrame, idx) -> pd.DataFrame:
    """One trade per signal on the symbol's own bars; prices rescaled by PREV_CLOSE so splits don't fake stops."""
    out = []
    by = {s: d for s, d in px.groupby("sym", sort=False)}
    for i in idx:
        sym, day = px.at[i, "sym"], px.at[i, "date"]
        d = by[sym]
        fut = d[d["date"] > day].head(60)
        if fut.empty or fut["date"].iloc[0] > day + pd.Timedelta(days=10):
            continue
        # chain-adjust to the entry day's price level: factor_k = pc_k / c_{k-1}
        f = (fut["pc"].values / np.r_[d.loc[i, "c"], fut["c"].values[:-1]])
        adj = np.cumprod(f)
        adj = adj / adj[0]
        o, h, l, c = (fut[k].values / adj for k in ("o", "h", "l", "c"))
        entry = o[0] * (1 + SLIP)
        stop, tgt = entry * 0.93, entry * 1.15
        exit_px, reason = c[-1], "TIME_STOP"
        for k in range(len(fut)):
            if l[k] <= stop:
                exit_px, reason = (min(stop, o[k]) if k else stop), "STOP"
                break
            if k and h[k] >= tgt:
                exit_px, reason = max(tgt, o[k]), "TARGET"
                break
        exit_px *= 1 - SLIP
        if reason == "TIME_STOP" and len(fut) < 60 and fut["date"].iloc[-1] < pd.Timestamp(END) - pd.Timedelta(days=5):
            reason = "DELISTED"  # bars ran out early: marked at the last close
        ret = (exit_px / entry - 1) - round_trip("CNC", 100_000, 100_000 * exit_px / entry) / 100_000
        out.append({"sym": sym, "signal": day, "ret": ret * 100, "reason": reason, "rank": px.at[i, "rank"]})
    return pd.DataFrame(out)


def stats(g: pd.DataFrame) -> pd.Series:
    return pd.Series({"trades": len(g), "avg_%": round(g.ret.mean(), 2), "t": round(g.ret.mean() / g.ret.std() * len(g) ** .5, 2),
                      "win_%": round((g.ret > 0).mean() * 100), "ex_best5_%": round(g.ret.sort_values().iloc[:-5].mean(), 2)})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-only", action="store_true")
    a = ap.parse_args()
    px = load()
    print(f"{px['date'].nunique()} sessions, {px['sym'].nunique()} symbols")
    if a.fetch_only:
        return 0
    px, idx = signals(px)
    t = simulate(px, idx)
    t = t[t["signal"] >= pd.Timestamp(2024, 1, 1)]
    members = {s.removesuffix(".NS") for s in md.universe()[0]}
    t["universe"] = np.where(t["sym"].isin(members), "today's Nifty 500", "not in today's Nifty 500")
    pd.set_option("display.width", 200)
    print("\nevery signal, 7 % stop / 15 % target, after charges (% per trade)")
    print(pd.DataFrame({"all NSE EQ": stats(t), **{k: stats(g) for k, g in t.groupby("universe")}}).T.to_string())
    pit = {f"top {n} by turnover then": stats(t[t["rank"] <= n]) for n in (200, 300, 500, 750)}
    print("\npoint-in-time universe (120-day turnover rank on the signal day, no look-ahead)")
    print(pd.DataFrame(pit).T.to_string())
    top = t[t["rank"] <= 500]
    print("\ntop 500 then, by year\n" + top.groupby(top.signal.dt.year).apply(stats).to_string())
    print("\ntop 500 then, split by today's membership\n" + top.groupby("universe").apply(stats).to_string())
    print("\nby year\n" + t.groupby([t.signal.dt.year, "universe"]).apply(stats).to_string())
    print("\nexit reasons\n" + pd.crosstab(t["universe"], t["reason"]).to_string())
    t.to_csv(CACHE.parent / "survivorship_trades.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
