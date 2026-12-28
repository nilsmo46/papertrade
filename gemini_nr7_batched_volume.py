import math
import yfinance as yf
import pandas as pd
import requests
import io
import time
import warnings
from datetime import datetime, timedelta

# --- 1. SUPPRESS WARNINGS ---
warnings.simplefilter(action="ignore", category=FutureWarning)
pd.options.mode.chained_assignment = None

# --- CONFIGURATION ---
SCAN_NIFTY_500 = True
MIN_PRICE = 50
MIN_AVG_VOLUME = 100000
MIN_TURNOVER_CR = 5.0

MIN_BARS = 60
MIN_ROWS_USER = 20
YF_PERIOD = "1y"

BACKTEST_MODE = True
BACKTEST_DATE = "2026-01-03"
BACKTEST_LOOKBACK_DAYS = 60
_MIN_CAL_LOOKBACK_FOR_EMA = 115
BACKTEST_FORWARD_CAL_DAYS = 21

FORWARD_TRADING_DAYS = 5
SCAN_LOOKBACK_DAYS = 100
OUTPUT_MIN_SCORE = 6

BREAKOUT_CONFIRMATION_NOTE = (
    "Bull: close above BUY_ABOVE with ≥1.5× avg volume; "
    "Bear: close below SELL_BELOW with ≥1.5× avg volume"
)


def _normalize_as_of(ts):
    """Timezone-safe timestamp for comparisons."""
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t.normalize()


# --- 2. GET TICKER LIST ---
def get_nifty500_tickers():
    try:
        url = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code == 200:
            df = pd.read_csv(io.StringIO(response.text))
            return [f"{x}.NS" for x in df["Symbol"].tolist()]
        else:
            return ["RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS"]
    except Exception:
        return ["RELIANCE.NS", "TCS.NS"]


def _strip_tz_index(df):
    if df.empty:
        return df
    out = df.copy()
    idx = out.index
    if getattr(idx, "tz", None) is not None:
        out.index = pd.to_datetime(idx, utc=True).tz_convert(None).normalize()
    else:
        out.index = pd.to_datetime(idx).normalize()
    return out


def _future_window(df_full, signal_ts):
    """Up to FORWARD_TRADING_DAYS rows strictly after signal_ts."""
    return df_full[df_full.index > signal_ts].iloc[:FORWARD_TRADING_DAYS]


def _confirm_breakout(
    df_full,
    signal_ts,
    buy_above,
    sell_below,
    bullish,
    vol_mult=1.5,
    vol_lookback=10,
):
    """
    True if a forward bar closes beyond the trigger with volume ≥ vol_mult ×
    average volume of the vol_lookback bars ending on the signal bar.
    Empty forward window or missing volume → False.
    """
    past = df_full[df_full.index <= signal_ts]
    if past.empty or "Volume" not in df_full.columns:
        return False

    avg_vol = float(past["Volume"].astype(float).tail(vol_lookback).mean())
    if not math.isfinite(avg_vol) or avg_vol <= 0:
        return False

    future = _future_window(df_full, signal_ts)
    if future.empty:
        return False

    closes = future["Close"].astype(float)
    volumes = future["Volume"].astype(float)
    vol_ok = volumes >= (vol_mult * avg_vol)

    if bullish:
        return bool(((closes >= buy_above) & vol_ok).any())
    return bool(((closes <= sell_below) & vol_ok).any())


