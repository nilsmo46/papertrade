"""Price/benchmark/sector access. Thin wrapper over the scanner's own yfinance helpers
plus a local cache so a backtest downloads the universe once, not once per date.
"""

from __future__ import annotations

import io
import json
import logging
import time
from datetime import timedelta
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

from gemini_nr7_batched_volume import _normalize_as_of, _strip_tz_index

from .core import CACHE_DIR, _sha

log = logging.getLogger("experiment.data")
NSE_LIST_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"


def _cache_path(key: str, ext: str) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / f"{key}.{ext}"


def universe(limit_tickers: list[str] | None = None) -> tuple[list[str], dict[str, str]]:
    """Nifty 500 constituents + symbol->industry map (cached; the list is *current*
    membership, which is the survivorship-bias caveat recorded in every run)."""
    p = _cache_path("nifty500", "json")
    payload = None
    if p.exists():
        payload = json.loads(p.read_text())
    else:
        try:
            r = requests.get(NSE_LIST_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            payload = {
                "fetched_at": pd.Timestamp.utcnow().isoformat(),
                "sectors": dict(zip(df["Symbol"].astype(str), df["Industry"].astype(str))),
            }
            p.write_text(json.dumps(payload))
        except Exception as exc:  # offline / NSE blocking -> tiny fallback
            log.warning("nifty500 list unavailable (%s), using fallback universe", exc)
            payload = {"sectors": {s: "Unknown" for s in ("RELIANCE", "TCS", "INFY", "HDFCBANK")}}

    sectors = payload["sectors"]
    tickers = [f"{s}.NS" for s in sectors]
    if limit_tickers:
        want = {t if t.endswith(".NS") else f"{t}.NS" for t in limit_tickers}
        tickers = [t for t in want]
    return tickers, sectors


def download(tickers: list[str], start, end, use_cache: bool = True) -> dict[str, pd.DataFrame]:
    """Daily OHLCV per ticker, tz-stripped and normalised, cached by (tickers, span)."""
    start_s = _normalize_as_of(start).strftime("%Y-%m-%d")
    end_s = (_normalize_as_of(end) + timedelta(days=1)).strftime("%Y-%m-%d")
    key = "bars_" + _sha("|".join(sorted(tickers)) + start_s + end_s, 16)
    p = _cache_path(key, "pkl")
    if use_cache and p.exists():
        log.info("using cached bars %s (%s..%s)", p.name, start_s, end_s)
        return pd.read_pickle(p)

    out: dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), 50):
        batch = tickers[i : i + 50]
        for attempt in range(3):
            try:
                data = yf.download(
                    batch, start=start_s, end=end_s, interval="1d",
                    group_by="ticker", progress=False, threads=False, auto_adjust=False,
                )
                if data.empty:
                    break
                for t in batch:
                    try:
                        sub = data[t].dropna() if isinstance(data.columns, pd.MultiIndex) else data.dropna()
                        if not sub.empty:
                            out[t] = _strip_tz_index(sub)
                    except Exception:
                        pass
                break
            except Exception as exc:
                log.warning("download retry %d for batch %d: %s", attempt + 1, i, exc)
                time.sleep(1)
    if use_cache and out:
        pd.to_pickle(out, p)
    return out


def benchmark(symbol: str, start, end, use_cache: bool = True) -> pd.DataFrame:
    bars = download([symbol], start, end, use_cache=use_cache)
    return bars.get(symbol, pd.DataFrame())


def regime_from_frame(bench: pd.DataFrame, as_of) -> dict | None:
    """Same math as scanner.fetch_nifty_regime, computed locally from cached bars
    (truncated to <= as_of, EMA seeded on the same ~180 calendar days) so a
    backtest never leaks tomorrow's index level into today's signal."""
    if bench is None or bench.empty:
        return None
    ts = _normalize_as_of(as_of)
    d = bench[(bench.index <= ts) & (bench.index > ts - timedelta(days=180))].dropna()
    if len(d) < 25:
        return None
    close = d["Close"].astype(float)
    last = float(close.iloc[-1])
    ema20 = float(close.ewm(span=20, adjust=False).mean().iloc[-1])
    return {
        "close": last,
        "ema20": ema20,
        "nifty_bullish": last > ema20,
        "nifty_close_20d_ago": float(close.iloc[-21]) if len(close) >= 21 else None,
    }


def trading_days(bench: pd.DataFrame) -> pd.DatetimeIndex:
    """Real NSE session calendar, taken from the benchmark's own bars."""
    return pd.DatetimeIndex([]) if bench is None or bench.empty else bench.index.sort_values()
