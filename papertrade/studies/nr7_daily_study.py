"""What separates daily NIFTY NR7 signals that run from the ones that fizzle?

Signals follow the TradingView "Master NR7" script: range == lowest range of 7 bars,
5-bar cooldown. Each signal is traded the script's way: buy a break of the NR7 high or
sell a break of its low within the next 4 bars, stop at the other side, target 2R.
Daily bars only, so if stop and target fall in the same bar the stop is assumed.

For every signal it records what was known at the signal close: trend, VIX, range
compression, NIFTY futures OI / PCR (NSE F&O bhavcopy) and FII / client index-futures
positioning (NSE participant-wise OI), and checks which of them line up with good trades,
split in-sample (to 2024) / out-of-sample (2025+).

Run: PYTHONPATH=. .venv/bin/python papertrade/studies/nr7_daily_study.py [--fetch-only]
"""
import argparse
import io
import logging
import time as _time
from datetime import date

import numpy as np
import pandas as pd

from experiment import market_data as md
from papertrade import news
from papertrade.core import CACHE_DIR
from papertrade.fno_research import nifty_fo

log = logging.getLogger("nr7")
WINDOW, RR, HOLD, COOLDOWN = 4, 2.0, 10, 5
POS_START = date(2023, 1, 2)  # F&O bhavcopy cache starts here


def participant_oi(d: date) -> pd.DataFrame | None:
    """NSE participant-wise OI (contracts) for one session, cached; None on holidays."""
    p = CACHE_DIR / "nse" / "participant" / f"{d}.csv"
    if p.exists():
        df = pd.read_csv(p, index_col=0)
        return None if df.empty else df
    url = f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{d:%d%m%Y}.csv"
    try:
        raw = pd.read_csv(io.StringIO(news._get(url, retries=2).text), skiprows=1)
        raw.columns = [c.strip() for c in raw.columns]
        df = raw.set_index("Client Type").drop(index="TOTAL", errors="ignore").astype(float)
    except Exception as e:
        log.warning("participant OI %s unavailable: %s", d, e)
        df = pd.DataFrame()
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(p)
    _time.sleep(0.4)
    return None if df.empty else df


def signals(b: pd.DataFrame) -> list[int]:
    rng = b.High - b.Low
    nr7 = (rng == rng.rolling(7).min()).to_numpy()
    out, last = [], -99
    for i, v in enumerate(nr7):
        if v and i - last >= COOLDOWN:
            out.append(i)
            last = i
    return out


def trade(b: pd.DataFrame, i: int) -> dict:
    """Break of the NR7 high/low within WINDOW bars, stop at the other side, RR target."""
    hi, lo = b.High.iloc[i], b.Low.iloc[i]
    risk = hi - lo
    for j in range(i + 1, min(i + 1 + WINDOW, len(b))):
        o, h, l = b.Open.iloc[j], b.High.iloc[j], b.Low.iloc[j]
        up, dn = h > hi, l < lo
        if up and dn:  # both sides in one bar: the open side first if it gapped, else unknown
            if o > hi:
                dn = False
            elif o < lo:
                up = False
            else:
                return {"side": "both", "r": np.nan, "mfe": np.nan, "entry_bar": j - i}
        if not (up or dn):
            continue
        side = 1 if up else -1
        entry = max(o, hi) if up else min(o, lo)  # gap through the level fills at the open
        stop, tgt = (lo, hi + risk * RR) if up else (hi, lo - risk * RR)
        mfe, r = 0.0, None
        for k in range(j, min(j + HOLD, len(b))):
            h, l, c = b.High.iloc[k], b.Low.iloc[k], b.Close.iloc[k]
            mfe = max(mfe, ((h - entry) if up else (entry - l)) / risk)
            hit_stop = (l <= stop) if up else (h >= stop)
            if k == j:  # on the entry bar only count the stop if price went back through the far side
                hit_stop = (l < lo) if up else (h > hi)
            if hit_stop:
                r = (stop - entry) / risk * side
                break
            if (h >= tgt) if up else (l <= tgt):
                r = RR
                break
        if r is None:
            r = (b.Close.iloc[k] - entry) / risk * side
        fwd = b.Close.iloc[min(j + 5, len(b) - 1)] / entry - 1
        return {"side": "long" if up else "short", "r": r, "mfe": mfe, "entry_bar": j - i,
                "fwd5_%": fwd * 100 * side}
    return {"side": "none", "r": np.nan, "mfe": np.nan, "entry_bar": np.nan}