# --- NIFTY REGIME (single fetch, outside stock loop) ---
def fetch_nifty_regime(backtest_mode=False, backtest_date=None):
    """
    nifty_bullish = Nifty close > EMA20 as of evaluation date.
    nifty_close_20d_ago = close 20 trading sessions before that bar (for RS).
    """
    try:
        if backtest_mode and backtest_date is not None:
            as_of = _normalize_as_of(backtest_date)
            start = as_of - timedelta(days=180)
            end_excl = as_of + timedelta(days=1)
            d = yf.download(
                "^NSEI",
                start=start.strftime("%Y-%m-%d"),
                end=end_excl.strftime("%Y-%m-%d"),
                interval="1d",
                progress=False,
                threads=False,
            )
        else:
            d = yf.download(
                "^NSEI",
                period="6mo",
                interval="1d",
                progress=False,
                threads=False,
            )

        if d.empty:
            return None
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
        d = d.dropna()
        d = _strip_tz_index(d)

        if backtest_mode and backtest_date is not None:
            as_of = _normalize_as_of(backtest_date)
            d = d[d.index <= as_of]

        if len(d) < 25:
            return None

        close = d["Close"].astype(float)
        ema20_s = close.ewm(span=20, adjust=False).mean()
        last = float(close.iloc[-1])
        ema20 = float(ema20_s.iloc[-1])

        nifty_close_20d_ago = None
        if len(close) >= 21:
            nifty_close_20d_ago = float(close.iloc[-21])

        return {
            "close": last,
            "ema20": ema20,
            "nifty_bullish": last > ema20,
            "nifty_close_20d_ago": nifty_close_20d_ago,
        }
    except Exception:
        return None


# --- 3. ROBUST DATA DOWNLOADER ---
def fetch_data_robust(tickers, backtest_mode=False, backtest_date=None):
    chunk_size = 50
    all_data = {}

    if backtest_mode and backtest_date is not None:
        as_of = _normalize_as_of(backtest_date)
        hist_cal = max(BACKTEST_LOOKBACK_DAYS, _MIN_CAL_LOOKBACK_FOR_EMA)
        start_dt = as_of - timedelta(days=hist_cal)
        end_excl = as_of + timedelta(days=BACKTEST_FORWARD_CAL_DAYS + 1)
        start_s = start_dt.strftime("%Y-%m-%d")
        end_s = end_excl.strftime("%Y-%m-%d")
        print(
            f"⬇️ Downloading data for {len(tickers)} stocks in batches "
            f"(backtest window {start_s} .. exclusive {end_s})..."
        )
    else:
        start_s = end_s = None
        print(f"⬇️ Downloading data for {len(tickers)} stocks in batches...")

    for i in range(0, len(tickers), chunk_size):
        batch = tickers[i : i + chunk_size]
        attempts = 0
        while attempts < 3:
            try:
                if backtest_mode and backtest_date is not None:
                    data = yf.download(
                        batch,
                        start=start_s,
                        end=end_s,
                        interval="1d",
                        group_by="ticker",
                        progress=False,
                        threads=False,
                    )
                else:
                    data = yf.download(
                        batch,
                        period=YF_PERIOD,
                        interval="1d",
                        group_by="ticker",
                        progress=False,
                        threads=False,
                    )

                if not data.empty:
                    for ticker in batch:
                        try:
                            if ticker in data.columns.levels[0]:
                                sub = data[ticker].dropna()
                                all_data[ticker] = _strip_tz_index(sub)
                            elif len(batch) == 1:
                                sub = data.dropna()
                                all_data[ticker] = _strip_tz_index(sub)
                        except Exception:
                            pass
                    break
            except Exception:
                time.sleep(1)
                attempts += 1

    return all_data


def _compute_indicators(df):
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    volume = df["Volume"].astype(float)

    ranges = high - low
    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()

    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(span=14, adjust=False).mean()
    atr_pct = (atr / close) * 100.0

    high_20 = high.rolling(20, min_periods=20).max()
    low_20 = low.rolling(20, min_periods=20).min()

    return {
        "ranges": ranges,
        "ema20": ema20,
        "ema50": ema50,
        "atr_pct": atr_pct,
        "high_20": high_20,
        "low_20": low_20,
        "volume": volume,
    }


def _forward_metrics(df_full, signal_ts, bullish_trend, breakout_high, breakdown_low):
    """
    Forward window after signal_ts. Returns NaN if no forward rows or invalid refs.
    """
    future = _future_window(df_full, signal_ts)
    if future.empty:
        return float("nan"), float("nan")

    fh = float(future["High"].astype(float).max())
    fl = float(future["Low"].astype(float).min())

    if bullish_trend and breakout_high > 0:
        move = (fh - breakout_high) / breakout_high * 100.0
        drawdown = max(0.0, (breakout_high - fl) / breakout_high * 100.0)
    elif not bullish_trend and breakdown_low > 0:
        move = (breakdown_low - fl) / breakdown_low * 100.0
        drawdown = max(0.0, (fh - breakdown_low) / breakdown_low * 100.0)
    else:
        return float("nan"), float("nan")

    return round(move, 2), round(drawdown, 2)


