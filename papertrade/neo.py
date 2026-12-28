"""Kotak Neo Trade API: instrument master, minute/day candles, quotes.

Data only. This module never logs in for trading and never places orders. Market
data on Neo needs just the consumer key (an Authorization header), with no TOTP or
MPIN, so neither is read or stored here. The key comes from env var
NEO_CONSUMER_KEY or papertrade/neo.env (KEY=VALUE lines, gitignored).

Same interface as kite.KiteData, so HybridData and the backtest can use either.
Symbols: NSE tradingsymbols ("RELIANCE"), "NIFTY" for the index, and Neo
tradingsymbols for option contracts.

Backend limits (SDK docs): quotes <= 50 instruments per call; historical ranges
per request: 1-5min 30 days, 10-15min 60, 30-60min 90, daily/weekly 180.
"""

from __future__ import annotations

import io
import logging
import os
import time
from datetime import date, datetime, timedelta

import pandas as pd
import requests

from .core import CACHE_DIR, IST, ROOT
from .kite import _Throttle, today_ist

log = logging.getLogger("papertrade.neo")
ENV_PATH = ROOT / "neo.env"
INDEX_NAMES = {"NIFTY": "Nifty 50"}  # engine name -> Neo index token
INTERVALS = {"minute": "1min", "1min": "1min", "3minute": "3min", "5minute": "5min", "5min": "5min",
             "15minute": "15min", "15min": "15min", "60minute": "60min", "60min": "60min", "day": "D", "D": "D"}
MAX_DAYS = {"1min": 30, "3min": 30, "5min": 30, "10min": 60, "15min": 60, "30min": 90, "60min": 90, "D": 180}
OPTION_NAMES = ("NIFTY",)
NEO_EPOCH_OFFSET = 315511200  # some Neo files count expiry seconds from 1980-01-01, not 1970


class NeoError(RuntimeError):
    pass


def consumer_key() -> str | None:
    if os.environ.get("NEO_CONSUMER_KEY"):
        return os.environ["NEO_CONSUMER_KEY"]
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() == "NEO_CONSUMER_KEY" and v.strip():
                    return v.strip()
    return None


def _ok(resp, what: str):
    """The SDK returns error dicts instead of raising."""
    if isinstance(resp, dict) and any(k in resp for k in ("error", "Error", "Error Message")):
        raise NeoError(f"{what}: {resp}")
    return resp


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    return df.rename(columns=lambda c: str(c).strip().rstrip(";").strip())


def _expiry_dates(raw: pd.Series) -> pd.Series:
    """Epoch seconds -> IST dates, detecting the 1980-based variant: live
    contracts expire in the future, so a decode landing ~10 years back is off."""
    secs = pd.to_numeric(raw, errors="coerce")
    when = pd.to_datetime(secs, unit="s", utc=True)
    if when.dropna().dt.year.median() < today_ist().year - 5:
        when = pd.to_datetime(secs + NEO_EPOCH_OFFSET, unit="s", utc=True)
    return when.dt.tz_convert(IST).dt.date


def _frame(resp: dict) -> pd.DataFrame:
    rows = ((resp or {}).get("data") or {}).get("candles") or []
    if not rows:
        return pd.DataFrame(columns=["o", "h", "l", "c", "v"])
    df = pd.DataFrame([r[:6] for r in rows], columns=["t", "o", "h", "l", "c", "v"])
    idx = pd.to_datetime(df["t"], utc=True).dt.tz_convert(IST).dt.tz_localize(None)
    return df.drop(columns="t").set_axis(idx).astype(float).sort_index()


