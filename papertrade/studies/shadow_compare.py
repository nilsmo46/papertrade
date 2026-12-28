"""Paper vs backtest, trade by trade: did the live engine do what the backtest says it should have?
Replays config.json from the month start to today through the backtest on the same broker feed,
then matches trades on (strategy, symbol, direction, entry day).

    .venv/bin/python papertrade/studies/shadow_compare.py [--start 2026-11-25] [--end today] [--no-replay]

Options strategies are priced by a model in the backtest and by real quotes live, so their
fills differ by design; read their rows for "same trade taken", not for price.
"""
import argparse
import logging
import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experiment.core import Ledger  # noqa: E402
from papertrade import backtest  # noqa: E402
from papertrade.core import ledger, load_config  # noqa: E402
from papertrade.data import HybridData  # noqa: E402

LABEL = "shadow_month"
ENTRY_TOL_BPS = 20  # pass line: live entry within 0.2 % of the backtest's


def key(t: pd.DataFrame) -> pd.DataFrame:
    """The model names options NIFTY<yymmdd><strike>CE, Neo NIFTY<yy><m><dd><strike>CE: match on strike + right."""
    opt = t["symbol"].str.extract(r"^(NIFTY)\w*?(\d{5}(?:CE|PE))$")
    sym = (opt[0] + " " + opt[1]).where(opt[1].notna(), t["symbol"])
    return t.assign(day=t["entry_ts"].astype(str).str[:10], symbol=sym)


def compare(live: pd.DataFrame, bt: pd.DataFrame) -> pd.DataFrame:
    on = ["strategy", "symbol", "direction", "day"]
    cols = on + ["entry_ts", "entry", "exit_ts", "exit", "reason", "net_pnl"]
    m = key(live)[cols].merge(key(bt)[cols], on=on, how="outer", suffixes=("_live", "_bt"), indicator=True)
    m["match"] = m["_merge"].map({"both": "both", "left_only": "live only", "right_only": "backtest only"})
    sign = m["direction"].map({"LONG": 1, "SHORT": -1})
    m["entry_bps"] = ((m["entry_live"] / m["entry_bt"] - 1) * 10_000 * sign).round(1)  # + = live paid worse
    m["exit_bps"] = ((m["exit_bt"] / m["exit_live"] - 1) * 10_000 * sign).round(1)  # + = live got worse
    # swing names get only daily bars in the backtest, so their exits carry the 09:15 stamp: compare reason + price
    reason = lambda r: r.fillna("").str.replace("_SAME_BAR", "")  # noqa: E731
    m["same_exit"] = (reason(m["reason_live"]) == reason(m["reason_bt"])) & (m["exit_bps"].abs() <= ENTRY_TOL_BPS)
    m["pnl_gap"] = (m["net_pnl_live"].fillna(0) - m["net_pnl_bt"].fillna(0)).round(0)
    return m.drop(columns="_merge").sort_values(["day", "strategy", "symbol"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-11-25")
    ap.add_argument("--end", default=str(date.today()))
    ap.add_argument("--no-replay", action="store_true", help="reuse the last shadow backtest")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    cfg = load_config()
    if not a.no_replay:
        feed = HybridData(source=cfg["data_source"]).feed
        backtest.run(cfg, date.fromisoformat(a.start), date.fromisoformat(a.end), LABEL, kite=feed, force=True)
    bt = pd.DataFrame(Ledger("backtest", root=backtest.BT_ROOT / LABEL).read("trades"))
    live = pd.DataFrame(ledger().read("trades"))
    live = live[(live["entry_ts"].astype(str).str[:10] >= a.start) & (live["entry_ts"].astype(str).str[:10] <= a.end)]
    if live.empty and bt.empty:
        print("no trades either side")
        return 0
    m = compare(live, bt)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 30)
    show = ["day", "strategy", "symbol", "direction", "match", "entry_live", "entry_bt", "entry_bps",
            "reason_live", "reason_bt", "exit_ts_live", "exit_ts_bt", "exit_bps", "net_pnl_live", "net_pnl_bt", "pnl_gap"]
    print(m[show].to_string(index=False))

    both = m[m["match"] == "both"]
    cash = both[~both["symbol"].str.startswith("NIFTY ")]
    print(f"\ntrades: live {len(live)}, backtest {len(bt)}, both {len(both)}, "
          f"live only {int((m['match'] == 'live only').sum())}, backtest only {int((m['match'] == 'backtest only').sum())}")
    if not cash.empty:
        within = (cash["entry_bps"].abs() <= ENTRY_TOL_BPS).mean() * 100
        print(f"cash entries: median {cash['entry_bps'].median():+.1f} bps, {within:.0f} % within {ENTRY_TOL_BPS} bps; "
              f"same exit (reason, price within tolerance) {cash['same_exit'].mean() * 100:.0f} %")
    by = m.groupby("strategy")[["net_pnl_live", "net_pnl_bt"]].sum().round(0)
    by["gap"] = by["net_pnl_live"] - by["net_pnl_bt"]
    print("\nP&L by strategy (net, ₹)\n" + by.to_string())
    print(f"\ntotal: live {by['net_pnl_live'].sum():,.0f} vs backtest {by['net_pnl_bt'].sum():,.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