def _recent_signal_indices(df, lookback_days=None):
    """Indexes covering the last `lookback_days` (default SCAN_LOOKBACK_DAYS) sessions."""
    if df.empty:
        return []
    lookback = SCAN_LOOKBACK_DAYS if lookback_days is None else int(lookback_days)
    min_idx = max(MIN_ROWS_USER, MIN_BARS) - 1
    start = max(min_idx, len(df) - lookback)
    return range(start, len(df))


def _build_signal_context(df, ind, i, nifty_regime=None):
    """Shared liquidity, trend, and regime filters for a candidate signal bar."""
    last_close = float(df["Close"].iloc[i])
    volume = ind["volume"].astype(float)

    avg_volume_10d = float(volume.iloc[max(0, i - 9) : i + 1].mean())
    turnover_cr = (last_close * avg_volume_10d) / 10000000

    if last_close < MIN_PRICE:
        return None
    if avg_volume_10d < MIN_AVG_VOLUME:
        return None
    if turnover_cr < MIN_TURNOVER_CR:
        return None

    if i < 5:
        return None

    ema20_now = float(ind["ema20"].iloc[i])
    ema50_now = float(ind["ema50"].iloc[i])
    ema50_5d = float(ind["ema50"].iloc[i - 5])

    bullish_trend = ema20_now > ema50_now and ema50_now > ema50_5d
    bearish_trend = ema20_now < ema50_now and ema50_now < ema50_5d
    if not bullish_trend and not bearish_trend:
        return None

    market_aligned = None
    if nifty_regime is not None:
        nb = nifty_regime["nifty_bullish"]
        market_aligned = (bullish_trend and nb) or (bearish_trend and not nb)

    vol_today = float(volume.iloc[i])
    prev_volumes = volume.iloc[max(0, i - 10) : i].tail(10)
    if prev_volumes.empty:
        return None

    avg_vol_10_ex_today = float(prev_volumes.mean())
    if avg_vol_10_ex_today <= 0:
        return None

    volume_dryup = vol_today < 0.8 * avg_vol_10_ex_today
    if not volume_dryup:
        return None

    hh20 = float(ind["high_20"].iloc[i])
    ll20 = float(ind["low_20"].iloc[i])
    if math.isnan(hh20) or math.isnan(ll20):
        return None

    distance_from_high_pct = (
        (hh20 - last_close) / hh20 * 100.0 if hh20 > 0 else 999.0
    )
    distance_from_low_pct = (
        (last_close - ll20) / ll20 * 100.0 if ll20 > 0 else 999.0
    )

    if bullish_trend and distance_from_high_pct > 5.0:
        return None
    if bearish_trend and distance_from_low_pct > 5.0:
        return None

    atr_pct_now = float(ind["atr_pct"].iloc[i])
    if math.isnan(atr_pct_now) or atr_pct_now < 1.5:
        return None

    rs = float("nan")
    n20 = nifty_regime.get("nifty_close_20d_ago") if nifty_regime is not None else None
    if (
        nifty_regime is not None
        and n20 is not None
        and n20 > 0
        and i >= 20
        and nifty_regime.get("close", 0) > 0
    ):
        c_20 = float(df["Close"].iloc[i - 20])
        if c_20 > 0:
            stock_return = (last_close / c_20) - 1.0
            nifty_return = (nifty_regime["close"] / n20) - 1.0
            rs = stock_return - nifty_return

    prev_c = float(df["Close"].iloc[i - 1])
    if prev_c <= 0:
        return None

    open_now = float(df["Open"].iloc[i])
    gap_pct = (open_now - prev_c) / prev_c * 100.0
    signal_ts = df.index[i]

    return {
        "last_close": last_close,
        "turnover_cr": turnover_cr,
        "bullish_trend": bullish_trend,
        "bearish_trend": bearish_trend,
        "trend": "BULLISH" if bullish_trend else "BEARISH",
        "market_aligned": market_aligned,
        "market_aligned_label": (
            "Unknown"
            if market_aligned is None
            else ("Yes" if market_aligned else "No")
        ),
        "volume_dryup": volume_dryup,
        "distance_from_high_pct": distance_from_high_pct,
        "distance_from_low_pct": distance_from_low_pct,
        "atr_pct_now": atr_pct_now,
        "rs": rs,
        "gap_pct": gap_pct,
        "signal_ts": signal_ts,
        "signal_date": signal_ts.strftime("%Y-%m-%d"),
        "buffer": 0.10 if last_close > 1000 else 0.05,
    }