class NeoData:
    source = "neo"

    def __init__(self, key: str, client=None):
        if client is None:
            from neo_api_client import NeoAPI

            client = NeoAPI(consumer_key=key, environment="prod")
        self.client = client
        self._hist, self._quote = _Throttle(1), _Throttle(10)
        self._inst_day: date | None = None
        self.cash: dict[str, str] = {}
        self.opts = pd.DataFrame()
        self.opt_tokens: dict[str, str] = {}

    # ------------------------------------------------------------ instruments

    def _csv(self, segment: str) -> pd.DataFrame:
        url = _ok(self.client.scrip_master(exchange_segment=segment), f"scrip master {segment}")
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        return _clean(pd.read_csv(io.StringIO(r.text), low_memory=False))

    def _instruments(self) -> None:
        day = today_ist()
        if self._inst_day == day:
            return
        p = CACHE_DIR / f"neo_instruments_{day}.pkl"
        if p.exists():
            cash, opts = pd.read_pickle(p)
        else:
            cm = self._csv("nse_cm")
            eq = cm[cm["pTrdSymbol"].astype(str).str.endswith("-EQ")]
            cash = dict(zip(eq["pTrdSymbol"].str.removesuffix("-EQ"), eq["pSymbol"].astype(str)))
            fo = self._csv("nse_fo")
            o = fo[fo["pSymbolName"].astype(str).str.strip().isin(OPTION_NAMES)
                   & fo["pOptionType"].astype(str).isin(["CE", "PE"])]
            strike = pd.to_numeric(o["dStrikePrice"], errors="coerce")
            opts = pd.DataFrame({
                "tradingsymbol": o["pTrdSymbol"].astype(str), "token": o["pSymbol"].astype(str),
                "name": o["pSymbolName"].astype(str).str.strip(), "expiry": _expiry_dates(o["pExpiryDate"]),
                "strike": strike / 100 if strike.median() > 1e5 else strike,  # paise in the master file
                "instrument_type": o["pOptionType"].astype(str), "lot_size": pd.to_numeric(o["lLotSize"])})
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            pd.to_pickle((cash, opts), p)
        self.cash, self.opts = cash, opts
        self.opt_tokens = dict(zip(opts["tradingsymbol"], opts["token"]))
        self._inst_day = day

    def neosymbol(self, symbol: str) -> tuple[str, str]:
        """symbol -> (exchange segment, instrument token)."""
        self._instruments()
        if symbol in self.opt_tokens:
            return "nse_fo", self.opt_tokens[symbol]
        if symbol in INDEX_NAMES:
            return "nse_cm", INDEX_NAMES[symbol]
        return "nse_cm", self.cash[symbol]

    def tradable(self, symbol: str) -> bool:
        """In today's instrument master. Yahoo can keep a renamed or suspended stock
        (HEG, Dec 2026) that Neo no longer lists, so its orders could never fill."""
        try:
            self.neosymbol(symbol)
            return True
        except KeyError:
            return False

    # ------------------------------------------------------------ candles

    def candles(self, symbol: str, start: datetime, end: datetime, interval: str) -> pd.DataFrame:
        seg, tok = self.neosymbol(symbol)
        iv = INTERVALS[interval]
        chunks, a = [], start.date()
        while a <= end.date():
            b = min(a + timedelta(days=MAX_DAYS[iv] - 1), end.date())
            resp = self._history(f"{seg}|{tok}", iv, a, b, symbol)
            chunks.append(_frame(resp))
            a = b + timedelta(days=1)
        df = pd.concat([c for c in chunks if not c.empty]) if any(not c.empty for c in chunks) else chunks[0]
        df = df[~df.index.duplicated()]
        return df[(df.index >= start.replace(tzinfo=None)) & (df.index <= end.replace(tzinfo=None))] if iv != "D" \
            else df

    def _history(self, neosymbol: str, iv: str, a: date, b: date, symbol: str, tries: int = 4) -> dict:
        """One request, retried on HTTP 429 (the history endpoint's limit is undocumented)."""
        for n in range(tries):
            self._hist.wait()
            resp = self.client.historical_data(neosymbol, iv, a.isoformat(), b.isoformat())
            if not (isinstance(resp, dict) and str(resp.get("code")) == "429") or n == tries - 1:
                return _ok(resp, f"history {symbol}")
            wait = float((resp.get("rateLimit") or {}).get("Retry-After") or 2 ** (n + 1))
            log.info("Neo history rate-limited, retrying in %.0fs", wait)
            time.sleep(wait)

    def intraday(self, symbols: list[str], day: date) -> dict[str, pd.DataFrame]:
        out = {}
        start = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15)
        end = start.replace(hour=15, minute=30)
        for s in symbols:
            try:
                df = self.candles(s, start, end, "minute")
            except KeyError:
                log.warning("no Neo instrument for %s", s)
                continue
            if not df.empty:
                out[s] = df
        return out

    def daily(self, symbols: list[str], days: int, before: date) -> dict[str, pd.DataFrame]:
        """Completed daily candles strictly before `before`."""
        out = {}
        for s in symbols:
            try:
                df = self.candles(s, datetime.combine(before - timedelta(days=days), datetime.min.time()),
                                  datetime.combine(before - timedelta(days=1), datetime.min.time()), "day")
            except KeyError:
                continue
            df = df[df.index.date < before]
            if not df.empty:
                out[s] = df.set_axis(df.index.normalize())
        return out

    def spot_history(self, symbol: str, days: int, before: date) -> pd.DataFrame:
        return self.candles(symbol, datetime.combine(before - timedelta(days=days), datetime.min.time()),
                            datetime.combine(before, datetime.min.time()) - timedelta(minutes=1), "minute")

    # ------------------------------------------------------------ options

    def expiries(self, name: str = "NIFTY") -> list[date]:
        self._instruments()
        return sorted(self.opts.loc[self.opts["name"] == name, "expiry"].unique())

    def contract(self, name: str, expiry: date, strike: float, right: str) -> dict | None:
        self._instruments()
        o = self.opts
        m = o[(o["name"] == name) & (o["expiry"] == expiry) & (o["strike"] == float(strike))
              & (o["instrument_type"] == right)]
        if m.empty:
            return None
        r = m.iloc[0]
        return {"symbol": r["tradingsymbol"], "lot_size": int(r["lot_size"]), "expiry": str(expiry),
                "strike": float(strike), "right": right}

    def quote(self, symbols: list[str]) -> dict[str, dict]:
        """symbol -> {ltp, bid, ask}; bid/ask None when the book side is empty."""
        if not symbols:
            return {}
        keys = {self.neosymbol(s): s for s in symbols}
        out = {}
        items = list(keys)
        for i in range(0, len(items), 50):
            self._quote.wait()
            raw = _ok(self.client.quotes([{"exchange_segment": seg, "instrument_token": tok}
                                          for seg, tok in items[i:i + 50]], "all"), "quotes")
            batch = items[i:i + 50]
            rows = raw if isinstance(raw, list) else raw.get("data", [])
            for n, q in enumerate(rows):
                sym = keys.get((q.get("exchange"), str(q.get("exchange_token"))))
                if sym is None and len(rows) == len(batch):  # index tokens can come back renamed
                    sym = keys[batch[n]]
                if sym is None:
                    continue

                def best(side):
                    px = next((float(d["price"]) for d in (q.get("depth") or {}).get(side, [])
                               if float(d.get("price") or 0) > 0), None)
                    return px

                out[sym] = {"ltp": float(q["ltp"]) if q.get("ltp") else None, "bid": best("buy"), "ask": best("sell")}
        return out


