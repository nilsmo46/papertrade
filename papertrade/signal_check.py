"""Free pre-check of the options signals on NIFTY spot (Yahoo 5m, ~60 days).

Runs the exact signal classes the live OptionsBuyer uses, and measures the
*spot* outcome: R multiple, points, minutes held. Then a rough option estimate:
    premium points ~ delta x spot points - theta/min x minutes - spread
That estimate is labelled as such; real premiums move with IV and gamma. If the
spot edge is not there, the options version will be worse — that is the point.
"""

from __future__ import annotations

from datetime import time

import pandas as pd

from .data import YahooData
from .signals import SIGNALS, hhmm, spot_exit


def run(name: str, p: dict, bars: pd.DataFrame, step: int, squareoff: time) -> pd.DataFrame:
    sig = SIGNALS[p["signal"]](p, step_minutes=step)
    trades, day, mem, pos = [], None, {}, None
    for t, row in bars.iterrows():
        t = t.to_pydatetime()
        bar = {k: float(row[k]) for k in ("o", "h", "l", "c")}
        if t.date() != day:
            day, mem, pos = t.date(), {}, None
        if pos:
            hit = spot_exit(pos, t, bar, squareoff)
            if hit:
                sign = 1 if pos["side"] == "LONG" else -1
                pts = (hit[0] - pos["entry"]) * sign
                trades.append({"strategy": name, "date": str(day), "side": pos["side"], "entry_t": pos["t"],
                               "exit_t": t.strftime("%H:%M"), "reason": hit[1], "points": round(pts, 1),
                               "R": round(pts / abs(pos["entry"] - pos["stop"]), 2),
                               "minutes": int((t - pos["dt"]).total_seconds() // 60)})
                pos = None
        s = sig.on_bar(t, bar, mem, allow_entry=pos is None)
        if s and pos is None:
            pos = {**s, "t": t.strftime("%H:%M"), "dt": t}
    return pd.DataFrame(trades)


def summarize(trades: pd.DataFrame, p: dict) -> dict:
    if trades.empty:
        return {"trades": 0}
    est = p.get("delta", 0.5) * trades["points"] - p.get("theta_per_min", 0.08) * trades["minutes"] \
        - p.get("spread_points", 1.0)
    wins = trades[trades["R"] > 0]
    return {
        "trades": len(trades), "days": trades["date"].nunique(),
        "win_%": round(len(wins) / len(trades) * 100, 1),
        "avg_R": round(trades["R"].mean(), 3), "total_R": round(trades["R"].sum(), 1),
        "avg_points": round(trades["points"].mean(), 1),
        "est_option_pts_per_trade": round(est.mean(), 1),
        "est_option_win_%": round((est > 0).mean() * 100, 1),
        "exits": trades["reason"].value_counts().to_dict(),
    }


def main(cfg: dict, days: int = 60) -> int:
    opts = {n: p for n, p in cfg["strategies"].items() if p["type"] == "options_buyer"}
    if not opts:
        print("no options_buyer strategies in config")
        return 1
    bars = YahooData()._download(["NIFTY"], period=f"{days}d", interval="5m").get("NIFTY")
    if bars is None or bars.empty:
        print("no NIFTY 5m data from Yahoo")
        return 1
    print(f"NIFTY 5m bars: {bars.index[0]} .. {bars.index[-1]} ({bars.index.normalize().nunique()} sessions)\n")
    pd.set_option("display.width", 200, "display.max_columns", 20)
    for name, p in opts.items():
        trades = run(name, p, bars, step=5, squareoff=hhmm(p.get("squareoff", "15:15")))
        print(f"== {name} ({p['signal']}) ==")
        for k, v in summarize(trades, p).items():
            print(f"  {k:26s} {v}")
        if not trades.empty:
            print(trades.tail(8).to_string(index=False))
        print()
    print("5m bars are coarser than the live 1m feed: entries/exits here are later and stops fire on 5m extremes.")
    print("Option figures are an estimate (delta/theta/spread from config), not a premium backtest.")
    return 0