def _score_setup(context, compression_score=0, extra_bonus=0):
    """
    Setup-time score only (no forward RR / breakout outcomes).
    Safe to rank live and backtest candidates the same way.
    """
    score = 2
    score += compression_score

    if context["volume_dryup"]:
        score += 1
    if context["bullish_trend"] and context["distance_from_high_pct"] < 3.0:
        score += 2
    if context["bearish_trend"] and context["distance_from_low_pct"] < 3.0:
        score += 2
    if context["atr_pct_now"] > 2.0:
        score += 2

    score += extra_bonus

    if abs(context["gap_pct"]) > 0.5:
        score += 1

    if context.get("market_aligned") is True:
        score += 1

    rs = context["rs"]
    if not math.isnan(rs):
        if context["bullish_trend"] and rs > 0:
            score += 2
        if context["bearish_trend"] and rs < 0:
            score += 2

    return min(score, 15)


def _sort_scan_results(rows):
    results = pd.DataFrame(rows)
    if results.empty:
        return results

    # Rank by setup quality + liquidity; RR is outcome-only (not primary).
    sort_columns = ["Score", "Liquidity_Cr", "Signal_Date"]
    ascending = [False, False, False]

    if "Market_Aligned" in results.columns:
        aligned_order = {"Yes": 2, "No": 1, "Unknown": 0}
        results["_market_aligned_sort"] = (
            results["Market_Aligned"].map(aligned_order).fillna(0)
        )
        sort_columns = ["_market_aligned_sort"] + sort_columns
        ascending = [False] + ascending

    results = results.sort_values(
        by=sort_columns,
        ascending=ascending,
        na_position="last",
    ).reset_index(drop=True)

    if "_market_aligned_sort" in results.columns:
        results = results.drop(columns="_market_aligned_sort")

    return results