def features(b: pd.DataFrame, vix: pd.Series) -> pd.DataFrame:
    c, rng = b.Close, b.High - b.Low
    atr = pd.concat([rng, (b.High - c.shift()).abs(), (b.Low - c.shift()).abs()], axis=1).max(axis=1).rolling(14).mean()
    f = pd.DataFrame(index=b.index)
    f["vs_ema20_%"] = (c / c.ewm(span=20).mean() - 1) * 100
    f["vs_ema50_%"] = (c / c.ewm(span=50).mean() - 1) * 100
    f["vs_ema200_%"] = (c / c.ewm(span=200).mean() - 1) * 100
    f["ret5_%"] = c.pct_change(5) * 100
    f["ret20_%"] = c.pct_change(20) * 100
    f["range_atr"] = rng / atr
    f["inside"] = ((b.High <= b.High.shift()) & (b.Low >= b.Low.shift())).astype(int)
    f["close_loc"] = (c - b.Low) / rng.replace(0, np.nan)
    f["atr_%"] = atr / c * 100
    f["atr_vs_60"] = atr / atr.rolling(60).mean()
    v = vix.reindex(b.index).ffill()
    f["vix"] = v
    f["vix_chg5"] = v - v.shift(5)
    f["dow"] = b.index.dayofweek
    return f


def positioning(days: list[pd.Timestamp]) -> pd.DataFrame:
    fo = nifty_fo([d.date() for d in days])
    rows = {}
    for d in days:
        ch = fo.get(d.date())
        po = participant_oi(d.date())
        row = {}
        if ch is not None and not ch.empty:
            fut = ch[ch.type == "FUT"]
            opt = ch[ch.type != "FUT"]
            row["fut_oi"] = fut.oi.sum()
            near = opt[opt.expiry == opt.expiry.min()]
            row["pcr_near"] = near[near.type == "PE"].oi.sum() / max(near[near.type == "CE"].oi.sum(), 1)
            row["pcr_all"] = opt[opt.type == "PE"].oi.sum() / max(opt[opt.type == "CE"].oi.sum(), 1)
            if not fut.empty:
                row["fut_px"] = fut.sort_values("expiry").close.iloc[0]
        if po is not None:
            for who in ("FII", "Client", "Pro"):
                if who in po.index:
                    lng, sht = po.at[who, "Future Index Long"], po.at[who, "Future Index Short"]
                    row[f"{who.lower()}_fut_long%"] = lng / (lng + sht) * 100
                    row[f"{who.lower()}_fut_net"] = lng - sht
                    cl, pl = po.at[who, "Option Index Call Long"], po.at[who, "Option Index Put Long"]
                    cs, ps = po.at[who, "Option Index Call Short"], po.at[who, "Option Index Put Short"]
                    row[f"{who.lower()}_opt_net"] = (cl - cs) - (pl - ps)  # + = bullish option book
        rows[d] = row
    p = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    for col in ("fut_oi", "fii_fut_net", "client_fut_net", "fii_opt_net"):
        if col in p:
            p[col + "_chg5"] = p[col] - p[col].shift(5)
    p["fii_fut_long%_chg5"] = p["fii_fut_long%"] - p["fii_fut_long%"].shift(5)
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-only", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("papertrade").setLevel(logging.WARNING)

    b = md.benchmark("^NSEI", "2007-01-01", date.today())[["Open", "High", "Low", "Close"]].astype(float)
    vix = md.benchmark("^INDIAVIX", "2007-01-01", date.today())["Close"].astype(float)
    pos_days = [d for d in b.index if d.date() >= POS_START]
    if args.fetch_only:
        for i, d in enumerate(pos_days):
            participant_oi(d.date())
            if i % 100 == 0:
                log.info("participant OI %d / %d", i, len(pos_days))
        return

    f = features(b, vix)
    pos = positioning(pos_days)
    rows = []
    for i in signals(b):
        d = b.index[i]
        rows.append({"date": d, **trade(b, i), **f.loc[d].to_dict(),
                     **(pos.loc[d].to_dict() if d in pos.index else {})})
    s = pd.DataFrame(rows).set_index("date")
    s.to_csv(CACHE_DIR / "nr7_daily_signals.csv")
    report(b, f, s)


