"""Historical backtest through the *live* engine: same Engine, Broker, strategies
and signals, fed by a data source that only ever reveals what was known on the
simulated day.

    python -m papertrade backtest                         # last ~6 months, all strategies
    python -m papertrade backtest --start 2026-05-25 --only nr7_swing,orb_15m

Per simulated session D: 08:45 scan on bars < D, then every bar of D in time
order, then EOD. Data used:

| Strategy kind | Bars | Source |
|---|---|---|
| swing (CNC) | daily bar of D (stop-first when stop and target share a bar) | Yahoo daily, Nifty 500 |
| intraday cash ORB | 1m (Kite) or 5m (Yahoo, last ~60 days only) | Kite if logged in today, else Yahoo |
| options | NIFTY spot 1m/5m + **modelled** premiums | Black-Scholes, IV = previous day's India VIX |

Options are modelled because Kite has no candles for expired contracts. The
model has no skew, no intraday IV changes and no IV crush, so treat the options
rows as a stress test of the signal + theta + spread, not a premium backtest.
"""

from __future__ import annotations

import json
import logging
import shutil
from bisect import bisect_left
from datetime import date, datetime, time, timedelta
from math import erf, exp, log, sqrt

import pandas as pd

from experiment import market_data as md
from experiment.core import Ledger
from experiment.cli import _scan_one_day

from .core import CACHE_DIR, LEDGER_ROOT
from .data import YahooData
from .engine import Engine

log_ = logging.getLogger("papertrade.backtest")
BT_ROOT = LEDGER_ROOT / "backtests"
WARMUP_CAL_DAYS = 10  # minute history before `start`: covers warmup_days=5 sessions across a long weekend
RISK_FREE = 0.065


def _ncdf(x: float) -> float:
    return 0.5 * (1 + erf(x / sqrt(2)))


def bs_price(spot: float, strike: float, years: float, vol: float, right: str, r: float = RISK_FREE) -> float:
    years, vol = max(years, 1 / (365 * 24 * 60)), max(vol, 0.01)
    d1 = (log(spot / strike) + (r + vol * vol / 2) * years) / (vol * sqrt(years))
    d2 = d1 - vol * sqrt(years)
    if right == "CE":
        return spot * _ncdf(d1) - strike * exp(-r * years) * _ncdf(d2)
    return strike * exp(-r * years) * _ncdf(-d2) - spot * _ncdf(-d1)


def implied_vol(price: float, spot: float, strike: float, years: float, right: str) -> float | None:
    """Bisection on bs_price. None when the price is outside what any vol in 1-300 % can produce."""
    lo, hi = 0.01, 3.0
    if not (bs_price(spot, strike, years, lo, right) <= price <= bs_price(spot, strike, years, hi, right)):
        return None
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if bs_price(spot, strike, years, mid, right) < price else (lo, mid)
    return (lo + hi) / 2


def _ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """yfinance daily frame -> o/h/l/c/v."""
    return df.rename(columns={"Open": "o", "High": "h", "Low": "l", "Close": "c", "Volume": "v"})[
        ["o", "h", "l", "c", "v"]].astype(float)


