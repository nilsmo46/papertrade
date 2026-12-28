"""Replay the daily NR7 breakout on Kotak 1-minute NIFTY so the order of stop and target
inside a day is exact, and gaps through the stop are priced at the open.

Daily-bar scoring (nr7_daily_study.py) is optimistic: it caps gap losses at -1R and books
the full 2R on gap entries. On the same days the 1-minute replay turns NR7 from PF ~1.3
into PF ~0.7. Cost: 3 index points per round trip.

Run: PYTHONPATH=. .venv/bin/python papertrade/studies/nr7_minute_replay.py
"""
import logging; logging.disable(logging.WARNING)
from datetime import datetime
from papertrade.core import CACHE_DIR
import numpy as np, pandas as pd
from papertrade import neo
from papertrade.studies import nr7_daily_study as s
P = CACHE_DIR / "nifty_1m_2023-11_2026-11.pkl"
if P.exists(): m = pd.read_pickle(P)
else:
    m = neo.NeoData(neo.consumer_key()).candles("NIFTY", datetime(2023,11,20,9,15), datetime(2026,11,24,15,30), "minute")
    m.to_pickle(P)
m = m.between_time("09:15","15:29")
m["o"] = m.o.clip(m.l, m.h)  # Kotak 09:15 opens sometimes print outside the bar
d = m.groupby(m.index.date).agg(Open=("o","first"),High=("h","max"),Low=("l","min"),Close=("c","last"))
d.index = pd.to_datetime(d.index)
print("dropped", d[d.High-d.Low < 20].index.date); d = d[d.High-d.Low >= 20]
print("1m days", len(d), d.index[0].date(), d.index[-1].date())
days = {k: g for k, g in m.groupby(m.index.date)}

def trade1m(i, rr=2.0, window=4, hold=10, cost_pts=3.0):
    hi, lo = d.High.iloc[i], d.Low.iloc[i]; R = hi-lo
    side = None
    for j in range(i+1, min(i+1+window, len(d))):
        for t, row in days[d.index[j].date()].iterrows():
            if row.h > hi: side, entry = 1, max(row.o, hi); break
            if row.l < lo: side, entry = -1, min(row.o, lo); break
        if side: break
    if not side: return None
    stop = lo if side==1 else hi; tgt = (hi + rr*R) if side==1 else (lo - rr*R)  # the script draws fixed levels
    started = False
    for k in range(j, min(j+hold, len(d))):
        for t, row in days[d.index[k].date()].iterrows():
            if not started:
                if (side==1 and row.h > hi) or (side==-1 and row.l < lo): started = True
                else: continue
            if (side==1 and row.l <= stop) or (side==-1 and row.h >= stop):
                px = min(row.o, stop) if side==1 else max(row.o, stop); return side, (px-entry)*side/R - cost_pts/R, d.index[j]
            if (side==1 and row.h >= tgt) or (side==-1 and row.l <= tgt):
                return side, (tgt-entry)*side/R - cost_pts/R, d.index[j]
    return side, (d.Close.iloc[k]-entry)*side/R - cost_pts/R, d.index[j]

def summ(name, res):
    r = pd.Series([x[1] for x in res if x])
    print(f"{name:16s} n={len(r):4d} win%={(r>0).mean()*100:4.0f} avgR={r.mean():5.2f} PF={r[r>0].sum()/-r[r<0].sum():4.2f}  sumR={r.sum():6.1f}")
nr = s.signals(d.rename(columns=str))
nr = [i for i in nr if i < len(d)-1]


def main():
    summ("NR7 (1m exact)", [trade1m(i) for i in nr])
    summ("every day", [trade1m(i) for i in range(7, len(d)-1)])
    rng = d.High-d.Low
    summ("narrow non-NR7", [trade1m(i) for i in range(20, len(d)-1) if rng.iloc[i] < rng.rolling(20).median().iloc[i]*0.8 and i not in nr])
    for rr in (1.0, 1.5, 3.0):
        summ(f"NR7 rr={rr}", [trade1m(i, rr=rr) for i in nr])
    print("\nExamples:")
    for ds in ("2026-09-18","2026-10-07","2026-10-27"):
        i = d.index.get_loc(pd.Timestamp(ds)); x = trade1m(i)
        print(ds, "hi", d.High.iloc[i], "lo", d.Low.iloc[i], "->", "long" if x[0]==1 else "short", "entered", x[2].date(), "R=%.2f" % x[1])
    print("\nDaily-bar scoring vs 1-minute, same Kotak bars, NR7 signals:")
    rows = []
    for i in nr:
        a, x = s.trade(d, i), trade1m(i, cost_pts=0)
        if x: rows.append({"date": d.index[i].date(), "daily_side": a["side"], "daily_r": a["r"], "1m_side": "long" if x[0]==1 else "short", "1m_r": round(x[1],2)})
    c = pd.DataFrame(rows); c["diff"] = (c.daily_r - c["1m_r"]).round(2)
    print("mean daily R %.2f, mean 1m R %.2f" % (c.daily_r.mean(), c["1m_r"].mean()))
    print(c[c["diff"].abs() > 0.3].to_string(index=False))
    print("\nDo positioning features filter the breakout (1m exact, every day and NR7 only)?")
    pos = s.positioning(list(d.index))
    rows = []
    for i in range(7, len(d)-1):
        x = trade1m(i)
        if x: rows.append({"date": d.index[i], "side": x[0], "r": x[1], "nr7": i in nr})
    t = pd.DataFrame(rows).set_index("date").join(pos)
    t["fii_with"] = np.sign(t["fii_fut_long%_chg5"]) == t.side       # FIIs adding longs and we go long (or vice versa)
    t["pcr_with"] = np.where(t.side == 1, t.pcr_near > 1.0, t.pcr_near < 0.8)
    t["client_against"] = np.sign(t["client_fut_net_chg5"]) == -t.side
    for col in ("fii_with", "pcr_with", "client_against"):
        for name, g in (("every day", t), ("NR7", t[t.nr7])):
            for era, gg in (("2023-25", g[g.index.year <= 2025]), ("2026", g[g.index.year == 2026])):
                a, b_ = gg[gg[col]].r, gg[~gg[col]].r
                print(f"{col:15s} {name:9s} {era}: with n={len(a):3d} avgR={a.mean():5.2f} | without n={len(b_):3d} avgR={b_.mean():5.2f}")


if __name__ == "__main__":
    main()
