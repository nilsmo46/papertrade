"""Market data for the paper engine.

`HybridData` is what the engine uses: a broker feed when one is available,
Yahoo otherwise. The broker feed is Kotak Neo when neo.env holds a consumer key
(no daily login needed), else today's Kite session. Cash strategies keep running
on Yahoo without either; options strategies need a broker feed (Yahoo has no
NSE option prices) and sit out.
The daily Nifty 500 scan always uses Yahoo, so it stays identical to the
experiment harness's scanner path.

Symbols: NSE tradingsymbols ("RELIANCE"), "NIFTY" for the index, NFO
tradingsymbols for option contracts. Bars: naive-IST index, columns o/h/l/c/v.
"""

from __future__ import annotations

import io
import json
import logging
import time
from datetime import date, datetime, timedelta

import pandas as pd
import requests
import yfinance as yf

from experiment import market_data as md
from experiment.cli import _scan_one_day

from .core import CACHE_DIR, IST

log = logging.getLogger("papertrade.data")
NIFTY50_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv"
NIFTY50_FALLBACK = (
    "RELIANCE HDFCBANK ICICIBANK INFY TCS BHARTIARTL ITC LT SBIN AXISBANK KOTAKBANK HINDUNILVR "
    "BAJFINANCE M&M MARUTI SUNPHARMA HCLTECH TATAMOTORS NTPC TITAN ULTRACEMCO POWERGRID ASIANPAINT"
).split()
YAHOO_INDEX = {"NIFTY": "^NSEI"}


def _yahoo(sym: str) -> str:
    return YAHOO_INDEX.get(sym, f"{sym}.NS")


def _unyahoo(ticker: str) -> str:
    return next((k for k, v in YAHOO_INDEX.items() if v == ticker), ticker.removesuffix(".NS"))


