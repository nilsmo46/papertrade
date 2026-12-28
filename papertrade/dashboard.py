"""Read-only dashboard: `streamlit run papertrade/dashboard.py` (from the project root, so
.streamlit/config.toml sets the theme). Never writes state.

One page, made to be read at a glance: a row of buttons picks which accounts to show, cards
say in plain words how each account is doing, and the details sit in tabs underneath. The
"Past tests" tab shows any saved backtest the same way. Refreshes itself every minute."""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from experiment.core import Ledger  # noqa: E402
from papertrade import report as rpt  # noqa: E402
from papertrade.backtest import BT_ROOT  # noqa: E402
from papertrade.core import IST, LOG_DIR, ledger, load_config, load_state  # noqa: E402

LOG_LINES = 200
GROUPS = ["Everything", "Stocks", "NIFTY options", "₹50K accounts"]
# plain names for the cards; "main" = what the research says is worth watching (RESEARCH.md §15-17)
NAMES = {
    "earn_50k_x10_d20": ("Earnings jump · ₹50K", "Buys stocks that jumped 8 %+ on results, holds 20 days", "main"),
    "earnings_drift": ("Earnings jump · ₹10L", "Same idea, bigger account, ATR stop", "main"),
    "opt_macd_trend_itm_puts": ("NIFTY puts · ₹2L", "Buys a put when NIFTY's intraday trend turns down", "main"),
    "gap_50k_x2_s7t15": ("Gap-up stocks · ₹50K", "Buys stocks that gapped up 3 %+ on volume", "test"),
    "gap_50k_x2_s7t15_sma200": ("Gap-up + market filter · ₹50K", "Same, but only while NIFTY is above its 200-day average", "test"),
    "gap_and_go": ("Gap-up stocks · ₹10L", "Gap-up buys, 20-day hold", "test"),
    "gap_and_go_trail": ("Gap-up, trailing stop · ₹10L", "Gap-up buys, wide trailing stop", "test"),
    "nr7_swing": ("NR7 breakout", "Quiet-day breakouts, swing", "test"),
    "inside_candle_swing": ("Inside-candle breakout", "Inside-day breakouts, swing", "test"),
    "nr7_swing_position": ("NR7 position trade", "NR7 breakouts with a trailing stop", "test"),
    "orb_15m": ("Opening-range breakout", "Intraday, NIFTY 50 stocks", "test"),
    "orb_15m_narrow": ("Opening range, narrow days", "Intraday, NIFTY 50 stocks", "test"),
    "opt_orb": ("NIFTY options · opening range", "ATM calls/puts on the 15-minute range break", "test"),
    "opt_orb_itm": ("NIFTY options · opening range ITM", "Same, 2 strikes in the money", "test"),
    "opt_nr7_trend": ("NIFTY options · NR7 trend", "ATM calls/puts on trend setups", "test"),
    "opt_nr7_trend_itm": ("NIFTY options · NR7 trend ITM", "Same, 2 strikes in the money", "test"),
}

st.set_page_config(page_title="Paper Trading", page_icon="📈", layout="wide")
st.markdown("""
<style>
  #MainMenu, header [data-testid="stToolbar"], footer {visibility: hidden;}
  .block-container {padding-top: 1.6rem; max-width: 1300px;}
  .hero {display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin: 8px 0 18px;}
  .kpi {background: #fff; border: 1px solid #e3e8ef; border-radius: 14px; padding: 16px 20px;
        box-shadow: 0 1px 2px rgba(16,24,40,.04);}
  .kpi .label {font-size: .82rem; color: #5b6b7f; text-transform: uppercase; letter-spacing: .04em;}
  .kpi .value {font-size: 1.9rem; font-weight: 700; margin-top: 4px;}
  .kpi .sub {font-size: .85rem; color: #5b6b7f;}
  .up {color: #0f8a4b;} .down {color: #c62828;} .flat {color: #1b2430;}
  .cards {display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 14px;}
  .card {background: #fff; border: 1px solid #e3e8ef; border-radius: 14px; padding: 16px 18px;
         box-shadow: 0 1px 2px rgba(16,24,40,.04); border-left: 6px solid #cfd8e3;}
  .card.up {border-left-color: #0f8a4b;} .card.down {border-left-color: #c62828;}
  .card .name {font-weight: 700; font-size: 1.02rem; color: #1b2430;}
  .card .what {font-size: .82rem; color: #5b6b7f; margin: 2px 0 10px; min-height: 2.2em;}
  .card .pnl {font-size: 1.5rem; font-weight: 700;}
  .card .row {display: flex; justify-content: space-between; font-size: .85rem; color: #5b6b7f; margin-top: 6px;}
  .tag {display: inline-block; font-size: .7rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;
        margin-left: 6px; vertical-align: middle;}
  .tag.main {background: #e7f0fa; color: #1f4e79;} .tag.test {background: #eef1f4; color: #6b7785;}
  .status {display: inline-block; padding: 4px 12px; border-radius: 999px; font-size: .85rem; font-weight: 600;}
  .status.on {background: #e6f4ec; color: #0f8a4b;} .status.off {background: #fdecec; color: #c62828;}
  .muted {color: #5b6b7f; font-size: .88rem;}
</style>
""", unsafe_allow_html=True)


