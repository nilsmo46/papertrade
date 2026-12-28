"""Pure follow-through + trade simulation. No network, no ledger: given a signal
record and OHLCV bars, produce observations and one simulated trade.

Every function here reads bars strictly AFTER the signal bar for outcomes and
strictly UP TO the signal bar for decisions — that split is what keeps the
experiment honest.
"""

from __future__ import annotations

import math

import pandas as pd

from gemini_nr7_batched_volume import _compute_indicators

OUTCOMES = ("NOT_TRIGGERED", "TARGET", "STOP", "TIME_STOP", "OPEN")


def _future(df: pd.DataFrame, signal_date, n: int | None = None) -> pd.DataFrame:
    fwd = df[df.index > pd.Timestamp(signal_date).normalize()]
    return fwd if n is None else fwd.iloc[:n]


def _f(v) -> float:
    return float(v)


def horizon_observations(signal: dict, df: pd.DataFrame, bench: pd.DataFrame, horizons) -> list[dict]:
    """Price/performance at T+n for each horizon that has actually happened yet.

    Measures the raw signal (did the flagged stock move in the flagged direction),
    independently of whether a trade would have triggered.
    """
    sig_date = pd.Timestamp(signal["signal_date"]).normalize()
    sign = 1.0 if signal["direction"] == "LONG" else -1.0
    base = _f(signal["signal_close"])
    if base <= 0 or df is None or df.empty:
        return []

    fwd = _future(df, sig_date)
    if fwd.empty:
        return []

    ind = _compute_indicators(df[df.index <= fwd.index[min(len(fwd), max(horizons)) - 1]])
    b_base, b_fwd = None, None
    if bench is not None and not bench.empty:
        past = bench[bench.index <= sig_date]
        if not past.empty:
            b_base = _f(past["Close"].iloc[-1])
            b_fwd = _future(bench, sig_date)

    out = []
    for h in sorted(horizons):
        if len(fwd) < h:
            break  # not observable yet — deliberately not recorded
        bar = fwd.iloc[h - 1]
        obs_date = fwd.index[h - 1]
        window = fwd.iloc[:h]
        close = _f(bar["Close"])
        ret = (close / base - 1.0) * 100.0
        up_pct = (_f(window["High"].max()) / base - 1.0) * 100.0
        down_pct = (1.0 - _f(window["Low"].min()) / base) * 100.0
        favorable, adverse = (up_pct, down_pct) if sign > 0 else (down_pct, up_pct)
        rec = {
            "signal_id": signal["signal_id"],
            "stock": signal["stock"],
            "horizon": h,
            "obs_date": obs_date.strftime("%Y-%m-%d"),
            "close": round(close, 4),
            "return_pct": round(ret, 4),
            "return_dir_pct": round(ret * sign, 4),
            "mfe_pct_from_signal": round(favorable, 4),
            "mae_pct_from_signal": round(adverse, 4),
            "condition_held": bool(ret * sign > 0),
            "benchmark_return_pct": None,
            "relative_return_dir_pct": None,
            "trend_intact": None,
        }
        if b_base and b_fwd is not None and len(b_fwd) >= h:
            b_ret = (_f(b_fwd["Close"].iloc[h - 1]) / b_base - 1.0) * 100.0
            rec["benchmark_return_pct"] = round(b_ret, 4)
            rec["relative_return_dir_pct"] = round((ret - b_ret) * sign, 4)
        try:  # original trend condition still true at T+n?
            e20 = _f(ind["ema20"].loc[obs_date])
            e50 = _f(ind["ema50"].loc[obs_date])
            rec["trend_intact"] = bool(e20 > e50) if sign > 0 else bool(e20 < e50)
        except Exception:
            pass
        out.append(rec)
    return out


def _find_entry(signal: dict, df: pd.DataFrame, cfg: dict):
    """First bar within the entry window where the scanner's trigger fires."""
    ent = cfg["entry"]
    long_ = signal["direction"] == "LONG"
    trig = _f(signal["entry_trigger"])
    window = _future(df, signal["signal_date"], ent["window_days"])
    if window.empty:
        return None

    if ent["rule"] == "close_confirm_volume":
        past = df[df.index <= pd.Timestamp(signal["signal_date"]).normalize()]
        avg_vol = _f(past["Volume"].astype(float).tail(ent["volume_lookback"]).mean())
        if not math.isfinite(avg_vol) or avg_vol <= 0:
            return None
        for ts, bar in window.iterrows():
            hit = _f(bar["Close"]) >= trig if long_ else _f(bar["Close"]) <= trig
            if hit and _f(bar["Volume"]) >= ent["volume_multiple"] * avg_vol:
                return ts, _f(bar["Close"])
        return None

    for ts, bar in window.iterrows():  # intraday_touch
        if long_ and _f(bar["High"]) >= trig:
            return ts, max(trig, _f(bar["Open"]))
        if not long_ and _f(bar["Low"]) <= trig:
            return ts, min(trig, _f(bar["Open"]))
    return None


