"""Aggregate performance + the "is this actually predictive?" diagnostics.

Reads only the ledger. Never touches market data, so a report is reproducible
from the JSON files alone.
"""

from __future__ import annotations

import math
import statistics as st
from collections import Counter, defaultdict

from .core import LOOKAHEAD_FIELDS, now_iso

CLOSED = ("TARGET", "STOP", "TIME_STOP")


def _mean(xs):
    return round(st.fmean(xs), 4) if xs else None


def _median(xs):
    return round(st.median(xs), 4) if xs else None


def _rate(flags):
    return round(sum(1 for f in flags if f) / len(flags), 4) if flags else None


def _max_drawdown(pnls) -> float:
    peak = equity = worst = 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        worst = min(worst, equity - peak)
    return round(worst, 2)


def _perf(trades: list[dict]) -> dict:
    """Core performance block for any subset of closed trades."""
    if not trades:
        return {"n": 0}
    rets = [t["net_return_pct"] for t in trades]
    rs = [t["r_multiple"] for t in trades if t.get("r_multiple") is not None]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    pnls = [t["net_pnl"] for t in sorted(trades, key=lambda x: x["exit_date"] or "")]
    gross_win = sum(t["net_pnl"] for t in trades if t["net_pnl"] > 0)
    gross_loss = -sum(t["net_pnl"] for t in trades if t["net_pnl"] <= 0)
    return {
        "n": len(trades),
        "win_rate": _rate([r > 0 for r in rets]),
        "avg_return_pct": _mean(rets),
        "median_return_pct": _median(rets),
        "avg_win_pct": _mean(wins),
        "avg_loss_pct": _mean(losses),
        "expectancy_pct": _mean(rets),
        "expectancy_r": _mean(rs),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
        "cumulative_net_pnl": round(sum(pnls), 2),
        "cumulative_gross_pnl": round(sum(t["gross_pnl"] for t in trades), 2),
        "total_costs": round(sum(t["costs"] for t in trades), 2),
        "max_drawdown": _max_drawdown(pnls),
        # Trade-level Sharpe-like ratio (mean/sd of per-trade R). NOT annualised:
        # trades overlap and are unequal-length, so an annualised figure would lie.
        "sharpe_like_per_trade": round(st.fmean(rs) / st.stdev(rs), 4)
        if len(rs) > 1 and st.stdev(rs) > 0
        else None,
        "target_hit_rate": _rate([t["outcome"] == "TARGET" for t in trades]),
        "stop_hit_rate": _rate([t["outcome"] == "STOP" for t in trades]),
        "time_stop_rate": _rate([t["outcome"] == "TIME_STOP" for t in trades]),
        "bull_case_hit_rate": _rate([t.get("bull_case_hit") for t in trades]),
        "bear_case_hit_rate": _rate([t.get("bear_case_hit") for t in trades]),
        "avg_holding_days": _mean([t["holding_days"] for t in trades]),
        "avg_mfe_r": _mean([t["mfe_r"] for t in trades if t.get("mfe_r") is not None]),
        "avg_mae_r": _mean([t["mae_r"] for t in trades if t.get("mae_r") is not None]),
    }


def _by(trades, keyfn) -> dict:
    groups = defaultdict(list)
    for t in trades:
        groups[str(keyfn(t))].append(t)
    return {k: _perf(v) for k, v in sorted(groups.items())}


def _significance(trades) -> dict:
    """Is the edge distinguishable from noise, or just a small sample?"""
    n = len(trades)
    if n < 2:
        return {"n": n, "note": "sample too small for any inference"}
    rets = [t["net_return_pct"] for t in trades]
    p = sum(1 for r in rets if r > 0) / n
    z = (p - 0.5) / math.sqrt(0.25 / n)
    sd = st.stdev(rets)
    se = sd / math.sqrt(n)
    t_stat = st.fmean(rets) / se if se > 0 else None
    return {
        "n": n,
        "win_rate_vs_coinflip_z": round(z, 3),
        "win_rate_p_value_two_sided": round(math.erfc(abs(z) / math.sqrt(2)), 4),
        "mean_return_t_stat": round(t_stat, 3) if t_stat is not None else None,
        "mean_return_95ci_pct": [round(st.fmean(rets) - 1.96 * se, 4), round(st.fmean(rets) + 1.96 * se, 4)],
        "adequate_sample": n >= 30,
        "note": "Nominal p-values only: no correction for multiple testing or overlapping trades.",
    }


