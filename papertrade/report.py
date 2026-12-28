"""Per-strategy performance from the ledger + live state. Pure functions so the
CLI and the Streamlit dashboard print the same numbers."""

from __future__ import annotations

import pandas as pd

from .broker import Broker


def trades_frame(ledger) -> pd.DataFrame:
    return pd.DataFrame(ledger.read("trades"))


def equity_frame(ledger) -> pd.DataFrame:
    df = pd.DataFrame(ledger.read("equity"))
    if df.empty:
        return df
    return df.drop_duplicates(["date", "strategy"], keep="last").sort_values("date")


def summary(state: dict, cfg: dict, ledger) -> pd.DataFrame:
    broker = Broker(state, cfg)
    trades, eq = trades_frame(ledger), equity_frame(ledger)
    rows = []
    for name, acct in state["accounts"].items():
        t = trades[trades["strategy"] == name] if not trades.empty else pd.DataFrame()
        n = len(t)
        wins = t[t["net_pnl"] > 0] if n else t
        losses = t[t["net_pnl"] <= 0] if n else t
        gross_loss = -losses["net_pnl"].sum() if n else 0.0
        e = eq[eq["strategy"] == name]["equity"] if not eq.empty else pd.Series(dtype=float)
        max_dd = float(((e - e.cummax()) / e.cummax()).min() * 100) if len(e) else 0.0
        equity_now = broker.equity(name, with_mtm=True)
        rows.append({
            "strategy": name,
            "trades": n,
            "win_%": round(len(wins) / n * 100, 1) if n else None,
            "net_pnl": round(t["net_pnl"].sum(), 2) if n else 0.0,
            "charges": round(acct["charges"], 2),
            "avg_R": round(t["r_multiple"].mean(), 3) if n else None,
            # stop-entry filled and stopped on one bar: daily bars can't order them; booked as a loss
            "same_bar_stops": int((t["reason"] == "STOP_SAME_BAR").sum()) if n else 0,
            "avg_R_ex_same_bar": round(t[t["reason"] != "STOP_SAME_BAR"]["r_multiple"].mean(), 3) if n else None,
            "profit_factor": round(wins["net_pnl"].sum() / gross_loss, 2) if n and gross_loss > 0 else None,
            "open": len(broker.positions(name)),
            "unrealized": round(sum(broker.unrealized(p) for p in broker.positions(name)), 2),
            "equity": round(equity_now, 2),
            "return_%": round((equity_now / acct["capital"] - 1) * 100, 2),
            "max_dd_%": round(max_dd, 2),
            "sessions": int(len(e)),
        })
    return pd.DataFrame(rows)


def open_positions(state: dict, cfg: dict) -> pd.DataFrame:
    broker = Broker(state, cfg)
    rows = [{"strategy": p["strategy"], "symbol": p["symbol"], "dir": p["direction"], "product": p["product"],
             "qty": p["qty"], "entry": p["entry"], "entry_ts": p["entry_ts"], "stop": p["stop"],
             "target": p["target"], "mark": state["marks"].get(p["symbol"]),
             "unrealized": round(broker.unrealized(p), 2), "sessions": p["sessions_held"]}
            for p in broker.positions()]
    return pd.DataFrame(rows)


def pending_orders(state: dict) -> pd.DataFrame:
    return pd.DataFrame([{"strategy": o["strategy"], "symbol": o["symbol"], "dir": o["direction"],
                          "trigger": o["trigger"], "stop": o["stop"], "product": o["product"],
                          "sessions_left": o["sessions_left"], "expires_at": o["expires_at"]}
                         for o in state["orders"].values()])


def monthly(ledger) -> pd.DataFrame:
    """Net P&L per strategy per exit month: one good month carrying a strategy shows up here."""
    t = trades_frame(ledger)
    if t.empty:
        return t
    t["month"] = t["exit_ts"].str[:7]
    return t.pivot_table(index="strategy", columns="month", values="net_pnl", aggfunc="sum", fill_value=0).round(0)