class BacktestData:
    options_ready = True

    def __init__(self, cfg: dict, start: date, end: date, kite=None):
        self.cfg, self.start, self.end, self.kite = cfg, start, end, kite
        self.yahoo = YahooData()
        self.lot_size = cfg.get("backtest", {}).get("model_lot_size", 65)
        self.expiry_weekday = cfg.get("backtest", {}).get("expiry_weekday", 1)  # Tuesday
        # "vix": IV = previous session's India VIX for every strike. "bhav_iv": each contract's own IV,
        # implied from its real previous-session close in the NSE F&O bhavcopy, and the real expiry calendar.
        self.pricing = cfg.get("backtest", {}).get("option_pricing", "vix")

        tickers, _ = md.universe()
        hist_start = start - timedelta(days=400)
        self.raw = md.download(tickers, hist_start, end)  # scanner wants raw yfinance frames
        self.bench = md.benchmark("^NSEI", hist_start, end)
        self.sessions = [d.date() for d in md.trading_days(self.bench) if start <= d.date() <= end]
        self._daily = {t.removesuffix(".NS"): _ohlcv(df) for t, df in self.raw.items()}
        self._daily["NIFTY"] = _ohlcv(self.bench)
        vix = md.benchmark("^INDIAVIX", hist_start, end)
        self.vix = vix["Close"].astype(float) if not vix.empty else pd.Series(dtype=float)

        intraday_syms = set()
        for p in cfg["strategies"].values():
            if p["type"] == "opening_range":
                intraday_syms |= set(self.yahoo.watchlist(p["watchlist"]))
            if p["type"] == "options_buyer":
                intraday_syms.add("NIFTY")
        self.fo: dict[date, pd.DataFrame] = {}
        if self.pricing == "bhav_iv" and "NIFTY" in intraday_syms:
            from .fno_research import nifty_fo

            days_fo = [d.date() for d in md.trading_days(self.bench) if start - timedelta(days=10) <= d.date() <= end]
            self.fo = nifty_fo(days_fo)
        self._fo_days = sorted(self.fo)
        self._iv: dict[tuple, float | None] = {}
        self.minute, self.bar_minutes, self.source = self._load_intraday(sorted(intraday_syms))
        days = sorted({d for df in self.minute.values() for d in df.index.date})
        self.coverage = (days[0], days[-1]) if days else None
        self.specs: dict[str, dict] = {}

    # ------------------------------------------------------------ loading

    def _load_intraday(self, syms: list[str]):
        if not syms:
            return {}, 1, "none"
        if self.kite is not None:
            src = getattr(self.kite, "source", "kite")
            first = self.start - timedelta(days=WARMUP_CAL_DAYS)  # options signals warm up on earlier minutes
            key = f"bt_{src}_{first}_{self.end}_{len(syms)}"
            p = CACHE_DIR / f"{key}.pkl"
            if p.exists():
                return pd.read_pickle(p), 1, f"{src}_1m"
            out = {}
            for i, s in enumerate(syms):
                chunks, a = [], first
                while a <= self.end:  # Kite caps minute history at 60 days per request (Neo at 30: it splits further)
                    b = min(a + timedelta(days=59), self.end)
                    chunks.append(self.kite.candles(s, datetime.combine(a, time(9, 15)),
                                                    datetime.combine(b, time(15, 30)), "minute"))
                    a = b + timedelta(days=1)
                df = pd.concat([c for c in chunks if not c.empty]) if chunks else pd.DataFrame()
                if not df.empty:
                    out[s] = df[~df.index.duplicated()]
                if i % 10 == 0:
                    log_.info("%s minute history %d/%d", src, i + 1, len(syms))
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            pd.to_pickle(out, p)
            return out, 1, f"{src}_1m"
        out = self.yahoo._download(syms, period="60d", interval="5m")
        return out, 5, "yahoo_5m"

    # ------------------------------------------------------------ engine data interface

    def watchlist(self, name):
        return self.yahoo.watchlist(name)

    def _prev_session(self, day: date) -> pd.Timestamp | None:
        idx = self.bench.index[self.bench.index < pd.Timestamp(day)]
        return idx[-1] if len(idx) else None

    def scan(self, today: date, patterns: list[str]):
        as_of = self._prev_session(today)
        if as_of is None:
            return [], None
        rows, _, _ = _scan_one_day(self.raw, self.bench, as_of, {"universe": {"patterns": patterns}})
        return rows, as_of.strftime("%Y-%m-%d")

    def daily(self, symbols, days, before):
        lo, hi = pd.Timestamp(before - timedelta(days=days)), pd.Timestamp(before)
        return {s: d[(d.index >= lo) & (d.index < hi)] for s in symbols if (d := self._daily.get(s)) is not None}

    def intraday(self, symbols, day):
        """Minute bars where we have them; otherwise the day's daily bar stamped 09:15."""
        out = {}
        for s in symbols:
            m = self.minute.get(s)
            if m is not None:
                today = m[m.index.date == day]
                if not today.empty:
                    out[s] = today
                    continue
            d = self._daily.get(s)
            if d is not None and pd.Timestamp(day) in d.index:
                out[s] = d.loc[[pd.Timestamp(day)]].set_axis([datetime.combine(day, time(9, 15))])
        return out

    def spot_history(self, symbol, days, before):
        m = self.minute.get(symbol)
        if m is None:
            return pd.DataFrame()
        return m[(m.index.date < before) & (m.index.date >= before - timedelta(days=days))]

    # ------------------------------------------------------------ modelled options

    def expiries(self, name="NIFTY"):
        if self.fo:  # the real calendar: weekday changes and holiday moves included
            return sorted({e.date() for df in self.fo.values() for e in df.loc[df.type != "FUT", "expiry"]})
        idx = md.trading_days(self.bench)
        sessions, first, last = set(idx.date), idx[0].date(), idx[-1].date()
        out, d = [], self.start - timedelta(days=7)
        while d <= self.end + timedelta(days=21):
            if d.weekday() == self.expiry_weekday:
                e = d
                if first <= d <= last:  # only dates we have a calendar for can be holidays
                    while e not in sessions and e > d - timedelta(days=4):
                        e -= timedelta(days=1)  # holiday: expiry moves to the previous session
                out.append(e)
            d += timedelta(days=1)
        return out

    def contract(self, name, expiry, strike, right):
        sym = f"{name}{expiry:%y%m%d}{int(strike)}{right}"
        self.specs[sym] = {"expiry": expiry, "strike": float(strike), "right": right}
        return {"symbol": sym, "lot_size": self.lot_size, "expiry": str(expiry), "strike": float(strike),
                "right": right}

    def option_price(self, symbol, t, side, spread_points):
        spec, m = self.specs.get(symbol), self.minute.get("NIFTY")
        if spec is None or m is None:
            return None
        upto = m[m.index <= t]
        if upto.empty or upto.index[-1].date() != t.date():
            return None
        spot = float(upto["c"].iloc[-1])
        src, vol = "model_bs", None
        if self.fo:
            vol = self._bhav_iv(spec, t.date())
            src = "model_bhav_iv" if vol else "model_bs_vix_fallback"
        if vol is None:
            prev_vix = self.vix[self.vix.index < pd.Timestamp(t.date())]
            vol = float(prev_vix.iloc[-1]) / 100 if len(prev_vix) else 0.14
            if self.fo:
                vol *= 0.89  # real ATM premiums averaged 0.89x the VIX model (fno-research, 2023-26)
        years = (datetime.combine(spec["expiry"], time(15, 30)) - t).total_seconds() / (365 * 86400)
        mid = bs_price(spot, spec["strike"], years, vol, spec["right"])
        half = spread_points / 2
        return (mid + half if side == "buy" else max(mid - half, 0.05)), src

    def _bhav_iv(self, spec: dict, day: date) -> float | None:
        """IV of this contract (or, failing that, the same-expiry ATM option of the same right) at
        the previous session's real close."""
        i = bisect_left(self._fo_days, day) - 1
        if i < 0:
            return None
        prev = self._fo_days[i]
        key = (prev, spec["expiry"], spec["strike"], spec["right"])
        if key not in self._iv:
            chain = self.fo[prev]
            chain = chain[(chain.expiry == pd.Timestamp(spec["expiry"])) & (chain.type == spec["right"])
                          & (chain.volume > 0)]
            close = self._daily["NIFTY"]["c"]
            spot = close.get(pd.Timestamp(prev))
            iv = None
            if spot is not None and not chain.empty:
                years = (datetime.combine(spec["expiry"], time(15, 30)) - datetime.combine(prev, time(15, 30))
                         ).total_seconds() / (365 * 86400)
                for k in (spec["strike"], float(chain.strike.iloc[(chain.strike - spot).abs().argmin()])):
                    row = chain[chain.strike == k]
                    if not row.empty and years > 0:
                        iv = implied_vol(float(row.close.iloc[0]), float(spot), k, years, spec["right"])
                        if iv:
                            break
            self._iv[key] = iv
        return self._iv[key]


