"""Experiment runner: daily scan, follow-through, historical backtest, report.

    python -m experiment daily
    python -m experiment follow
    python -m experiment backtest --start 2026-01-01 --end 2026-02-28
    python -m experiment report --dataset live
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import timedelta

import pandas as pd

from gemini_nr7_batched_volume import find_inside_candle_setups, find_nr7_setups

from . import market_data as md
from . import report as rpt
from .core import (
    LOOKAHEAD_FIELDS,
    Ledger,
    config_hash,
    json_safe,
    load_config,
    now_iso,
    run_id,
    scanner_version,
    setup_logging,
    signal_id,
)
from .simulate import horizon_observations, simulate_trade

log = logging.getLogger("experiment.cli")


# ---------------------------------------------------------------- signals

def _normalize(row: dict, dataset: str, run: str, sectors: dict, regime: dict | None,
               cfg: dict, ver: str, label: str | None) -> dict:
    """Scanner row -> immutable signal record. The full row is kept verbatim."""
    stock = str(row["Stock"])
    long_ = row["Trend"] == "BULLISH"
    sid = signal_id(dataset, row["Signal_Date"], stock, row["Pattern"], row["Trend"])
    return {
        "signal_id": sid,
        "run_id": run,
        "label": label,
        "signal_date": row["Signal_Date"],
        "stock": stock,
        "ticker": f"{stock}.NS",
        "pattern": row["Pattern"],
        "trend": row["Trend"],
        "direction": "LONG" if long_ else "SHORT",
        "score": int(row["Score"]),
        "signal_close": float(row["Price"]),
        "entry_trigger": float(row["BUY_ABOVE"] if long_ else row["SELL_BELOW"]),
        "stop": float(row["StopLoss_Long"] if long_ else row["StopLoss_Short"]),
        "liquidity_cr": float(row["Liquidity_Cr"]),
        "atr_pct": float(row.get("ATR_pct") or 0) or None,
        "market_aligned": row.get("Market_Aligned", "Unknown"),
        "market_regime": None if regime is None else ("BULL" if regime["nifty_bullish"] else "BEAR"),
        "benchmark_close": None if regime is None else round(regime["close"], 2),
        "sector": sectors.get(stock, "Unknown"),
        "scanner_version": ver,
        "config_hash": config_hash(cfg),
        "generated_at": now_iso(),
        "lookahead_fields_ignored": list(LOOKAHEAD_FIELDS),
        "scanner_row": row,  # complete scanner output, verbatim, never re-read for decisions
    }


def _scan_one_day(bars: dict, bench: pd.DataFrame, as_of: pd.Timestamp, cfg: dict):
    """Run the scanner on bars truncated at `as_of` — the only way the live and
    backtest paths stay identical and look-ahead free."""
    truncated = {t: df[df.index <= as_of] for t, df in bars.items()}
    truncated = {t: df for t, df in truncated.items() if len(df) >= 60 and df.index[-1] == as_of}
    if not truncated:
        return [], None, 0
    regime = md.regime_from_frame(bench, as_of)

    frames = []
    if "NR7" in cfg["universe"]["patterns"]:
        frames.append(find_nr7_setups(truncated, regime, True, as_of, scan_lookback_days=1))
    if "INSIDE_CANDLE" in cfg["universe"]["patterns"]:
        frames.append(find_inside_candle_setups(truncated, regime, True, as_of, scan_lookback_days=1))
    frames = [f for f in frames if f is not None and not f.empty]
    if not frames:
        return [], regime, len(truncated)

    df = pd.concat(frames, ignore_index=True)
    df = df[df["Signal_Date"] == as_of.strftime("%Y-%m-%d")]
    rows = [json_safe(r) for r in df.to_dict("records")]
    return rows, regime, len(truncated)


def _record_signals(ledger: Ledger, rows, run: str, sectors, regime, cfg, ver, label):
    known = set(ledger.index("signals", "signal_id"))
    fresh, min_score = [], cfg["universe"]["min_score"]
    cap = cfg["universe"]["max_signals_per_day"]
    rows = [r for r in rows if int(r.get("Score", 0)) >= min_score]
    rows.sort(key=lambda r: (-int(r["Score"]), -float(r.get("Liquidity_Cr") or 0)))
    if cap:
        rows = rows[:cap]
    for row in rows:
        rec = _normalize(row, ledger.dataset, run, sectors, regime, cfg, ver, label)
        if rec["signal_id"] not in known:  # immutable: a re-run never rewrites a signal
            known.add(rec["signal_id"])
            fresh.append(rec)
    ledger.append("signals", fresh)
    return len(rows), len(fresh)


# ---------------------------------------------------------------- follow-through

def _follow(ledger: Ledger, signals, bars, bench, cfg) -> tuple[int, int]:
    """Add missing horizon observations and (re)simulate trades that are not closed."""
    done_obs = {(o["signal_id"], o["horizon"]) for o in ledger.read("observations")}
    trades = ledger.index("trades", "signal_id")
    new_obs, new_trades = [], []

    for s in signals:
        df = bars.get(s["ticker"])
        if df is None or df.empty:
            ledger.error("follow", "no bars", signal_id=s["signal_id"], stock=s["stock"])
            continue
        for o in horizon_observations(s, df, bench, cfg["horizons"]):
            if (o["signal_id"], o["horizon"]) not in done_obs:
                new_obs.append(o)
        prev = trades.get(s["signal_id"])
        if prev is None or prev["outcome"] == "OPEN":
            t = simulate_trade(s, df, cfg)
            t.update({"label": s.get("label"), "config_hash": config_hash(cfg),
                      "scanner_version": s["scanner_version"]})
            if prev is None or prev["outcome"] != t["outcome"] or prev.get("exit_date") != t.get("exit_date"):
                new_trades.append(t)

    ledger.append("observations", new_obs)
    ledger.append("trades", new_trades)
    return len(new_obs), len(new_trades)


def _latest_trades(ledger: Ledger) -> list[dict]:
    return list(ledger.index("trades", "signal_id").values())


def _latest_observations(ledger: Ledger) -> list[dict]:
    return list({(o["signal_id"], o["horizon"]): o for o in ledger.read("observations")}.values())


# ---------------------------------------------------------------- commands

def cmd_daily(args) -> int:
    cfg = load_config(args.config)
    ledger = Ledger("live")
    ver = scanner_version()
    scan_date = pd.Timestamp(args.date or pd.Timestamp.today()).normalize()
    rid = run_id("live", scan_date.strftime("%Y-%m-%d"), ver, config_hash(cfg))

    prior = ledger.index("runs", "run_id").get(rid)
    if prior and prior.get("status") == "ok" and not args.force:
        log.info("run %s already complete for %s — skipping scan (use --force)", rid, scan_date.date())
    else:
        started = now_iso()
        tickers, sectors = md.universe(args.tickers)
        bench = md.benchmark(cfg["benchmark"], scan_date - timedelta(days=cfg["data"]["history_days"]),
                             scan_date, use_cache=False)
        bars = md.download(tickers, scan_date - timedelta(days=cfg["data"]["history_days"]),
                           scan_date, use_cache=False)
        if not bars:
            ledger.error("daily", "no market data downloaded", scan_date=str(scan_date.date()))
            ledger.append("runs", {"run_id": rid, "scan_date": scan_date.strftime("%Y-%m-%d"),
                                   "status": "failed", "started_at": started, "finished_at": now_iso()})
            log.error("no data — aborting")
            return 1

        # Last completed session, taken from the stock bars (handles weekends/holidays).
        # Yahoo often publishes ^NSEI a session behind the stocks, so anchoring on the
        # benchmark would silently skip a trading day; a one-day-stale regime is recorded
        # instead (see regime_stale below).
        ends = [df.index[-1] for df in bars.values() if len(df) and df.index[-1] <= scan_date]
        if not ends:
            log.error("no completed sessions up to %s", scan_date.date())
            return 1
        session = max(ends)
        bench_days = md.trading_days(bench)
        bench_days = bench_days[bench_days <= session]
        regime_stale = len(bench_days) == 0 or bench_days[-1] != session

        rows, regime, n_with_data = _scan_one_day(bars, bench, session, cfg)
        n_raw, n_new = _record_signals(ledger, rows, rid, sectors, regime, cfg, ver, None)
        ledger.append("runs", {
            "run_id": rid, "scan_date": scan_date.strftime("%Y-%m-%d"),
            "session_date": session.strftime("%Y-%m-%d"), "status": "ok",
            "started_at": started, "finished_at": now_iso(),
            "scanner_version": ver, "config_hash": config_hash(cfg), "config": cfg,
            "universe_size": len(tickers), "tickers_with_data": n_with_data,
            "tickers_missing_data": len(tickers) - n_with_data,
            "raw_setups": len(rows), "signals_above_min_score": n_raw, "signals_recorded": n_new,
            "regime": regime, "regime_stale": regime_stale,
            "benchmark_last_session": bench_days[-1].strftime("%Y-%m-%d") if len(bench_days) else None,
            "min_score": cfg["universe"]["min_score"],
        })
        log.info("scan %s: %d raw, %d recorded%s", session.date(), len(rows), n_new,
                 " (benchmark one session stale)" if regime_stale else "")

    if not args.no_follow:
        cmd_follow(args)
    return 0


def cmd_follow(args) -> int:
    cfg = load_config(args.config)
    ledger = Ledger(getattr(args, "dataset", "live") or "live")
    signals = list(ledger.index("signals", "signal_id").values())
    if not signals:
        log.info("no signals to follow")
        return 0

    start = pd.Timestamp(min(s["signal_date"] for s in signals)) - timedelta(days=10)
    end = pd.Timestamp.today().normalize()
    tickers = sorted({s["ticker"] for s in signals})
    bars = md.download(tickers, start, end, use_cache=False)
    bench = md.benchmark(cfg["benchmark"], start, end, use_cache=False)
    n_obs, n_tr = _follow(ledger, signals, bars, bench, cfg)
    log.info("follow: +%d observations, +%d trade updates over %d signals", n_obs, n_tr, len(signals))
    return 0


def cmd_backtest(args) -> int:
    cfg = load_config(args.config)
    ledger = Ledger("backtest")
    ver = scanner_version()
    label = args.label or f"bt_{args.start}_{args.end}"
    start, end = pd.Timestamp(args.start).normalize(), pd.Timestamp(args.end).normalize()

    tickers, sectors = md.universe(args.tickers)
    hist_start = start - timedelta(days=cfg["data"]["history_days"])
    fwd_end = end + timedelta(days=int(cfg["exit"]["max_holding_days"] * 2.2) + 10)
    fwd_end = min(fwd_end, pd.Timestamp.today().normalize())
    bench = md.benchmark(cfg["benchmark"], hist_start, fwd_end, use_cache=not args.no_cache)
    bars = md.download(tickers, hist_start, fwd_end, use_cache=not args.no_cache)
    if not bars or bench.empty:
        ledger.error("backtest", "no market data")
        return 1

    sessions = md.trading_days(bench)
    sessions = sessions[(sessions >= start) & (sessions <= end)]
    log.info("backtest %s: %d sessions, %d tickers", label, len(sessions), len(bars))

    total_new = 0
    for session in sessions:
        rid = run_id("backtest", session.strftime("%Y-%m-%d"), ver, config_hash(cfg)) + "_" + label[:8]
        if ledger.index("runs", "run_id").get(rid) and not args.force:
            continue
        started = now_iso()
        rows, regime, n_with_data = _scan_one_day(bars, bench, session, cfg)
        n_raw, n_new = _record_signals(ledger, rows, rid, sectors, regime, cfg, ver, label)
        total_new += n_new
        ledger.append("runs", {
            "run_id": rid, "label": label, "scan_date": session.strftime("%Y-%m-%d"),
            "session_date": session.strftime("%Y-%m-%d"), "status": "ok",
            "started_at": started, "finished_at": now_iso(),
            "scanner_version": ver, "config_hash": config_hash(cfg), "config": cfg,
            "universe_size": len(tickers), "tickers_with_data": n_with_data,
            "tickers_missing_data": len(tickers) - n_with_data,
            "raw_setups": len(rows), "signals_above_min_score": n_raw, "signals_recorded": n_new,
            "regime": regime, "min_score": cfg["universe"]["min_score"],
        })

    signals = [s for s in ledger.index("signals", "signal_id").values() if s.get("label") == label]
    n_obs, n_tr = _follow(ledger, signals, bars, bench, cfg)
    log.info("backtest %s: %d signals (+%d new), %d observations, %d trades",
             label, len(signals), total_new, n_obs, n_tr)
    return cmd_report(argparse.Namespace(dataset="backtest", label=label, config=args.config))


def cmd_report(args) -> int:
    cfg = load_config(getattr(args, "config", None))
    datasets = ["live", "backtest"] if args.dataset == "both" else [args.dataset]
    _, sectors = md.universe(None)
    for ds in datasets:
        ledger = Ledger(ds)
        label = getattr(args, "label", None)
        keep = lambda r: label is None or r.get("label") == label  # noqa: E731
        signals = [s for s in ledger.index("signals", "signal_id").values() if keep(s)]
        if not signals:
            log.info("[%s] no signals", ds)
            continue
        ids = {s["signal_id"] for s in signals}
        trades = [t for t in _latest_trades(ledger) if t["signal_id"] in ids]
        obs = [o for o in _latest_observations(ledger) if o["signal_id"] in ids]
        report = rpt.build_report(signals, trades, obs, sectors, {
            "dataset": ds, "label": label,
            "scanner_versions": sorted({s["scanner_version"] for s in signals}),
            "config_hashes": sorted({s["config_hash"] for s in signals}),
            "config": cfg,
            "date_range": [min(s["signal_date"] for s in signals), max(s["signal_date"] for s in signals)],
            "errors_logged": len(ledger.read("errors")),
        })
        out = ledger.dir / f"report_{label or 'all'}.json"
        out.write_text(json.dumps(json_safe(report), indent=2))
        print(f"\n=== {ds} ===\n{rpt.summarise(report)}\nfull report: {out}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="experiment", description=__doc__)
    p.add_argument("--config", default=None)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("daily", help="scan one trading day, then follow open signals")
    d.add_argument("--date", default=None)
    d.add_argument("--force", action="store_true", help="rescan even if this run_id exists")
    d.add_argument("--tickers", default=None, type=lambda s: s.split(","))
    d.add_argument("--no-follow", action="store_true")
    d.add_argument("--dataset", default="live")
    d.set_defaults(func=cmd_daily)

    f = sub.add_parser("follow", help="update horizons/trades for existing signals")
    f.add_argument("--dataset", default="live")
    f.set_defaults(func=cmd_follow)

    b = sub.add_parser("backtest", help="historical scan + follow over a date range")
    b.add_argument("--start", required=True)
    b.add_argument("--end", required=True)
    b.add_argument("--label", default=None)
    b.add_argument("--tickers", default=None, type=lambda s: s.split(","))
    b.add_argument("--force", action="store_true")
    b.add_argument("--no-cache", action="store_true")
    b.set_defaults(func=cmd_backtest)

    r = sub.add_parser("report", help="aggregate metrics + diagnostics")
    r.add_argument("--dataset", default="live", choices=["live", "backtest", "both"])
    r.add_argument("--label", default=None)
    r.set_defaults(func=cmd_report)

    args = p.parse_args(argv)
    setup_logging(args.verbose)
    try:
        return args.func(args)
    except Exception:
        log.exception("%s failed", args.cmd)
        return 1


if __name__ == "__main__":
    sys.exit(main())
