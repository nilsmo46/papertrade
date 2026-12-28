"""Kite Connect: daily login, instrument master, minute/day candles, quotes.

Data only — this module never places orders. Credentials come from env vars
KITE_API_KEY / KITE_API_SECRET or papertrade/kite.env (KEY=VALUE lines); the
day's access token is stored in papertrade/.kite_session.json. Both files are
gitignored. Kite tokens die around 06:00 IST, so a session is valid only for
the IST date it was created on.

Rate limits (Kite docs): historical 3 req/s, quote 1 req/s — enforced below.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pandas as pd

from .core import CACHE_DIR, IST, ROOT

log = logging.getLogger("papertrade.kite")
SESSION_PATH = ROOT / ".kite_session.json"
ENV_PATH = ROOT / "kite.env"
INDEX_SYMBOLS = {"NIFTY": "NIFTY 50"}  # engine name -> NSE index tradingsymbol
STRIKE_STEP = {"NIFTY": 50}


def credentials() -> tuple[str, str]:
    env = dict(os.environ)
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    key, secret = env.get("KITE_API_KEY"), env.get("KITE_API_SECRET")
    if not key or not secret:
        raise SystemExit(f"set KITE_API_KEY and KITE_API_SECRET (env or {ENV_PATH})")
    return key, secret


def today_ist() -> date:
    return datetime.now(IST).date()


def load_session() -> dict | None:
    if not SESSION_PATH.exists():
        return None
    s = json.loads(SESSION_PATH.read_text())
    return s if s.get("date") == today_ist().isoformat() else None


def _request_token_via_browser(login_url: str, port: int, timeout: int = 300) -> str | None:
    """Open the Kite login page and catch the redirect on 127.0.0.1:<port>."""
    got: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            got["token"] = (q.get("request_token") or [None])[0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Kite login captured - you can close this tab.")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    webbrowser.open(login_url)
    t0 = time.time()
    while "token" not in got and time.time() - t0 < timeout:
        time.sleep(0.3)
    srv.server_close()
    return got.get("token")


def login(request_token: str | None = None, port: int = 8765) -> dict:
    """Exchange a request token for today's access token and store it.

    Without a token, opens the browser; this needs the Kite app's redirect URL
    set to http://127.0.0.1:<port>/ . Otherwise paste the redirect URL (or just
    its request_token) with --token.
    """
    from kiteconnect import KiteConnect

    key, secret = credentials()
    kite = KiteConnect(api_key=key)
    if request_token and request_token.startswith("http"):
        request_token = (parse_qs(urlparse(request_token).query).get("request_token") or [None])[0]
    if not request_token:
        print(f"Opening {kite.login_url()}\n(waiting for redirect to http://127.0.0.1:{port}/ ...)")
        request_token = _request_token_via_browser(kite.login_url(), port)
    if not request_token:
        raise SystemExit("no request_token — rerun with --token '<redirect URL>'")
    data = kite.generate_session(request_token, api_secret=secret)
    session = {"date": today_ist().isoformat(), "access_token": data["access_token"],
               "user_id": data.get("user_id"), "created_at": datetime.now(IST).isoformat(timespec="seconds")}
    SESSION_PATH.write_text(json.dumps(session))
    os.chmod(SESSION_PATH, 0o600)
    return session


class _Throttle:
    def __init__(self, per_second: float):
        self.gap, self.last = 1.0 / per_second, 0.0

    def wait(self) -> None:
        d = self.last + self.gap - time.monotonic()
        if d > 0:
            time.sleep(d)
        self.last = time.monotonic()


def _frame(candles: list[dict]) -> pd.DataFrame:
    if not candles:
        return pd.DataFrame(columns=["o", "h", "l", "c", "v"])
    df = pd.DataFrame(candles)
    idx = pd.to_datetime(df["date"])
    idx = idx.dt.tz_convert(IST).dt.tz_localize(None) if idx.dt.tz is not None else idx
    df = df.set_index(idx).rename(columns={"open": "o", "high": "h", "low": "l", "close": "c", "volume": "v"})
    return df[["o", "h", "l", "c", "v"]].astype(float)


class KiteData:
    source = "kite"

    def __init__(self, api_key: str, access_token: str):
        from kiteconnect import KiteConnect

        self.kite = KiteConnect(api_key=api_key)
        self.kite.set_access_token(access_token)
        self._hist, self._quote = _Throttle(2.8), _Throttle(0.9)
        self._inst_day: date | None = None
        self.nse: dict[str, int] = {}
        self.opts = pd.DataFrame()

    # ------------------------------------------------------------ instruments

    def _instruments(self) -> None:
        day = today_ist()
        if self._inst_day == day:
            return
        p = CACHE_DIR / f"kite_instruments_{day}.pkl"
        if p.exists():
            nse, opts = pd.read_pickle(p)
        else:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            nse = {r["tradingsymbol"]: r["instrument_token"] for r in self.kite.instruments("NSE")}
            nfo = pd.DataFrame(self.kite.instruments("NFO"))
            opts = nfo[(nfo["name"].isin(list(STRIKE_STEP))) & (nfo["segment"] == "NFO-OPT")].copy()
            opts["expiry"] = pd.to_datetime(opts["expiry"]).dt.date
            pd.to_pickle((nse, opts), p)
        self.nse = nse
        self.opts = opts
        self.opt_tokens = dict(zip(opts["tradingsymbol"], opts["instrument_token"]))
        self._inst_day = day

    def token(self, symbol: str) -> int:
        self._instruments()
        if symbol in self.opt_tokens:
            return int(self.opt_tokens[symbol])
        return int(self.nse[INDEX_SYMBOLS.get(symbol, symbol)])

    def _exchange_symbol(self, symbol: str) -> str:
        self._instruments()
        return f"NFO:{symbol}" if symbol in self.opt_tokens else f"NSE:{INDEX_SYMBOLS.get(symbol, symbol)}"

    # ------------------------------------------------------------ candles

    def candles(self, symbol: str, start: datetime, end: datetime, interval: str) -> pd.DataFrame:
        self._hist.wait()
        return _frame(self.kite.historical_data(self.token(symbol), start, end, interval))

    def intraday(self, symbols: list[str], day: date) -> dict[str, pd.DataFrame]:
        out = {}
        start = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15)
        end = start.replace(hour=15, minute=30)
        for s in symbols:
            try:
                df = self.candles(s, start, end, "minute")
            except KeyError:
                log.warning("no Kite instrument for %s", s)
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
        keys = {self._exchange_symbol(s): s for s in symbols}
        self._quote.wait()
        raw = self.kite.quote(list(keys))
        out = {}
        for k, q in raw.items():
            depth = q.get("depth") or {}
            bid = next((d["price"] for d in depth.get("buy", []) if d.get("price")), None)
            ask = next((d["price"] for d in depth.get("sell", []) if d.get("price")), None)
            out[keys[k]] = {"ltp": q.get("last_price"), "bid": bid, "ask": ask}
        return out
