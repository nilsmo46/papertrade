"""Do FII cash flows, FII derivatives buying and NIFTY futures volume pick the good NR7 breakouts?

Data (all cached under cache/nse/):
- FPI equity cash flow (stock exchange route, Rs cr): NSDL daily-trends archive, one month per
  request. NSDL's reporting date D covers trades confirmed up to D-1, so it is known by D's close.
- FII index/NIFTY futures and index options buy/sell value (Rs cr): NSE fii_stats_DD-Mon-YYYY.xls.
- NIFTY futures volume: NSE F&O bhavcopy (fno_research.nifty_fo).
DII cash history is not published in an archive (NSE's API serves only the latest day), so it is
not tested.

Each feature is turned into "agrees with the breakout side" and the trades from
nr7_minute_replay.trade1m are split on it, 2023-25 against 2026. A second check asks whether the
feature predicts the next session's NIFTY move on its own, 2015+ for the NSDL flow.

Run: PYTHONPATH=. .venv/bin/python papertrade/studies/nr7_flows.py
"""
import html
import io
import logging
import re
from datetime import date

import numpy as np
import pandas as pd
import requests

from experiment import market_data as md
from papertrade import news
from papertrade.core import CACHE_DIR
from papertrade.fno_research import nifty_fo

log = logging.getLogger(__name__)
NSDL = "https://www.fpi.nsdl.co.in/web/Reports/Archive.aspx"


def _num(x) -> float:
    x = str(x).replace(",", "").strip()
    return -float(x[1:-1]) if x.startswith("(") else float(x)