# ------------------------------------------------------------------ data

def engine_running() -> bool:
    return subprocess.run(["pgrep", "-f", "papertrade run"], capture_output=True).returncode == 0


def log_tail(n: int) -> str:
    p = LOG_DIR / "papertrade.log"
    if not p.exists():
        return "(no log yet)"
    return "\n".join(reversed(p.read_text(errors="replace").splitlines()[-n:]))


def backtests() -> list[str]:
    runs = [p for p in BT_ROOT.iterdir() if (p / "state.json").exists()] if BT_ROOT.exists() else []
    return [p.name for p in sorted(runs, key=lambda p: p.stat().st_mtime, reverse=True)]


def in_group(name: str, capital: float, group: str, cfg: dict) -> bool:
    p = cfg["strategies"].get(name)
    opt = p["type"] == "options_buyer" if p else name.startswith("opt_")
    return {"Stocks": not opt, "NIFTY options": opt, "₹50K accounts": capital <= 100_000}.get(group, True)


def label(name: str) -> tuple[str, str, str]:
    return NAMES.get(name, (name.replace("_", " "), "", "test"))


def rupees(x: float) -> str:
    return f"{'+' if x > 0 else '−' if x < 0 else ''}₹{abs(x):,.0f}"


def tone(x: float) -> str:
    return "up" if x > 0.5 else "down" if x < -0.5 else "flat"


# ------------------------------------------------------------------ pieces

def hero(cells: list[tuple[str, str, str, str]]) -> None:
    html = "".join(f'<div class="kpi"><div class="label">{lab}</div><div class="value {t}">{v}</div>'
                   f'<div class="sub">{sub}</div></div>' for lab, v, sub, t in cells)
    st.markdown(f'<div class="hero">{html}</div>', unsafe_allow_html=True)


def account_cards(summary: pd.DataFrame, state: dict, today_pnl: dict | None) -> None:
    order = summary.assign(main=summary["strategy"].map(lambda n: label(n)[2] == "main"))
    order = order.sort_values(["main", "return_%"], ascending=[False, False])
    html = []
    for r in order.to_dict("records"):
        name, what, kind = label(r["strategy"])
        cap = state["accounts"][r["strategy"]]["capital"]
        pnl = r["equity"] - cap
        tag = '<span class="tag main">MAIN</span>' if kind == "main" else '<span class="tag test">TEST</span>'
        day = (f'<span>Today <b class="{tone(today_pnl.get(r["strategy"], 0))}">'
               f'{rupees(today_pnl.get(r["strategy"], 0))}</b></span>') if today_pnl is not None else ""
        wins = f"{r['win_%']:.0f} % won" if pd.notna(r["win_%"]) else "no trades yet"
        html.append(
            f'<div class="card {tone(pnl)}"><div class="name">{name}{tag}</div><div class="what">{what}</div>'
            f'<div class="pnl {tone(pnl)}">{rupees(pnl)} <span class="muted">({r['return_%']:+.1f} %)</span></div>'
            f'<div class="row"><span>Started with ₹{cap:,.0f}</span>{day}</div>'
            f'<div class="row"><span>{r['trades']} trades · {wins}</span><span>{r['open']} open</span></div></div>')
    st.markdown(f'<div class="cards">{"".join(html)}</div>', unsafe_allow_html=True)


def friendly(df: pd.DataFrame, cols: dict) -> pd.DataFrame:
    out = df[list(cols)].rename(columns=cols)
    if "Account" in out:
        out["Account"] = out["Account"].map(lambda n: label(n)[0])
    return out


def details(state: dict, led, names: list[str], live: bool) -> None:
    trades = rpt.trades_frame(led)
    trades = trades[trades["strategy"].isin(names)] if not trades.empty else trades
    pos = rpt.open_positions(state, CFG)
    pos = pos[pos["strategy"].isin(names)] if not pos.empty else pos
    eq = rpt.equity_frame(led)
    eq = eq[eq["strategy"].isin(names)] if not eq.empty else eq
    tabs = st.tabs(["📈 Growth", "📂 Open now", "✅ Closed trades"] + (["📝 Engine log"] if live else []))
    with tabs[0]:
        if eq.empty:
            st.info("The growth chart starts after the first trading day ends.")
        else:
            piv = eq.pivot(index="date", columns="strategy", values="equity")
            caps = pd.Series({n: state["accounts"][n]["capital"] for n in piv.columns})
            piv = ((piv / caps - 1) * 100).rename(columns=lambda n: label(n)[0])
            st.caption("Return since the start, in %, so small and big accounts compare fairly.")
            st.line_chart(piv, height=360)
    with tabs[1]:
        if pos.empty:
            st.info("Nothing open right now.")
        else:
            st.dataframe(friendly(pos, {"strategy": "Account", "symbol": "Stock / option", "qty": "Qty",
                                        "entry": "Bought at", "mark": "Price now", "unrealized": "Profit now (₹)",
                                        "stop": "Stop", "target": "Target", "entry_ts": "Since"}),
                         hide_index=True, use_container_width=True)
    with tabs[2]:
        if trades.empty:
            st.info("No closed trades yet.")
        else:
            t = trades.iloc[::-1]
            st.dataframe(friendly(t, {"exit_ts": "Closed", "strategy": "Account", "symbol": "Stock / option",
                                      "direction": "Side", "qty": "Qty", "entry": "In", "exit": "Out",
                                      "reason": "Why it closed", "charges": "Charges (₹)", "net_pnl": "Profit (₹)"}),
                         hide_index=True, use_container_width=True, height=420)
    if live:
        with tabs[3]:
            st.code(log_tail(LOG_LINES), language=None, height=420)