def run(cfg: dict, start: date, end: date, label: str, only: list[str] | None = None,
        kite=None, force: bool = False):
    if only:
        missing = set(only) - set(cfg["strategies"])
        if missing:
            raise SystemExit(f"unknown strategies: {', '.join(sorted(missing))}")
        cfg = {**cfg, "strategies": {k: v for k, v in cfg["strategies"].items() if k in only}}
    out = BT_ROOT / label
    if out.exists():
        if not force:
            raise SystemExit(f"{out} exists — pick another --label or pass --force to overwrite it")
        shutil.rmtree(out)
    out.mkdir(parents=True)

    data = BacktestData(cfg, start, end, kite)
    ledger = Ledger("backtest", root=out)
    engine = Engine(cfg, data, ledger=ledger, state_path=out / "state.json")
    log_.info("backtest %s: %d sessions %s..%s, intraday %s %s", label, len(data.sessions), start, end,
              data.source, data.coverage)
    for i, day in enumerate(data.sessions):
        engine.daily_scan(datetime.combine(day, time(8, 45)))
        engine.eod(datetime.combine(day, time(15, 45)))
        if i % 20 == 0:
            log_.info("  %s (%d/%d)", day, i + 1, len(data.sessions))
    engine.save()
    meta = {"label": label, "start": str(start), "end": str(end), "sessions": len(data.sessions),
            "strategies": list(cfg["strategies"]), "intraday_source": data.source,
            "intraday_coverage": [str(d) for d in data.coverage] if data.coverage else None,
            "options_pricing": ("Black-Scholes, IV implied from each contract's real previous-session NSE close, "
                                "real expiry calendar" if data.fo else
                                "Black-Scholes, IV = previous session India VIX, no skew") +
                               f"; model lot size {data.lot_size}", "universe": "current Nifty 500 / Nifty 50 membership",
            "created_at": datetime.now().isoformat(timespec="seconds")}
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    return engine, ledger, meta