class YahooData:
    options_ready = False

    def watchlist(self, name: str | list[str]) -> list[str]:
        if isinstance(name, list):
            return name
        if name == "NIFTY500":  # same list (and cache) as the scanner
            return [t.removesuffix(".NS") for t in md.universe()[0]]
        if name != "NIFTY50":
            raise ValueError(f"unknown watchlist {name!r}")
        p = CACHE_DIR / "nifty50.json"
        if p.exists() and time.time() - p.stat().st_mtime < 7 * 86400:
            return json.loads(p.read_text())
        try:
            r = requests.get(NIFTY50_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            r.raise_for_status()
            syms = pd.read_csv(io.StringIO(r.text))["Symbol"].astype(str).tolist()
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(syms))
            return syms
        except Exception as exc:
            log.warning("nifty50 list unavailable (%s), using fallback", exc)
            return json.loads(p.read_text()) if p.exists() else NIFTY50_FALLBACK

    def scan(self, today: date, patterns: list[str]) -> tuple[list[dict], str | None]:
        """Scanner rows for the last session completed before `today`."""
        bench = md.benchmark("^NSEI", today - timedelta(days=400), today - timedelta(days=1), use_cache=False)
        if bench.empty:
            return [], None
        as_of = bench.index[-1]
        tickers, _ = md.universe()
        bars = md.download(tickers, as_of - timedelta(days=400), as_of, use_cache=False)
        rows, _, n = _scan_one_day(bars, bench, as_of, {"universe": {"patterns": patterns}})
        log.info("scanned %d tickers for %s -> %d setups", n, as_of.date(), len(rows))
        return rows, as_of.strftime("%Y-%m-%d")

    def _download(self, symbols: list[str], **kw) -> dict[str, pd.DataFrame]:
        out: dict[str, pd.DataFrame] = {}
        tickers = [_yahoo(s) for s in symbols]
        for i in range(0, len(tickers), 50):
            batch = tickers[i : i + 50]
            try:
                data = yf.download(batch, group_by="ticker", progress=False, threads=False, auto_adjust=False, **kw)
            except Exception as exc:
                log.warning("yahoo download failed for batch %d: %s", i, exc)
                continue
            if data is None or data.empty:
                continue
            for t in batch:
                try:
                    sub = data[t] if isinstance(data.columns, pd.MultiIndex) else data
                    sub = sub[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
                except KeyError:
                    continue
                if sub.empty:
                    continue
                idx = sub.index
                idx = idx.tz_convert(IST).tz_localize(None) if idx.tz is not None else idx
                sub = sub.set_axis(idx).rename(
                    columns={"Open": "o", "High": "h", "Low": "l", "Close": "c", "Volume": "v"})
                out[_unyahoo(t)] = sub.astype(float)
        return out

    def intraday(self, symbols: list[str], day: date) -> dict[str, pd.DataFrame]:
        """Today's 1m bars per symbol."""
        frames = self._download(symbols, period="1d", interval="1m")
        return {s: df[df.index.date == day] for s, df in frames.items() if (df.index.date == day).any()}

    def daily(self, symbols: list[str], days: int, before: date) -> dict[str, pd.DataFrame]:
        frames = self._download(symbols, start=(before - timedelta(days=days)).isoformat(),
                                end=before.isoformat(), interval="1d")
        return {s: df.set_axis(df.index.normalize()) for s, df in frames.items()}

    def spot_history(self, symbol: str, days: int, before: date) -> pd.DataFrame:
        df = self._download([symbol], period="7d", interval="1m").get(symbol, pd.DataFrame())
        return df[(df.index.date < before) & (df.index.date >= before - timedelta(days=days))] if not df.empty else df


class HybridData:
    """Broker feed when available, Yahoo otherwise. Re-checks credentials on every
    call, so adding neo.env or running `python -m papertrade login` mid-morning
    takes effect without restarting the engine. `source` (config "data_source"):
    "auto" (Neo, then Kite), "neo", "kite" or "yahoo"."""

    def __init__(self, yahoo: YahooData | None = None, source: str = "auto"):
        self.yahoo = yahoo or YahooData()
        self.source = source
        self._feed = None
        self._feed_key: str | None = None
        self._dead_key: str | None = None  # credential rejected: stop retrying it

    @property
    def feed(self):
        """The broker data object (NeoData or KiteData), or None."""
        from . import kite as k
        from . import neo as n

        key, make = None, None
        if self.source in ("auto", "neo") and (ck := n.consumer_key()):
            key, make, who = f"neo:{ck}", lambda: n.NeoData(ck), "Kotak Neo"
        elif self.source in ("auto", "kite") and (s := k.load_session()):
            key, make, who = f"kite:{s['access_token']}", lambda: k.KiteData(k.credentials()[0], s["access_token"]), \
                f"Kite session for {s['user_id']} ({s['date']})"
        if key is None or key == self._dead_key:
            return None
        if key != self._feed_key:
            self._feed, self._feed_key = make(), key
            log.info("market data: %s", who)
        return self._feed

    kite = feed  # older name, still used by the backtest CLI

    @property
    def options_ready(self) -> bool:
        return self.feed is not None

    def tradable(self, symbol: str) -> bool:
        """False only when the broker feed is up and doesn't list the symbol."""
        ok = self._try_kite(lambda kd, s: kd.tradable(s) if hasattr(kd, "tradable") else True, symbol)
        return ok is not False

    def _try_kite(self, fn, *a):
        kd = self.feed
        if kd is None:
            return None
        try:
            return fn(kd, *a)
        except Exception as exc:
            if type(exc).__name__ == "TokenException":
                log.error("Kite token rejected: run `python -m papertrade login`; falling back to Yahoo")
                self._dead_key = self._feed_key
            else:
                log.warning("%s call failed (%s), falling back to Yahoo", getattr(kd, "source", "broker"), exc)
            return None

    # ---- delegated

    def watchlist(self, name):
        return self.yahoo.watchlist(name)

    def scan(self, today, patterns):
        return self.yahoo.scan(today, patterns)

    def intraday(self, symbols, day):
        cash = [s for s in symbols if not self.is_option(s)]
        out = self._try_kite(lambda kd, s, d: kd.intraday(s, d), symbols, day)
        return out if out is not None else self.yahoo.intraday(cash, day)

    def daily(self, symbols, days, before):
        out = self._try_kite(lambda kd, *a: kd.daily(*a), symbols, days, before)
        return out if out is not None else self.yahoo.daily(symbols, days, before)

    def spot_history(self, symbol, days, before):
        out = self._try_kite(lambda kd, *a: kd.spot_history(*a), symbol, days, before)
        return out if out is not None else self.yahoo.spot_history(symbol, days, before)

    # ---- options (Kite only)

    @staticmethod
    def is_option(symbol: str) -> bool:
        return symbol.endswith(("CE", "PE")) and any(ch.isdigit() for ch in symbol)

    def expiries(self, name="NIFTY"):
        return self._try_kite(lambda kd, n: kd.expiries(n), name) or []

    def contract(self, name, expiry, strike, right):
        return self._try_kite(lambda kd, *a: kd.contract(*a), name, expiry, strike, right)

    def option_price(self, symbol: str, t: datetime, side: str, spread_points: float) -> tuple[float, str] | None:
        """Price to buy (side='buy') or sell an option at bar time t.

        Live (t within 3 min of now): the quote's ask/bid. Catch-up replay: that
        minute's candle close +/- half the configured spread. The source is
        returned so live and replayed fills are never pooled unknowingly.
        """
        now = datetime.now(IST).replace(tzinfo=None)
        if now - t <= timedelta(minutes=3):
            q = (self._try_kite(lambda kd, s: kd.quote(s), [symbol]) or {}).get(symbol)
            if q:
                px = q["ask"] if side == "buy" else q["bid"]
                if px:
                    return float(px), "quote_bidask"
        bars = self._try_kite(lambda kd, s, a, b, i: kd.candles(s, a, b, i), symbol, t, t + timedelta(minutes=1),
                              "minute")
        if bars is None or bars.empty:
            return None
        close = float(bars["c"].iloc[0])
        half = spread_points / 2
        return (close + half if side == "buy" else max(close - half, 0.05)), "bar_ohlc"

    def option_close(self, symbol: str, day: date) -> float | None:
        """Last traded 1m close of `day`'s session: deep ITM monthlies can go minutes without a trade."""
        start = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15)
        bars = self._try_kite(lambda kd, s, a, b, i: kd.candles(s, a, b, i), symbol, start,
                              start.replace(hour=15, minute=30), "minute")
        return None if bars is None or bars.empty else float(bars["c"].iloc[-1])