def nsdl_month(asof: date) -> pd.DataFrame | None:
    """FPI equity stock-exchange flow for every reporting date of asof's month up to asof."""
    p = CACHE_DIR / "nse" / "nsdl" / f"{asof:%Y-%m}.csv"
    if p.exists():
        return pd.read_csv(p, parse_dates=["date"])
    s = requests.Session()
    s.headers.update(news.HEADERS)
    try:
        h = s.get(NSDL, timeout=40).text
        form = {k: html.unescape(v) for k, v in
                re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', h)}
        form.update({"__EVENTTARGET": "btnSubmit1", "txtDate": f"{asof:%d-%b-%Y}", "hdnDate": f"{asof:%d-%b-%Y}"})
        t = max(pd.read_html(io.StringIO(s.post(NSDL, data=form, timeout=60).text)), key=len)
    except Exception as e:
        log.warning("NSDL %s unavailable: %s", asof, e)
        return None
    t = t.iloc[:, :6]
    t.columns = ["date", "kind", "route", "buy", "sell", "net"]
    t = t[(t.kind == "Equity") & (t.route == "Stock Exchange")]
    out = pd.DataFrame({"date": pd.to_datetime(t.date, format="%d-%b-%Y", errors="coerce"), "fpi_cash": t.net.map(_num)}).dropna()  # drops the month-total row
    if asof < date.today().replace(day=1):  # the current month is still filling in
        p.parent.mkdir(parents=True, exist_ok=True)
        out.to_csv(p, index=False)
    return out


def fpi_cash(a: date, b: date) -> pd.Series:
    months = pd.period_range(a, b, freq="M")
    parts = [nsdl_month(min(m.end_time.date(), b)) for m in months]
    df = pd.concat([x for x in parts if x is not None]).drop_duplicates("date")
    return df.set_index("date").fpi_cash.sort_index()


def fii_stats(d: date) -> dict | None:
    """FII buy-minus-sell value (Rs cr) in index futures, NIFTY futures and index options."""
    p = CACHE_DIR / "nse" / "fii_stats" / f"{d}.csv"
    if p.exists():
        return pd.read_csv(p).iloc[0].to_dict()
    try:
        x = pd.read_excel(io.BytesIO(news._get(
            f"https://nsearchives.nseindia.com/content/fo/fii_stats_{d:%d-%b-%Y}.xls", retries=2).content), header=None)
    except Exception as e:
        log.warning("fii_stats %s unavailable: %s", d, e)
        return None
    x = x.set_index(x[0].astype(str).str.strip())
    row = {k: float(x.at[name, 2]) - float(x.at[name, 4]) for k, name in
           (("fii_idx_fut", "INDEX FUTURES"), ("fii_nifty_fut", "NIFTY FUTURES"), ("fii_idx_opt", "INDEX OPTIONS"))}
    p.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([row]).to_csv(p, index=False)
    return row


def features(days: list[pd.Timestamp]) -> pd.DataFrame:
    rows = {d: fii_stats(d.date()) or {} for d in days}
    f = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    fo = nifty_fo([d.date() for d in days])
    f["fut_vol"] = pd.Series({d: fo[d.date()].query("type == 'FUT'").volume.sum() for d in days if d.date() in fo})
    f["fut_vol_x20"] = f.fut_vol / f.fut_vol.rolling(20).mean().shift(1)
    cash = fpi_cash(days[0].date(), days[-1].date())
    f["fpi_cash"] = cash.reindex(f.index, method="ffill")
    for c in ("fpi_cash", "fii_idx_fut", "fii_idx_opt"):
        f[c + "_5d"] = f[c].rolling(5).sum()
    return f


def split(t: pd.DataFrame, col: str, label: str):
    for name, g in (("every day", t), ("NR7", t[t.nr7])):
        for era, gg in (("2023-25", g[g.index.year <= 2025]), ("2026", g[g.index.year == 2026])):
            a, b = gg[gg[col]].r, gg[~gg[col]].r
            print(f"{label:28s} {name:9s} {era}: agree n={len(a):3d} avgR={a.mean():5.2f} | "
                  f"disagree n={len(b):3d} avgR={b.mean():5.2f}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("papertrade").setLevel(logging.WARNING)
    from papertrade.studies import nr7_minute_replay as rp  # loads the 1-minute data

    rows = []
    for i in range(7, len(rp.d) - 1):
        x = rp.trade1m(i)
        if x:
            rows.append({"date": rp.d.index[i], "side": x[0], "r": x[1], "nr7": i in rp.nr})
    t = pd.DataFrame(rows).set_index("date")
    f = features(list(rp.d.index))
    t = t.join(f)
    print(f"trades {len(t)}, NR7 {t.nr7.sum()}; fpi_cash known on {t.fpi_cash.notna().sum()}, "
          f"fii_stats on {t.fii_idx_fut.notna().sum()}, fut volume on {t.fut_vol_x20.notna().sum()}\n")
    for col in ("fpi_cash", "fpi_cash_5d", "fii_idx_fut", "fii_idx_fut_5d", "fii_nifty_fut", "fii_idx_opt_5d"):
        t["_agree"] = np.sign(t[col]) == t.side
        split(t[t[col].notna()], "_agree", f"{col} with side")
    t["_agree"] = t.fut_vol_x20 > 1.2
    split(t[t.fut_vol_x20.notna()], "_agree", "fut volume > 1.2x 20d avg")

    print("\nDoes the feature alone call the next session? (share of days its sign matches next close-to-close)")
    bench = md.benchmark("^NSEI", date(2014, 12, 1), date.today())
    nxt = np.sign(bench.Close.astype(float).pct_change().shift(-1))
    cash = fpi_cash(date(2015, 1, 1), date.today())
    long = pd.DataFrame({"fpi_cash": cash.reindex(nxt.index, method="ffill"), "next": nxt}).dropna()
    long["fpi_cash_5d"] = long.fpi_cash.rolling(5).sum()
    allf = f.join(nxt.rename("next")).dropna(subset=["next"])
    for name, df, cols in (("NSDL 2015+", long, ("fpi_cash", "fpi_cash_5d")),
                           ("2023-11+", allf, ("fpi_cash", "fii_idx_fut", "fii_nifty_fut", "fii_idx_opt", "fii_idx_fut_5d"))):
        for c in cols:
            g = df[df[c].notna() & (df[c] != 0)]
            for era, gg in (("to 2024", g[g.index.year <= 2024]), ("2025+", g[g.index.year >= 2025])):
                if len(gg):
                    print(f"{name:10s} {c:16s} {era}: n={len(gg):4d} hit%={(np.sign(gg[c]) == gg.next).mean()*100:4.1f}")


if __name__ == "__main__":
    main()