# --- 4. ANALYZER ---
def find_nr7_setups(
    stock_data_dict,
    nifty_regime=None,
    backtest_mode=False,
    backtest_date=None,
    scan_lookback_days=None,
):
    valid_setups = []
    print("\n🔍 Analyzing Liquidity & Patterns...")

    as_of = None
    if backtest_mode and backtest_date is not None:
        as_of = _normalize_as_of(backtest_date)

    for ticker, raw_df in stock_data_dict.items():
        try:
            df_full = raw_df.copy()
            df_full = df_full.dropna()
            if df_full.empty:
                continue

            if backtest_mode and as_of is not None:
                df = df_full[df_full.index <= as_of].copy()
            else:
                df = df_full

            if len(df) < max(MIN_ROWS_USER, MIN_BARS):
                continue

            ind = _compute_indicators(df)
            for i in _recent_signal_indices(df, scan_lookback_days):
                last_7_ranges = ind["ranges"].iloc[i - 6 : i + 1]
                if len(last_7_ranges) < 7:
                    continue

                current_range = float(last_7_ranges.iloc[-1])
                mean_7 = float(last_7_ranges.mean())
                if mean_7 <= 0:
                    continue

                tightness = current_range / mean_7
                if tightness > 0.7:
                    continue

                is_nr7 = current_range == float(last_7_ranges.min())
                if not is_nr7:
                    continue

                context = _build_signal_context(df, ind, i, nifty_regime=nifty_regime)
                if context is None:
                    continue

                last_4_ranges = ind["ranges"].iloc[max(0, i - 3) : i + 1]
                is_nr4 = (
                    len(last_4_ranges) >= 4
                    and float(last_4_ranges.iloc[-1]) == float(last_4_ranges.min())
                )

                high_trigger = float(df["High"].iloc[i])
                low_trigger = float(df["Low"].iloc[i])
                buy_above = high_trigger + context["buffer"]
                sell_below = low_trigger - context["buffer"]

                future = _future_window(df_full, context["signal_ts"])
                breakout_confirmed = _confirm_breakout(
                    df_full,
                    context["signal_ts"],
                    buy_above,
                    sell_below,
                    context["bullish_trend"],
                )

                rr_val = float("nan")
                risk = abs(high_trigger - low_trigger)
                if not future.empty and risk > 0:
                    fh = float(future["High"].astype(float).max())
                    fl = float(future["Low"].astype(float).min())
                    if context["bullish_trend"]:
                        reward = fh - buy_above
                    else:
                        reward = sell_below - fl
                    rr_val = reward / risk

                f_move, f_dd = _forward_metrics(
                    df_full,
                    context["signal_ts"],
                    context["bullish_trend"],
                    high_trigger,
                    low_trigger,
                )

                score = _score_setup(
                    context,
                    compression_score=2 if tightness < 0.5 else 0,
                    extra_bonus=1 if is_nr4 else 0,
                )

                status = (
                    "Breakout Confirmed"
                    if breakout_confirmed
                    else "Setup Armed"
                )

                valid_setups.append(
                    {
                        "Signal_Date": context["signal_date"],
                        "Pattern": "NR7",
                        "Stock": ticker.replace(".NS", ""),
                        "Status": status,
                        "Price": round(context["last_close"], 2),
                        "Liquidity_Cr": round(context["turnover_cr"], 2),
                        "Trend": context["trend"],
                        "Market_Aligned": context["market_aligned_label"],
                        "Squeeze_%": round(
                            (current_range / context["last_close"]) * 100.0, 2
                        ),
                        "Score": score,
                        "Tightness": round(tightness, 4),
                        "ATR_pct": round(context["atr_pct_now"], 2),
                        "Distance_from_high": round(
                            context["distance_from_high_pct"], 2
                        ),
                        "Distance_from_low": round(
                            context["distance_from_low_pct"], 2
                        ),
                        "RR": round(rr_val, 4)
                        if math.isfinite(rr_val)
                        else float("nan"),
                        "Relative_Strength": round(context["rs"], 6)
                        if math.isfinite(context["rs"])
                        else float("nan"),
                        "Breakout_Confirmed": breakout_confirmed,
                        "Forward_5D_Move": f_move,
                        "Forward_5D_Drawdown": f_dd,
                        "BUY_ABOVE": round(buy_above, 2),
                        "SELL_BELOW": round(sell_below, 2),
                        "StopLoss_Long": round(low_trigger, 2),
                        "StopLoss_Short": round(high_trigger, 2),
                        "Time_Stop_Note": "Cancel if not triggered in 2-3 sessions",
                        "Breakout_Confirmation_Note": BREAKOUT_CONFIRMATION_NOTE,
                    }
                )

        except Exception:
            continue

    return _sort_scan_results(valid_setups)