def _summ(g: pd.DataFrame) -> dict:
    r = g.r.dropna()
    return {"n": len(r), "win%": round((r > 0).mean() * 100, 0) if len(r) else np.nan,
            "hit2R%": round((r >= RR).mean() * 100, 0) if len(r) else np.nan,
            "avgR": round(r.mean(), 2) if len(r) else np.nan,
            "PF": round(r[r > 0].sum() / -r[r < 0].sum(), 2) if (r < 0).any() else np.nan}


def report(b, f, s):
    t = s[s.side.isin(["long", "short"])]
    print(f"\n{len(s)} NR7 signals {s.index[0].date()}..{s.index[-1].date()}; "
          f"{len(t)} triggered, {(s.side == 'none').sum()} no break, {(s.side == 'both').sum()} both-sides bar")

    # 1. does NR7 precede bigger moves than an ordinary day?
    c = b.Close
    move5 = (c.shift(-5) / c - 1).abs() * 100 / f["atr_%"]
    nr_idx = s.index
    print("\n|5-day move| in ATRs after the signal close:  NR7 %.2f  vs all days %.2f  (median %.2f vs %.2f)"
          % (move5.loc[nr_idx].mean(), move5.mean(), move5.loc[nr_idx].median(), move5.median()))

    print("\nTrades as the script draws them (stop = other side, target 2R, max 10 bars):")
    out = {"all": _summ(t), "long": _summ(t[t.side == "long"]), "short": _summ(t[t.side == "short"])}
    for era, g in (("2008-2024", t[t.index.year <= 2024]), ("2025-2026", t[t.index.year >= 2025])):
        out[era] = _summ(g)
    print(pd.DataFrame(out).T.to_string())

    # 2. which features line up with a good trade? Long and short separately, IS vs OOS
    feats = [c for c in s.columns if c not in ("side", "r", "mfe", "entry_bar", "fwd5_%", "fut_px", "fut_oi",
                                                "fii_fut_net", "client_fut_net", "pro_fut_net", "fii_opt_net",
                                                "client_opt_net", "pro_opt_net", "dow")]
    print("\nRank correlation of feature with trade R (IS = to 2024, OOS = 2025+; positioning data from 2023):")
    res = []
    for side in ("long", "short"):
        g = t[t.side == side]
        for col in feats:
            x = g[[col, "r"]].dropna()
            if len(x) < 15:
                continue
            ins, oos = x[x.index.year <= 2024], x[x.index.year >= 2025]
            res.append({"side": side, "feature": col, "n": len(x),
                        "rho_all": round(x[col].corr(x.r, method="spearman"), 2),
                        "rho_IS": round(ins[col].corr(ins.r, method="spearman"), 2) if len(ins) > 8 else np.nan,
                        "rho_OOS": round(oos[col].corr(oos.r, method="spearman"), 2) if len(oos) > 8 else np.nan})
    print(pd.DataFrame(res).sort_values(["side", "rho_all"]).to_string(index=False))

    print("\nThe examples:")
    cols = ["side", "r", "mfe", "entry_bar", "vs_ema20_%", "vs_ema50_%", "ret5_%", "range_atr", "inside",
            "close_loc", "vix", "vix_chg5", "pcr_near", "fii_fut_long%", "fii_fut_long%_chg5",
            "fii_fut_net_chg5", "client_fut_net_chg5", "fut_oi_chg5"]
    print(s.loc["2026-01-01":, [c for c in cols if c in s]].round(2).to_string())


if __name__ == "__main__":
    main()
