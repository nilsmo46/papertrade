"""Paper-trading engine.

    python -m papertrade run            # loop forever, active on NSE weekdays 08:45-15:45 IST
    python -m papertrade run --once     # one tick (scan/poll/EOD as the clock dictates)
    python -m papertrade login          # daily Kite login (before 08:45; not needed with Kotak Neo)
    python -m papertrade neo-check      # test the Kotak Neo data feed (needs neo.env)
    python -m papertrade signal-check   # free: options signals on 60 days of NIFTY spot
    python -m papertrade backtest       # last ~6 months through the same engine
    python -m papertrade research       # signal x exit study on ~3 years of daily bars (see research.py)
    python -m papertrade fno-research   # index timing + option premium on 19 years of NIFTY/VIX
    python -m papertrade report         # per-strategy performance + open positions
    python -m papertrade reset          # wipe state + ledger (asks first)
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import shutil
import sys

import pandas as pd

from . import report as rpt
from .core import LEDGER_ROOT, STATE_PATH, ledger, load_config, load_state, setup_logging


def cmd_run(args) -> int:
    from .data import HybridData
    from .engine import Engine

    setup_logging(args.verbose)
    # One engine per state.json: two would each trade from their own copy and overwrite
    # the other's saves (both ran on 11 Dec 2026). The OS drops the lock when we exit.
    lock = open(STATE_PATH.with_suffix(".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logging.getLogger("papertrade").error("another engine is already running; not starting a second one")
        return 1
    cfg = load_config(args.config)
    data = HybridData(source=cfg["data_source"])
    if data.feed is None:
        logging.getLogger("papertrade").warning(
            "no broker data feed (neo.env or today's Kite login): cash strategies run on Yahoo, options stay flat")
    Engine(cfg, data, state=load_state(), ledger=ledger()).run(once=args.once)
    return 0


def cmd_neo_check(args) -> int:
    from . import neo

    key = neo.consumer_key()
    if not key:
        print(f"no consumer key: put NEO_CONSUMER_KEY=... in {neo.ENV_PATH} (see neo.env.example)")
        return 1
    return neo.check(key)


def cmd_login(args) -> int:
    from .kite import login

    s = login(args.token, args.port)
    print(f"Kite session saved for {s['user_id']} ({s['date']}). The running engine picks it up on its next poll.")
    return 0


def cmd_signal_check(args) -> int:
    from . import signal_check

    return signal_check.main(load_config(args.config), args.days)


def cmd_backtest(args) -> int:
    from datetime import date, timedelta

    from . import backtest
    from .data import HybridData

    setup_logging(args.verbose)
    for n in ("yfinance", "urllib3", "peewee"):
        logging.getLogger(n).setLevel(logging.ERROR)
    end = date.fromisoformat(args.end) if args.end else date.today() - timedelta(days=1)
    start = date.fromisoformat(args.start) if args.start else end - timedelta(days=182)
    kite = None if args.no_kite else HybridData(source=load_config(args.config)["data_source"]).feed
    label = args.label or f"bt_{start:%Y%m%d}_{end:%Y%m%d}"
    only = args.only.split(",") if args.only else None
    backtest.run(load_config(args.config), start, end, label, only, kite=kite, force=args.force)
    return cmd_report(argparse.Namespace(config=args.config, backtest=label))


def cmd_report(args) -> int:
    from experiment.core import Ledger

    from .kite import load_session

    cfg = load_config(args.config)
    if getattr(args, "backtest", None):
        import json

        from .backtest import BT_ROOT

        root = BT_ROOT / args.backtest
        state, led = load_state(root / "state.json"), Ledger("backtest", root=root)
        if state is None:
            print(f"no backtest named {args.backtest!r} in {BT_ROOT}")
            return 1
        meta = json.loads((root / "meta.json").read_text())
        print(f"Backtest {meta['label']}: {meta['start']}..{meta['end']} ({meta['sessions']} sessions)")
        print(f"  intraday bars: {meta['intraday_source']} covering {meta['intraday_coverage']}")
        print(f"  options: {meta['options_pricing']}")
        print(f"  universe: {meta['universe']} (survivorship bias)")
    else:
        state, led = load_state(), ledger()
        if state is None:
            print("no state yet — start the engine with `python -m papertrade run`")
            return 1
        from .neo import consumer_key

        s = load_session()
        feed = "Kotak Neo" if consumer_key() and cfg["data_source"] in ("auto", "neo") else \
            f"Kite ({s['user_id']})" if s else "none today (options flat; cash on Yahoo)"
        print(f"Data feed: {feed} · charges: {cfg['broker']}")
    pd.set_option("display.width", 200, "display.max_columns", 30)
    print("\n== Strategies ==\n" + rpt.summary(state, cfg, led).to_string(index=False))
    m = rpt.monthly(led)
    if not m.empty:
        print("\n== Net P&L by month ==\n" + m.to_string())
    pos = rpt.open_positions(state, cfg)
    print("\n== Open positions ==\n" + (pos.to_string(index=False) if not pos.empty else "none"))
    orders = rpt.pending_orders(state)
    print("\n== Pending orders ==\n" + (orders.to_string(index=False) if not orders.empty else "none"))
    trades = rpt.trades_frame(led)
    if not trades.empty:
        cols = ["strategy", "symbol", "direction", "qty", "entry_ts", "entry", "exit_ts", "exit", "reason",
                "net_pnl", "r_multiple"]
        print("\n== Last 15 trades ==\n" + trades[cols].tail(15).to_string(index=False))
    return 0


def cmd_reset(args) -> int:
    if not args.yes and input("Delete papertrade state and ledger? [y/N] ").strip().lower() != "y":
        return 1
    STATE_PATH.unlink(missing_ok=True)
    shutil.rmtree(LEDGER_ROOT, ignore_errors=True)
    print("reset done")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["research"]:  # own argument parser
        from . import research
        return research.main(argv[1:])
    if argv[:1] == ["fno-research"]:
        from . import fno_research
        return fno_research.main(argv[1:])
    p = argparse.ArgumentParser(prog="papertrade", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=None)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the market-hours loop")
    r.add_argument("--once", action="store_true")
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(func=cmd_run)
    lg = sub.add_parser("login", help="daily Kite login")
    lg.add_argument("--token", help="request_token, or the whole redirect URL")
    lg.add_argument("--port", type=int, default=8765, help="local redirect port (redirect URL http://127.0.0.1:PORT/)")
    lg.set_defaults(func=cmd_login)
    nc = sub.add_parser("neo-check", help="test the Kotak Neo data feed")
    nc.set_defaults(func=cmd_neo_check)
    sc = sub.add_parser("signal-check", help="options signals on NIFTY spot, Yahoo 5m")
    sc.add_argument("--days", type=int, default=60)
    sc.set_defaults(func=cmd_signal_check)
    bt = sub.add_parser("backtest", help="replay history through the same engine")
    bt.add_argument("--start", help="YYYY-MM-DD (default: end - 182 days)")
    bt.add_argument("--end", help="YYYY-MM-DD (default: yesterday)")
    bt.add_argument("--label")
    bt.add_argument("--only", help="comma-separated strategy names")
    bt.add_argument("--no-kite", action="store_true", help="ignore today's Kite session; intraday = Yahoo 5m")
    bt.add_argument("--force", action="store_true", help="overwrite an existing label")
    bt.add_argument("-v", "--verbose", action="store_true")
    bt.set_defaults(func=cmd_backtest)
    rp = sub.add_parser("report", help="performance summary")
    rp.add_argument("--backtest", metavar="LABEL", help="report a backtest instead of the live book")
    rp.set_defaults(func=cmd_report)
    x = sub.add_parser("reset", help="wipe state and ledger")
    x.add_argument("--yes", action="store_true")
    x.set_defaults(func=cmd_reset)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