def find_inside_candle_setups(
    stock_data_dict,
    nifty_regime=None,
    backtest_mode=False,
    backtest_date=None,
    scan_lookback_days=None,
):
    valid_setups = []
    print("\n🔍 Analyzing Inside Candle Patterns...")

    as_of = None
    if backtest_mode and backtest_date is not None:
        as_of = _normalize_as_of(backtest_date)

    for ticker, raw_df in stock_data_dict.items():
        try:
            df_full = raw_df.copy()
            df_full = df_full.dropna()
            if df_full.empty:
                continue

            if backtest_mode and as_of is not None:
                df = df_full[df_full.index <= as_of].copy()
            else:
                df = df_full

            if len(df) < max(MIN_ROWS_USER, MIN_BARS):
                continue

            ind = _compute_indicators(df)

            for i in _recent_signal_indices(df, scan_lookback_days):
                if i < 1:
                    continue

                mother_high = float(df["High"].iloc[i - 1])
                mother_low = float(df["Low"].iloc[i - 1])
                inside_high = float(df["High"].iloc[i])
                inside_low = float(df["Low"].iloc[i])

                if not (inside_high <= mother_high and inside_low >= mother_low):
                    continue

                mother_range = mother_high - mother_low
                inside_range = inside_high - inside_low
                if mother_range <= 0:
                    continue

                context = _build_signal_context(df, ind, i, nifty_regime=nifty_regime)
                if context is None:
                    continue

                compression = inside_range / mother_range
                buy_above = mother_high + context["buffer"]
                sell_below = mother_low - context["buffer"]

                future = _future_window(df_full, context["signal_ts"])
                breakout_confirmed = _confirm_breakout(
                    df_full,
                    context["signal_ts"],
                    buy_above,
                    sell_below,
                    context["bullish_trend"],
                )

                rr_val = float("nan")
                risk = abs(mother_high - mother_low)
                if not future.empty and risk > 0:
                    fh = float(future["High"].astype(float).max())
                    fl = float(future["Low"].astype(float).min())
                    if context["bullish_trend"]:
                        reward = fh - buy_above
                    else:
                        reward = sell_below - fl
                    rr_val = reward / risk

                f_move, f_dd = _forward_metrics(
                    df_full,
                    context["signal_ts"],
                    context["bullish_trend"],
                    mother_high,
                    mother_low,
                )

                compression_score = 0
                if compression < 0.5:
                    compression_score = 2
                elif compression < 0.65:
                    compression_score = 1

                score = _score_setup(
                    context,
                    compression_score=compression_score,
                )

                status = (
                    "Breakout Confirmed"
                    if breakout_confirmed
                    else "Setup Armed"
                )

                valid_setups.append(
                    {
                        "Signal_Date": context["signal_date"],
                        "Pattern": "INSIDE_CANDLE",
                        "Stock": ticker.replace(".NS", ""),
                        "Status": status,
                        "Price": round(context["last_close"], 2),
                        "Liquidity_Cr": round(context["turnover_cr"], 2),
                        "Trend": context["trend"],
                        "Market_Aligned": context["market_aligned_label"],
                        "Compression": round(compression, 4),
                        "ATR_pct": round(context["atr_pct_now"], 2),
                        "Distance_from_high": round(
                            context["distance_from_high_pct"], 2
                        ),
                        "Distance_from_low": round(
                            context["distance_from_low_pct"], 2
                        ),
                        "Score": score,
                        "RR": round(rr_val, 4)
                        if math.isfinite(rr_val)
                        else float("nan"),
                        "Relative_Strength": round(context["rs"], 6)
                        if math.isfinite(context["rs"])
                        else float("nan"),
                        "Breakout_Confirmed": breakout_confirmed,
                        "Forward_5D_Move": f_move,
                        "Forward_5D_Drawdown": f_dd,
                        "Mother_High": round(mother_high, 2),
                        "Mother_Low": round(mother_low, 2),
                        "Inside_High": round(inside_high, 2),
                        "Inside_Low": round(inside_low, 2),
                        "BUY_ABOVE": round(buy_above, 2),
                        "SELL_BELOW": round(sell_below, 2),
                        "StopLoss_Long": round(mother_low, 2),
                        "StopLoss_Short": round(mother_high, 2),
                        "Time_Stop_Note": "Cancel if not triggered in 2-3 sessions",
                        "Breakout_Confirmation_Note": BREAKOUT_CONFIRMATION_NOTE,
                    }
                )

        except Exception:
            continue

    return _sort_scan_results(valid_setups)