def simulate_trade(signal: dict, df: pd.DataFrame, cfg: dict) -> dict:
    """Bull case (target), bear case (stop) and the actual outcome for one signal."""
    long_ = signal["direction"] == "LONG"
    sign = 1.0 if long_ else -1.0
    stop = _f(signal["stop"])
    notional = _f(cfg["position"]["notional_inr"])
    cost_bps = _f(cfg["costs"]["fee_bps_per_side"]) + _f(cfg["costs"]["slippage_bps_per_side"])

    base = {
        "signal_id": signal["signal_id"],
        "stock": signal["stock"],
        "pattern": signal["pattern"],
        "direction": signal["direction"],
        "signal_date": signal["signal_date"],
        "entry_rule": cfg["entry"]["rule"],
        "entry_trigger": round(_f(signal["entry_trigger"]), 4),
        "stop": round(stop, 4),
        "config_costs_bps_per_side": cost_bps,
        "notional_inr": notional,
        "outcome": "NOT_TRIGGERED",
        "entry_date": None, "entry_price": None, "target": None,
        "exit_date": None, "exit_price": None, "holding_days": 0,
        "risk_per_share": None, "r_multiple": None,
        "mfe_r": None, "mae_r": None, "mfe_pct": None, "mae_pct": None,
        "target_hit_first": None, "bull_case_hit": False, "bear_case_hit": False,
        "gross_pnl": 0.0, "costs": 0.0, "net_pnl": 0.0, "net_return_pct": 0.0,
    }

    entry = _find_entry(signal, df, cfg)
    if entry is None:
        window = _future(df, signal["signal_date"], cfg["entry"]["window_days"])
        base["outcome"] = "NOT_TRIGGERED" if len(window) >= cfg["entry"]["window_days"] else "OPEN"
        return base

    entry_date, entry_price = entry
    risk = abs(entry_price - stop)
    if risk <= 0 or entry_price <= 0:
        base["outcome"] = "NOT_TRIGGERED"
        base["invalid_reason"] = "non-positive risk or price"
        return base

    target = entry_price + sign * cfg["exit"]["target_r_multiple"] * risk
    bars = df[df.index >= entry_date].iloc[: cfg["exit"]["max_holding_days"]]

    exit_date, exit_price, outcome, target_first = None, None, None, None
    mfe = mae = 0.0
    for ts, bar in bars.iterrows():
        hi, lo = _f(bar["High"]), _f(bar["Low"])
        mfe = max(mfe, (hi - entry_price) * sign if long_ else (entry_price - lo))
        mae = max(mae, (entry_price - lo) if long_ else (hi - entry_price))
        hit_t = hi >= target if long_ else lo <= target
        hit_s = lo <= stop if long_ else hi >= stop
        if hit_t and hit_s:  # daily bars hide the order within the bar
            stop_first = cfg["exit"]["same_bar_resolution"] == "stop_first"
            exit_price, outcome, target_first = (stop, "STOP", False) if stop_first else (target, "TARGET", True)
        elif hit_t:
            exit_price, outcome, target_first = target, "TARGET", True
        elif hit_s:
            exit_price, outcome, target_first = stop, "STOP", False
        if outcome:
            exit_date = ts
            break

    if outcome is None:
        if len(bars) >= cfg["exit"]["max_holding_days"]:
            exit_date, exit_price, outcome = bars.index[-1], _f(bars["Close"].iloc[-1]), "TIME_STOP"
        else:  # still running — recomputed on the next follow pass
            exit_date, exit_price, outcome = bars.index[-1], _f(bars["Close"].iloc[-1]), "OPEN"

    qty = notional / entry_price
    gross = sign * (exit_price - entry_price) * qty
    costs = (entry_price + exit_price) * qty * cost_bps / 10000.0
    net = gross - costs

    base.update({
        "outcome": outcome,
        "entry_date": entry_date.strftime("%Y-%m-%d"),
        "entry_price": round(entry_price, 4),
        "target": round(target, 4),
        "target_r_multiple": cfg["exit"]["target_r_multiple"],
        "exit_date": exit_date.strftime("%Y-%m-%d"),
        "exit_price": round(exit_price, 4),
        "holding_days": int(len(df[(df.index > entry_date) & (df.index <= exit_date)])),
        "risk_per_share": round(risk, 4),
        "r_multiple": round(sign * (exit_price - entry_price) / risk, 4),
        "mfe_r": round(mfe / risk, 4),
        "mae_r": round(mae / risk, 4),
        "mfe_pct": round(mfe / entry_price * 100.0, 4),
        "mae_pct": round(mae / entry_price * 100.0, 4),
        "target_hit_first": target_first,
        "bull_case_hit": bool(mfe >= cfg["exit"]["target_r_multiple"] * risk),
        "bear_case_hit": bool(mae >= risk),
        "gross_pnl": round(gross, 2),
        "costs": round(costs, 2),
        "net_pnl": round(net, 2),
        "net_return_pct": round(net / notional * 100.0, 4),
        "bull_case": {"price": round(target, 4), "r_multiple": cfg["exit"]["target_r_multiple"]},
        "bear_case": {"price": round(stop, 4), "r_multiple": -1.0},
    })
    return base