def _trimmed(trades) -> dict:
    """Same edge with the best/worst 5% removed — survives, or was it two lucky trades?"""
    if len(trades) < 20:
        return {"n": len(trades), "note": "too few trades to trim"}
    s = sorted(trades, key=lambda t: t["net_return_pct"])
    k = max(1, len(s) // 20)
    return _perf(s[k:-k])


def _concurrency(trades) -> dict:
    """Overlapping trades inflate apparent sample size and correlate outcomes."""
    events = []
    for t in trades:
        if t.get("entry_date") and t.get("exit_date"):
            events += [(t["entry_date"], 1), (t["exit_date"], -1)]
    peak = cur = 0
    for _, delta in sorted(events):
        cur += delta
        peak = max(peak, cur)
    return {"max_concurrent_trades": peak, "trades_with_dates": len(events) // 2}


def _diagnostics(signals, trades, observations, sectors) -> dict:
    per_stock = Counter(s["stock"] for s in signals)
    per_day = Counter(s["signal_date"] for s in signals)
    # NR7 and INSIDE_CANDLE fire together on the same bar often; those are one idea,
    # not two independent observations.
    per_stock_day = Counter((s["stock"], s["signal_date"]) for s in signals)
    sector_counts = Counter(sectors.get(s["stock"], "Unknown") for s in signals)
    n = max(1, len(signals))
    hhi = sum((c / n) ** 2 for c in sector_counts.values())
    liq = [s.get("liquidity_cr") for s in signals if s.get("liquidity_cr") is not None]

    decay = {}
    by_h = defaultdict(list)
    for o in observations:
        by_h[o["horizon"]].append(o)
    for h, obs in sorted(by_h.items()):
        rel = [o["relative_return_dir_pct"] for o in obs if o.get("relative_return_dir_pct") is not None]
        decay[f"T+{h}"] = {
            "n": len(obs),
            "avg_return_dir_pct": _mean([o["return_dir_pct"] for o in obs]),
            "median_return_dir_pct": _median([o["return_dir_pct"] for o in obs]),
            "hit_rate": _rate([o["condition_held"] for o in obs]),
            "avg_benchmark_relative_pct": _mean(rel),
            "benchmark_relative_hit_rate": _rate([r > 0 for r in rel]),
            "trend_intact_rate": _rate([o["trend_intact"] for o in obs if o.get("trend_intact") is not None]),
        }

    return {
        "signal_decay_by_horizon": decay,
        "duplicate_and_correlated_signals": {
            "unique_stocks": len(per_stock),
            "stocks_with_multiple_signals": sum(1 for c in per_stock.values() if c > 1),
            "max_signals_one_stock": max(per_stock.values()) if per_stock else 0,
            "max_signals_one_day": max(per_day.values()) if per_day else 0,
            "avg_signals_per_scan_day": round(len(signals) / max(1, len(per_day)), 2),
            "same_stock_same_day_multi_pattern": sum(1 for c in per_stock_day.values() if c > 1),
            "effective_independent_ideas": len(per_stock_day),
            "note": "Effective sample = stock-days, not signals; treat n as the smaller number.",
        },
        "sector_concentration": {
            "top_sectors": sector_counts.most_common(5),
            "herfindahl_index": round(hhi, 4),
            "note": "HHI > 0.18 means the result rides on a few sectors, not the pattern.",
        },
        "overlapping_trades": _concurrency(trades),
        "liquidity": {
            "median_turnover_cr": _median(liq),
            "min_turnover_cr": round(min(liq), 2) if liq else None,
            "share_below_10cr": _rate([x < 10 for x in liq]),
            "note": "Fills assume the trigger price is reachable at the recorded turnover.",
        },
        "transaction_costs": {
            "gross_minus_net_pnl": round(
                sum(t["gross_pnl"] for t in trades) - sum(t["net_pnl"] for t in trades), 2
            ),
            "note": "Fees + slippage in bps per side, configurable in config.json.",
        },
        "statistical_significance": _significance([t for t in trades if t["outcome"] in CLOSED]),
        "outlier_sensitivity_trimmed_5pct": _trimmed([t for t in trades if t["outcome"] in CLOSED]),
        "known_biases": {
            "survivorship": "Universe = CURRENT Nifty 500 constituents; delisted/demoted names never appear.",
            "look_ahead": f"Scanner fields {list(LOOKAHEAD_FIELDS)} are stored for provenance only and "
                          "are never inputs to entry/exit; backtest signals are generated on bars "
                          "truncated at the signal date.",
            "data_leakage": "Nifty regime and relative strength are recomputed per signal date from "
                            "truncated benchmark bars.",
            "price_source": "Unadjusted OHLCV from Yahoo; corporate actions can distort gaps.",
            "intrabar_order": "Same-bar target+stop resolved by config (default: stop first).",
        },
    }


def build_report(signals, trades, observations, sectors, meta) -> dict:
    closed = [t for t in trades if t["outcome"] in CLOSED]
    triggered = [t for t in trades if t["outcome"] != "NOT_TRIGGERED"]
    sig_by_id = {s["signal_id"]: s for s in signals}
    buckets = {
        sid: ("score_ge_10" if s["score"] >= 10 else "score_6_9" if s["score"] >= 6 else "score_lt_6")
        for sid, s in sig_by_id.items()
    }

    def score_bucket(t):
        return buckets.get(t["signal_id"], "unknown")


    return {
        "generated_at": now_iso(),
        **meta,
        "counts": {
            "signals": len(signals),
            "trades_simulated": len(trades),
            "triggered": len(triggered),
            "closed": len(closed),
            "still_open": len(trades) - len(closed) - sum(1 for t in trades if t["outcome"] == "NOT_TRIGGERED"),
            "not_triggered": sum(1 for t in trades if t["outcome"] == "NOT_TRIGGERED"),
            "observations": len(observations),
            "trigger_rate": _rate([t["outcome"] != "NOT_TRIGGERED" for t in trades]),
        },
        "overall": _perf(closed),
        "by_pattern": _by(closed, lambda t: t["pattern"]),
        "by_direction": _by(closed, lambda t: t["direction"]),
        "by_score_bucket": _by(closed, score_bucket),
        "by_market_regime": _by(closed, lambda t: sig_by_id.get(t["signal_id"], {}).get("market_regime", "unknown")),
        "by_market_aligned": _by(closed, lambda t: sig_by_id.get(t["signal_id"], {}).get("market_aligned", "unknown")),
        "by_sector": _by(closed, lambda t: sectors.get(t["stock"], "Unknown")),
        "diagnostics": _diagnostics(signals, trades, observations, sectors),
    }


def summarise(report: dict) -> str:
    o = report.get("overall", {})
    c = report.get("counts", {})
    sig = report["diagnostics"]["statistical_significance"]
    lines = [
        f"dataset={report.get('dataset')} label={report.get('label', '-')}",
        f"signals={c.get('signals')} triggered={c.get('triggered')} closed={c.get('closed')} open={c.get('still_open')}",
        f"win_rate={o.get('win_rate')} expectancy_pct={o.get('expectancy_pct')} expectancy_R={o.get('expectancy_r')}",
        f"profit_factor={o.get('profit_factor')} net_pnl={o.get('cumulative_net_pnl')} max_dd={o.get('max_drawdown')}",
        f"target_hit={o.get('target_hit_rate')} stop_hit={o.get('stop_hit_rate')} avg_hold={o.get('avg_holding_days')}d",
        f"significance: n={sig.get('n')} p={sig.get('win_rate_p_value_two_sided')} adequate={sig.get('adequate_sample')}",
    ]
    for h, d in report["diagnostics"]["signal_decay_by_horizon"].items():
        lines.append(f"  {h}: n={d['n']} avg_dir={d['avg_return_dir_pct']}% hit={d['hit_rate']} vs_bench={d['avg_benchmark_relative_pct']}%")
    return "\n".join(lines)