def show_book(state: dict, led, group: str, live: bool) -> None:
    names = [n for n, a in state["accounts"].items() if in_group(n, a["capital"], group, CFG)]
    if not names:
        st.info("No accounts in this group.")
        return
    summary = rpt.summary(state, CFG, led)
    summary = summary[summary["strategy"].isin(names)]
    cap = sum(state["accounts"][n]["capital"] for n in names)
    total = float(summary["equity"].sum() - cap)
    today_pnl = None
    if live:
        day = state.get("day", {}).get("date", f"{datetime.now(IST):%Y-%m-%d}")
        t = rpt.trades_frame(led)
        done = t[t["exit_ts"].astype(str).str.startswith(day)] if not t.empty else t
        today_pnl = (done.groupby("strategy")["net_pnl"].sum() if not done.empty else pd.Series(dtype=float)).to_dict()
        pos = rpt.open_positions(state, CFG)
        for r in (pos.itertuples() if not pos.empty else []):  # open P&L is since entry
            today_pnl[r.strategy] = today_pnl.get(r.strategy, 0) + r.unrealized
        today_total = sum(v for k, v in today_pnl.items() if k in names)
        n_open = int(summary["open"].sum())
        hero([("Today", rupees(today_total), "closed + open trades", tone(today_total)),
              ("Since the start", rupees(total), f"on ₹{cap:,.0f}", tone(total)),
              ("Return", f"{total / cap * 100:+.2f} %", f"{len(names)} account{'s' if len(names) != 1 else ''}", tone(total)),
              ("Open now", str(n_open), "positions", "flat")])
    else:
        n_tr = int(summary["trades"].sum())
        hero([("Profit", rupees(total), f"on ₹{cap:,.0f}", tone(total)),
              ("Return", f"{total / cap * 100:+.2f} %", f"{len(names)} account{'s' if len(names) != 1 else ''}", tone(total)),
              ("Trades", f"{n_tr:,}", "closed", "flat"),
              ("Worst drop", f"{summary['max_dd_%'].min():.1f} %", "largest fall from a high", "down")])
    account_cards(summary, state, today_pnl)
    st.write("")
    details(state, led, names, live)


# ------------------------------------------------------------------ page

CFG = load_config()
running = engine_running()
left, right = st.columns([3, 2])
left.markdown("## 📈 Paper Trading")
right.markdown(
    f'<div style="text-align:right;margin-top:14px"><span class="status {"on" if running else "off"}">'
    f'{"● Engine running" if running else "● Engine stopped"}</span>'
    f'<span class="muted">&nbsp;&nbsp;Practice money only, no real orders</span></div>', unsafe_allow_html=True)

live_tab, past_tab = st.tabs(["Today's paper month", "Past tests"])

with live_tab:
    group = st.segmented_control("Show", GROUPS, default="Everything", key="g_live",
                                 label_visibility="collapsed") or "Everything"

    @st.fragment(run_every=60)
    def live_book():
        state = load_state()
        if state is None:
            st.info("No trades yet. Start the engine with:  \n`caffeinate -dims .venv/bin/python -m papertrade run`")
            return
        st.caption(f"Updated {datetime.now(IST):%H:%M:%S} IST · refreshes every minute")
        show_book(state, ledger(), group, live=True)

    live_book()

with past_tab:
    runs = backtests()
    if not runs:
        st.info("No saved backtests yet.")
    else:
        pick = st.selectbox("Which test?", runs, help="Newest first. Saved under ledger/backtests.")
        meta_p = BT_ROOT / pick / "meta.json"
        meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
        st.caption(f"{meta.get('start', '?')} to {meta.get('end', '?')} · {meta.get('sessions', '?')} trading days · "
                   f"stocks: {meta.get('universe', '-')}")
        g2 = st.segmented_control("Show", GROUPS, default="Everything", key="g_past",
                                  label_visibility="collapsed") or "Everything"
        show_book(json.loads((BT_ROOT / pick / "state.json").read_text()), Ledger("backtest", root=BT_ROOT / pick),
                  g2, live=False)
