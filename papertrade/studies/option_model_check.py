"""How close is the backtest's option model to real intraday option prices?

Kotak Neo has 1-minute history only for contracts still listed, so this checks the
NIFTY options listed today over the sessions they have traded. At 10:00, 12:00 and
14:30 each day it compares the real 1-minute close with the two backtest models:
- bhav_iv: Black-Scholes at the contract's own IV from its previous-session NSE close
- vix: Black-Scholes at the previous session's India VIX

Run: .venv/bin/python papertrade/studies/option_model_check.py [--from 2026-10-01 --to 2026-11-20]
"""
import argparse
import logging
from datetime import date, datetime, time

import pandas as pd

from experiment import market_data as md
from papertrade import neo
from papertrade.backtest import bs_price, implied_vol
from papertrade.fno_research import nifty_fo

TIMES = (time(10, 0), time(12, 0), time(14, 30))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="a", default="2026-10-01")
    ap.add_argument("--to", dest="b", default="2026-11-20")
    args = ap.parse_args()
    a, b = date.fromisoformat(args.a), date.fromisoformat(args.b)
    logging.disable(logging.WARNING)

    nd = neo.NeoData(neo.consumer_key())
    bench = md.benchmark("^NSEI", a - pd.Timedelta(days=30), b)
    days = [d.date() for d in md.trading_days(bench) if a <= d.date() <= b]
    prev_of = {d.date(): p.date() for p, d in zip(md.trading_days(bench)[:-1], md.trading_days(bench)[1:])}
    fo = nifty_fo(sorted(set(days) | {prev_of[d] for d in days if d in prev_of}))
    vix = md.benchmark("^INDIAVIX", a - pd.Timedelta(days=30), b)["Close"].astype(float)
    close = bench["Close"].astype(float)
    spot_1m = nd.candles("NIFTY", datetime.combine(a, time(9, 15)), datetime.combine(b, time(15, 30)), "minute")

    # listed contracts: nearest 3 expiries, strikes within +/-4 % of spot, every 100 points
    spot_now = float(spot_1m["c"].iloc[-1])
    rows = []
    for e in nd.expiries()[:3] + [x for x in nd.expiries() if x.month == 12 and x.day > 24][:1]:
        for k in range(int(spot_now * 0.96 / 100) * 100, int(spot_now * 1.04 / 100) * 100 + 1, 200):
            for right in ("CE", "PE"):
                c = nd.contract("NIFTY", e, k, right)
                if not c:
                    continue
                try:
                    real = nd.candles(c["symbol"], datetime.combine(a, time(9, 15)), datetime.combine(b, time(15, 30)),
                                      "minute")
                except Exception as exc:
                    print("skip", c["symbol"], exc)
                    continue
                for d in days:
                    p = prev_of.get(d)
                    if p not in fo or pd.Timestamp(p) not in close.index:
                        continue
                    ch = fo[p]
                    row = ch[(ch.expiry == pd.Timestamp(e)) & (ch.strike == k) & (ch.type == right) & (ch.volume > 0)]
                    yrs_prev = (datetime.combine(e, time(15, 30)) - datetime.combine(p, time(15, 30))).total_seconds() \
                        / (365 * 86400)
                    iv = implied_vol(float(row.close.iloc[0]), float(close[pd.Timestamp(p)]), k, yrs_prev, right) \
                        if not row.empty else None
                    v = vix[vix.index < pd.Timestamp(d)]
                    for tt in TIMES:
                        t = datetime.combine(d, tt)
                        if t not in real.index or t not in spot_1m.index or not iv:
                            continue
                        s, yrs = float(spot_1m.at[t, "c"]), (datetime.combine(e, time(15, 30)) - t).total_seconds() \
                            / (365 * 86400)
                        rows.append({"day": d, "time": tt, "symbol": c["symbol"], "dte": (e - d).days,
                                     "moneyness_%": round((k / s - 1) * 100 * (1 if right == "CE" else -1), 2),
                                     "real": float(real.at[t, "c"]),
                                     "bhav_iv": bs_price(s, k, yrs, iv, right),
                                     "vix": bs_price(s, k, yrs, float(v.iloc[-1]) / 100, right)})
    df = pd.DataFrame(rows)
    df = df[df.real >= 5]  # % errors on near-zero premiums are meaningless
    out = []
    for name in ("bhav_iv", "vix"):
        err = (df[name] / df.real - 1) * 100
        for grp, g in [("all", df)] + [(f"{lo}-{hi} DTE", df[(df.dte >= lo) & (df.dte <= hi)])
                                       for lo, hi in ((0, 7), (8, 21), (22, 60))]:
            e = err.loc[g.index]
            if len(e):
                out.append({"model": name, "group": grp, "n": len(e), "median_err_%": round(e.median(), 1),
                            "median_abs_err_%": round(e.abs().median(), 1), "p90_abs_err_%": round(e.abs().quantile(.9), 1),
                            "median_abs_err_pts": round((g[name] - g.real).abs().median(), 1)})
    print(f"{df.symbol.nunique()} contracts, {len(df)} price checks, {a}..{b}")
    print(pd.DataFrame(out).to_string(index=False))


if __name__ == "__main__":
    main()
