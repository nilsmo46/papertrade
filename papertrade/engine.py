"""Market-hours loop: pre-market scan -> minute polling -> 15:15 square-off -> EOD.

Every tick is idempotent and driven by bar timestamps, not wall-clock events, so
a restart (or a Mac that slept through lunch) catches up on today's missed bars
in order instead of skipping them. Weekends are skipped; NSE holidays simply
produce no bars, and session counters only advance on days that had bars.
"""

from __future__ import annotations

import logging
import time as _time
from datetime import datetime, timedelta

import pandas as pd

from .broker import Broker, empty_state
from .core import IST, STATE_PATH, save_state
from .strategies import STRATEGY_TYPES, _hhmm

log = logging.getLogger("papertrade.engine")
MARK_EVERY_MIN = 10  # intraday refresh of NRML option marks
SQUAREOFF_GRACE_MIN = 5  # wait this long for a real 15:15 bar before squaring off on the clock


def build_strategies(cfg: dict, data) -> list:
    out = []
    for name, p in cfg["strategies"].items():
        if not p.get("enabled", True):
            continue
        s = STRATEGY_TYPES[p["type"]](name, p, data.watchlist(p["watchlist"]) if "watchlist" in p else [])
        s.data = data
        out.append(s)
    return out


class Engine:
    def __init__(self, cfg: dict, data, state: dict | None = None, ledger=None, state_path=STATE_PATH):
        self.cfg, self.data, self.ledger, self.state_path = cfg, data, ledger, state_path
        self.strategies = build_strategies(cfg, data)
        state = state or empty_state([], cfg["capital_per_strategy"])  # accounts: ensure_account below
        state.setdefault("day", {})
        state.setdefault("last_bar", {})
        state.setdefault("last_scan_as_of", None)
        self.state = state
        self.broker = Broker(state, cfg, ledger)
        for s in self.strategies:
            self.broker.ensure_account(s.name, s.p.get("capital"))
        self.t = {k: _hhmm(cfg[k]) for k in ("scan_at", "market_open", "squareoff_at", "eod_at")}

    # ------------------------------------------------------------ helpers

    @property
    def day(self) -> dict:
        return self.state["day"]

    def _roll_day(self, now: datetime) -> None:
        today = now.date().isoformat()
        if self.day.get("date") != today:
            self.state["day"] = {"date": today, "scan_done": False, "eod_done": False, "saw_bars": False, "mem": {}}
            self.state["last_bar"] = {}

    def _log(self, kind: str, rec: dict) -> None:
        if self.ledger is not None:
            self.ledger.append(kind, rec)

    def save(self) -> None:
        save_state(self.state, self.state_path)

    # ------------------------------------------------------------ phases

    def daily_scan(self, now: datetime) -> None:
        self._roll_day(now)
        for s in self.strategies:
            if hasattr(s, "prepare"):
                s.prepare(self.data, now.date(), self.day["mem"].setdefault(s.name, {}))
        ts = now.strftime("%Y-%m-%d %H:%M")
        seen = self.state.setdefault("pre_market_as_of", {})
        for s in self.strategies:  # event strategies: judge the last completed session themselves
            if hasattr(s, "pre_market"):
                as_of = s.pre_market(self.data, now.date(), self.broker, ts, seen.get(s.name))
                if as_of:
                    seen[s.name] = as_of
        ok = getattr(self.data, "tradable", lambda s: True)
        for o in self.broker.orders():  # no live bars ever: the order would sit until it expires
            if not ok(o["symbol"]):
                self.broker.cancel(o["order_id"], "NOT_IN_FEED", ts)
                log.warning("%s: cancelled %s order, not in the live feed", o["strategy"], o["symbol"])
        swing = [s for s in self.strategies if hasattr(s, "on_scan")]
        if swing:
            patterns = sorted({s.p["pattern"] for s in swing})
            rows, as_of = self.data.scan(now.date(), patterns)
            dropped = sorted({r["Stock"] for r in rows if not ok(r["Stock"])})
            if dropped:
                log.warning("scan: skipping %s, not in the live feed", ", ".join(dropped))
                rows = [r for r in rows if r["Stock"] not in dropped]
            if as_of and as_of != self.state["last_scan_as_of"]:  # holiday re-scan of the same session: skip
                ts = now.strftime("%Y-%m-%d %H:%M")
                for s in swing:
                    placed = s.on_scan(rows, self.broker, ts)
                    log.info("%s: %d new orders from %s scan", s.name, len(placed), as_of)
                self.state["last_scan_as_of"] = as_of
                self._log("scans", {"as_of": as_of, "rows": len(rows), "at": ts})
        self.day["scan_done"] = True

    def poll(self, now: datetime) -> int:
        self._roll_day(now)
        symbols = {o["symbol"] for o in self.broker.orders()}
        symbols |= {p["symbol"] for p in self.broker.positions() if not p.get("managed")}  # options: own pricing
        for s in self.strategies:
            symbols |= set(s.watchlist)
        if not symbols:
            return 0
        frames = self.data.intraday(sorted(symbols), now.date())
        cutoff = now.replace(second=0, microsecond=0)  # bar stamped HH:MM is complete once HH:MM+1 starts
        bars = []
        for sym, df in frames.items():
            last = self.state["last_bar"].get(sym)
            for t, row in df.iterrows():
                ts = t.strftime("%Y-%m-%d %H:%M")
                if t.to_pydatetime() < cutoff and (last is None or ts > last):
                    bars.append((ts, sym, t.to_pydatetime(), row))
        bars.sort(key=lambda b: (b[0], b[1]))  # time-ordered across symbols: position caps stay fair
        for ts, sym, t, row in bars:
            self.process_bar(sym, t, {k: float(row[k]) for k in ("o", "h", "l", "c")})
        if bars:
            self.day["saw_bars"] = True
        return len(bars)

    def process_bar(self, sym: str, t: datetime, bar: dict) -> None:
        ts = t.strftime("%Y-%m-%d %H:%M")
        if t.time() >= self.t["squareoff_at"]:
            for pos in self.broker.positions(symbol=sym):
                if pos["product"] == "MIS":
                    self.broker.close(pos, bar["o"], ts, "SQUAREOFF")
            for o in self.broker.orders(symbol=sym):
                if o["product"] == "MIS":
                    self.broker.cancel(o["order_id"], "SQUAREOFF", ts)
        self.broker.on_bar(sym, ts, bar["o"], bar["h"], bar["l"], bar["c"])
        for s in self.strategies:  # after 15:15 too: options strategies square themselves off
            if sym in s.watchlist and hasattr(s, "on_bar"):
                s.on_bar(sym, t, bar, self.broker, self.day["mem"].setdefault(s.name, {}))
        self.state["last_bar"][sym] = ts

    def clock_squareoff(self, now: datetime) -> None:
        """Neo's 1m history stops at 15:14 for most F&O stocks, so a 15:15 bar may never come.
        A few minutes past square-off, close what is left at the last mark, stamped 15:15."""
        ts = f"{self.day['date']} {self.t['squareoff_at']:%H:%M}"
        b = self.broker
        for pos in b.positions():
            if pos["product"] in ("MIS", "OPT"):
                b.close(pos, b.s["marks"].get(pos["symbol"], pos["entry"]), ts, "SQUAREOFF",
                        slippage=pos["product"] == "MIS")
        for o in b.orders():
            if o["product"] == "MIS":
                b.cancel(o["order_id"], "SQUAREOFF", ts)
        self.day["squareoff_done"] = True

    def eod(self, now: datetime) -> None:
        self._roll_day(now)
        self.poll(now)
        ts = now.strftime("%Y-%m-%d %H:%M")
        b = self.broker
        for pos in b.positions():  # intraday positions that never printed a post-15:15 bar
            if pos["product"] in ("MIS", "OPT"):
                b.close(pos, b.s["marks"].get(pos["symbol"], pos["entry"]), ts, "SQUAREOFF",
                        slippage=pos["product"] == "MIS")
        for o in b.orders():
            if o["product"] == "MIS":
                b.cancel(o["order_id"], "EOD", ts)
        if self.day["saw_bars"]:
            self.close_hooks(now)
            for pos in b.positions():
                pos["sessions_held"] += 1
                max_hold = self.cfg["strategies"].get(pos["strategy"], {}).get("max_hold_days")
                if max_hold and pos["sessions_held"] >= max_hold:
                    b.close(pos, b.s["marks"].get(pos["symbol"], pos["entry"]), ts, "TIME_STOP")
            for o in b.orders():
                if o["sessions_left"] is not None:
                    o["sessions_left"] -= 1
                    if o["sessions_left"] <= 0:
                        b.cancel(o["order_id"], "EXPIRED", ts)
            for name in b.s["accounts"]:
                self._log("equity", {
                    "date": self.day["date"], "strategy": name,
                    "equity": round(b.equity(name, with_mtm=True), 2),
                    "realized_equity": round(b.equity(name), 2),
                    "open_positions": len(b.positions(name)), "pending_orders": len(b.orders(name)),
                })
        self.day["eod_done"] = True
        log.info("EOD %s done (bars seen: %s)", self.day["date"], self.day["saw_bars"])

    def close_hooks(self, now: datetime) -> None:
        """Hand close-judged strategies their daily bars, today's built from 1m bars."""
        ts = now.strftime("%Y-%m-%d %H:%M")
        for s in self.strategies:
            if not hasattr(s, "on_close"):
                continue
            syms = sorted(s.symbols(self.broker))
            if not syms:
                continue
            hist = self.data.daily(syms, 90, now.date())
            today = self.data.intraday(syms, now.date())
            daily = {}
            for sym in syms:
                d, m = hist.get(sym), today.get(sym)
                if d is None or m is None or m.empty:
                    continue
                row = pd.DataFrame([{"o": m["o"].iloc[0], "h": m["h"].max(), "l": m["l"].min(),
                                     "c": m["c"].iloc[-1], "v": m["v"].sum()}],
                                   index=[pd.Timestamp(now.date())])
                daily[sym] = pd.concat([d[d.index < row.index[0]], row])
            s.on_close(daily, self.broker, ts)

    def mark_swing_options(self, now: datetime) -> None:
        """NRML option legs are priced only in the EOD close hook, so their marks (and the
        dashboard's MTM) sat at yesterday's close all day. Refresh them from today's last
        traded minute, at most every MARK_EVERY_MIN to spare the rate-limited feed. Marks only:
        exits stay with the strategy's close hook."""
        legs = [p for p in self.broker.positions() if p["product"] == "NRML"]
        last = self.day.get("options_marked_at")
        if not legs or (last and now - datetime.strptime(last, "%Y-%m-%d %H:%M") < timedelta(minutes=MARK_EVERY_MIN)):
            return
        for pos in legs:
            px = self.data.option_close(pos["symbol"], now.date())
            if px is not None:
                self.broker.s["marks"][pos["symbol"]] = px
        self.day["options_marked_at"] = now.strftime("%Y-%m-%d %H:%M")

    # ------------------------------------------------------------ loop

    def tick(self, now: datetime) -> None:
        if now.weekday() >= 5:
            return
        self._roll_day(now)
        t = now.time()
        if t >= self.t["scan_at"] and not self.day["scan_done"]:
            self.daily_scan(now)
        if t >= self.t["market_open"] and not self.day["eod_done"]:
            if t < self.t["eod_at"]:
                n = self.poll(now)
                self.mark_swing_options(now)
                log.info("poll: %d new bars, %d open, %d pending", n,
                         len(self.broker.positions()), len(self.broker.orders()))
                late = (datetime.combine(now.date(), self.t["squareoff_at"]) + timedelta(minutes=SQUAREOFF_GRACE_MIN)).time()
                if t >= late and not self.day.get("squareoff_done"):
                    self.clock_squareoff(now)
            else:
                self.eod(now)

    def run(self, once: bool = False) -> None:
        log.info("engine up: %s", ", ".join(s.name for s in self.strategies))
        while True:
            now = datetime.now(IST).replace(tzinfo=None)
            try:
                self.tick(now)
            except Exception as exc:  # a bad poll must never kill a month-long run
                log.exception("tick failed")
                if self.ledger is not None:
                    self.ledger.error("tick", repr(exc))
            self.save()
            if once:
                return
            in_session = now.weekday() < 5 and self.t["scan_at"] <= now.time() < self.t["eod_at"]
            _time.sleep(self.cfg["poll_seconds"] if in_session else 300)
