"""Sizing and survival: how many slots, does the SMA200 filter or a drawdown brake help, and
what happens with worse fills or a smaller edge than the backtest found.

    .venv/bin/python papertrade/studies/risk_report.py bt_risk bt_risk_slip25

Equity is end-of-day marked to market. The bootstrap resamples 3-month blocks of daily
returns 5,000 times over a 3-year horizon; "half edge" subtracts half of each variant's mean
daily return first, i.e. what if the true edge is half what the backtest measured.
"""
import json
import sys

import numpy as np
import pandas as pd

RUNS = sys.argv[1:] or ["bt_risk", "bt_risk_slip25"]
N_SIM, BLOCK, DAYS = 5000, 63, 756


def curves(label: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    d = f"papertrade/ledger/backtests/{label}"
    eq = pd.DataFrame([json.loads(x) for x in open(f"{d}/backtest/equity.jsonl")])
    eq = eq.drop_duplicates(["date", "strategy"], keep="last").pivot(index="date", columns="strategy", values="equity")
    t = pd.DataFrame([json.loads(x) for x in open(f"{d}/backtest/trades.jsonl")])
    return eq.sort_index(), t


def boot(r: np.ndarray, rng) -> tuple[float, float, float]:
    """P(max drawdown worse than -30 %), P(losing money), median final multiple, over 3 years."""
    n = len(r)
    starts = rng.integers(0, n - BLOCK, size=(N_SIM, DAYS // BLOCK + 1))
    paths = np.concatenate([r[s[:, None] + np.arange(BLOCK)] for s in starts.T], axis=1)[:, :DAYS]
    eq = np.cumprod(1 + paths, axis=1)
    dd = (eq / np.maximum.accumulate(eq, axis=1) - 1).min(axis=1)
    return (dd < -0.30).mean() * 100, (eq[:, -1] < 1).mean() * 100, float(np.median(eq[:, -1]))


def main() -> int:
    rng = np.random.default_rng(7)
    rows = []
    for label in RUNS:
        eq, t = curves(label)
        for s in eq.columns:
            e = eq[s].dropna()
            r = e.pct_change().dropna().values
            g = t[t.strategy == s]
            yrs = {y: (e[e.index.str[:4] == y].iloc[-1] / (e[e.index.str[:4] < y].iloc[-1] if (e.index.str[:4] < y).any()
                                                         else e.iloc[0]) - 1) * 100 for y in ("2024", "2025", "2026")}
            monthly = e.groupby(e.index.str[:7]).last().pct_change().dropna()
            p30, ploss, med = boot(r, rng)
            h30, hloss, hmed = boot(r - r.mean() / 2, rng)
            rows.append({"run": "slip 25 bps" if "slip" in label else "slip 5 bps", "variant": s.removeprefix("gap_50k_"),
                         "trades": len(g), "return_%": round((e.iloc[-1] / e.iloc[0] - 1) * 100, 1),
                         "maxDD_%": round((e / e.cummax() - 1).min() * 100, 1),
                         "worst_month_%": round(monthly.min() * 100, 1),
                         **{f"y{y[2:]}": round(v, 1) for y, v in yrs.items()},
                         "P(DD<-30%)": round(p30), "P(loss)": round(ploss), "median_x": round(med, 2),
                         "half_edge P(DD<-30%)": round(h30), "half_edge P(loss)": round(hloss),
                         "half_edge median_x": round(hmed, 2)})
    pd.set_option("display.width", 260)
    out = pd.DataFrame(rows)
    print(out.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