def check(key: str) -> int:
    """`python -m papertrade neo-check`: exercises every call the engine uses and
    prints what came back, so format surprises show up before market hours."""
    nd = NeoData(key)
    ok = True

    def step(name, fn):
        nonlocal ok
        try:
            print(f"[ok]   {name}: {fn()}")
        except Exception as exc:
            ok = False
            print(f"[FAIL] {name}: {exc!r}")

    today = today_ist()
    step("instrument master", lambda: f"{len(nd.cash)} NSE equities, {len(nd.opts)} NIFTY options"
         if nd._instruments() is None else "")
    step("expiries", lambda: [str(e) for e in nd.expiries()[:4]])
    step("quote RELIANCE + NIFTY", lambda: nd.quote(["RELIANCE", "NIFTY"]))
    step("daily RELIANCE (10 sessions)", lambda: nd.daily(["RELIANCE"], 20, today).get("RELIANCE", pd.DataFrame())
         .tail(3).to_dict("index"))
    step("daily NIFTY", lambda: len(nd.daily(["NIFTY"], 20, today).get("NIFTY", [])))
    step("1-min NIFTY, last 2 days", lambda: (lambda d: f"{len(d)} bars, last {d.index.max()}")(
        nd.spot_history("NIFTY", 3, today)))

    def atm():
        e = nd.expiries()[0]
        spot = nd.quote(["NIFTY"])["NIFTY"]["ltp"]
        c = nd.contract("NIFTY", e, round(spot / 50) * 50, "CE")
        return {**c, "quote": nd.quote([c["symbol"]])[c["symbol"]]} if c else f"no contract at {spot} for {e}"

    step("ATM NIFTY call + quote", atm)
    print("all good" if ok else "some calls failed: Yahoo stays the fallback for those")
    return 0 if ok else 1