def _print_expectancy_summary(results: pd.DataFrame) -> None:
    """Aggregate forward P&L proxy after scan (backtest rows with valid moves)."""
    if results.empty or "Forward_5D_Move" not in results.columns:
        return
    m = pd.to_numeric(results["Forward_5D_Move"], errors="coerce").dropna()
    if m.empty:
        return

    win_rate = float((m > 0).mean())
    wins = m[m > 0]
    losses = m[m <= 0]
    avg_win = float(wins.mean()) if not wins.empty else 0.0
    avg_loss = float(losses.mean()) if not losses.empty else 0.0
    expectancy = (win_rate * avg_win) + ((1.0 - win_rate) * avg_loss)

    print("\n" + "=" * 50)
    print("📊 EXPECTANCY (Forward_5D_Move %)")
    print("=" * 50)
    print(f"Win Rate (%):     {win_rate * 100:.2f}")
    print(f"Average Win:      {avg_win:.4f}")
    print(f"Average Loss:     {avg_loss:.4f}")
    print(f"Expectancy:       {expectancy:.4f}")
    print("=" * 50)


# --- EXECUTION ---
if __name__ == "__main__":
    start_time = time.time()
    print(f"🚀 STARTING SCAN (Min Turnover: ₹{MIN_TURNOVER_CR} Cr)")
    if BACKTEST_MODE:
        print(f"📅 BACKTEST_MODE as of {BACKTEST_DATE}")

    nifty_regime = fetch_nifty_regime(
        backtest_mode=BACKTEST_MODE,
        backtest_date=BACKTEST_DATE if BACKTEST_MODE else None,
    )
    if nifty_regime is None:
        print("⚠️ Nifty regime unavailable — market trend filter skipped.")
    else:
        n20 = nifty_regime.get("nifty_close_20d_ago")
        n20_s = f"{n20:.2f}" if n20 is not None else "n/a"
        print(
            f"📈 Nifty: close={nifty_regime['close']:.2f}, "
            f"EMA20={nifty_regime['ema20']:.2f}, "
            f"nifty_bullish={nifty_regime['nifty_bullish']}, "
            f"close_20d_ago={n20_s}"
        )

    tickers = get_nifty500_tickers()
    stock_data = fetch_data_robust(
        tickers,
        backtest_mode=BACKTEST_MODE,
        backtest_date=BACKTEST_DATE if BACKTEST_MODE else None,
    )

    results = find_nr7_setups(
        stock_data,
        nifty_regime=nifty_regime,
        backtest_mode=BACKTEST_MODE,
        backtest_date=BACKTEST_DATE if BACKTEST_MODE else None,
    )

    if not results.empty:
        n_all = len(results)
        results = results[results["Score"] >= OUTPUT_MIN_SCORE].copy()
        if results.empty:
            print(
                f"\n⚠️ {n_all} raw setup(s) found; none meet Score>={OUTPUT_MIN_SCORE}. "
                "Lower OUTPUT_MIN_SCORE to see more."
            )
        else:
            results = results.sort_values(
                by=["Score", "RR", "Liquidity_Cr"],
                ascending=[False, False, False],
                na_position="last",
            )

            print("\n" + "=" * 100)
            print(
                f"🔥 {len(results)} setups (Score>={OUTPUT_MIN_SCORE}, from {n_all} raw NR7 candidates)"
            )
            print("=" * 100)

            cols = [
                "Stock",
                "Price",
                "Trend",
                "Score",
                "RR",
                "Relative_Strength",
                "Breakout_Confirmed",
                "Tightness",
                "ATR_pct",
                "Distance_from_high",
                "Distance_from_low",
                "Forward_5D_Move",
                "Forward_5D_Drawdown",
                "Liquidity_Cr",
                "BUY_ABOVE",
                "SELL_BELOW",
            ]
            print(results[cols].to_string(index=False))

            _print_expectancy_summary(results)

            tag = (
                BACKTEST_DATE.replace("-", "")
                if BACKTEST_MODE
                else datetime.now().strftime("%Y-%m-%d")
            )
            filename = f"NR7_Liquid_Scan_{tag}.csv"
            results.to_csv(filename, index=False)
            print(f"\n💾 Saved to: {filename}")
    else:
        print("\n⚠️ No stocks matched your criteria today.")

    print(f"\n✅ Scan Completed in {round(time.time() - start_time, 2)} seconds.")
