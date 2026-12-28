"""Strategies. Each one places orders or opens managed positions; the broker does
fills, charges and accounting.

Hooks, all optional (the engine calls whichever a strategy has):
- prepare(data, today, mem)            pre-market, once a day
- on_scan(rows, broker, ts)            pre-market, with the last session's scanner rows
- on_bar(symbol, t, bar, broker, mem)  every completed 1m bar of `watchlist`
- pre_market(data, today, broker, ts, done_as_of)
                                       pre-market, judges the last completed session itself;
                                       returns that session's date once handled
- on_close(daily, broker, ts)          EOD, daily bars (today's included) for its symbols
`mem` is a per-day dict persisted in engine state, so a restart mid-session
resumes with the same opening range / trade counts.

To add a strategy: write a class with `name`, `product`, `watchlist`, a
constructor taking (name, params, watchlist) and any hook, then register it in
STRATEGY_TYPES and config.json.
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta

import pandas as pd

from .signals import SIGNALS, hhmm, spot_exit

log = logging.getLogger("papertrade.strategies")
_hhmm = hhmm  # engine imports it from here


def _ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M")


def _atr(df: pd.DataFrame, n: int = 14) -> float:
    prev = df["c"].shift()
    tr = pd.concat([df["h"] - df["l"], (df["h"] - prev).abs(), (df["l"] - prev).abs()], axis=1).max(axis=1)
    return float(tr.tail(n).mean())


class SwingPattern:
    """Daily NR7 / inside-candle setup from gemini_nr7_batched_volume, traded as a
    stop-entry at BUY_ABOVE (SELL_BELOW for shorts) for `entry_window_days` sessions,
    scanner stop, fixed-R target, time stop after `max_hold_days`."""

    product = "CNC"

    def __init__(self, name: str, p: dict, watchlist: list[str] | None = None):
        self.name, self.p, self.watchlist = name, p, []

    def _picks(self, rows: list[dict], broker) -> list[dict]:
        p = self.p
        picks = [r for r in rows if r["Pattern"] == p["pattern"] and int(r["Score"]) >= p["min_score"]]
        if p.get("long_only", True):  # cash market: no overnight shorts
            picks = [r for r in picks if r["Trend"] == "BULLISH"]
        picks.sort(key=lambda r: (-int(r["Score"]), -float(r.get("Liquidity_Cr") or 0)))
        return [r for r in picks if not broker.busy(self.name, r["Stock"])][: p["max_new_per_day"]]

    def on_scan(self, rows: list[dict], broker, ts: str) -> list[dict]:
        placed = []
        for r in self._picks(rows, broker):
            long_ = r["Trend"] == "BULLISH"
            o = broker.place(
                self.name, r["Stock"], "LONG" if long_ else "SHORT",
                trigger=r["BUY_ABOVE"] if long_ else r["SELL_BELOW"],
                stop=r["StopLoss_Long"] if long_ else r["StopLoss_Short"],
                product=self.product, target_r=self.p["target_r"], ts=ts,
                sessions_left=self.p["entry_window_days"],
                meta={"signal_date": r["Signal_Date"], "score": int(r["Score"]), "pattern": r["Pattern"]},
            )
            if o:
                placed.append(o)
        return placed


class SwingPosition(SwingPattern):
    """Same setups, traded for bigger moves and judged on daily closes only:
    - entry: a daily close above BUY_ABOVE on >= volume_multiple x 20-day avg volume
      (the scanner's own confirmation note), filled at that close
    - exit: a daily close below the scanner stop, or below a chandelier trail
      (highest close since entry - trail_atr x ATR14); no fixed target
    - an intraday hard stop `hard_stop_atr` ATR beyond the close-stop for gaps/crashes
    Longs only."""

    def on_scan(self, rows: list[dict], broker, ts: str) -> list[dict]:
        p, placed = self.p, []
        for r in self._picks(rows, broker):
            if r["Trend"] != "BULLISH":
                continue
            atr = float(r.get("ATR_pct") or 2.0) * float(r["Price"]) / 100
            o = broker.place(
                self.name, r["Stock"], "LONG", trigger=r["BUY_ABOVE"],
                stop=r["StopLoss_Long"] - p["hard_stop_atr"] * atr, product=self.product, target_r=None, ts=ts,
                sessions_left=p["entry_window_days"], on_close=True,
                meta={"signal_date": r["Signal_Date"], "score": int(r["Score"]), "pattern": r["Pattern"],
                      "close_stop": r["StopLoss_Long"]},
            )
            if o:
                placed.append(o)
        return placed

    def symbols(self, broker) -> set[str]:
        return {o["symbol"] for o in broker.orders(self.name)} | {x["symbol"] for x in broker.positions(self.name)}

    def on_close(self, daily: dict[str, pd.DataFrame], broker, ts: str) -> None:
        p = self.p
        for o in broker.orders(self.name):
            d = daily.get(o["symbol"])
            if d is None or len(d) < 21:
                continue
            bar, avg_vol = d.iloc[-1], float(d["v"].iloc[-21:-1].mean())
            if bar["c"] >= o["trigger"] and (avg_vol <= 0 or bar["v"] >= p["volume_multiple"] * avg_vol):
                pos = broker.fill(o, float(bar["c"]), ts)
                if pos:
                    pos["meta"]["peak_close"] = float(bar["c"])
        for pos in broker.positions(self.name):
            d = daily.get(pos["symbol"])
            if d is None or len(d) < 15 or pos["entry_ts"] == ts:
                continue
            close, atr = float(d["c"].iloc[-1]), _atr(d)
            m = pos["meta"]
            m["peak_close"] = max(m.get("peak_close", pos["entry"]), close)
            trail = m["peak_close"] - p["trail_atr"] * atr
            if close < m["close_stop"]:
                broker.close(pos, close, ts, "CLOSE_STOP")
            elif close < trail:
                broker.close(pos, close, ts, "TRAIL")
            else:  # ratchet the intraday hard stop up behind the trail, never down
                pos["stop"] = round(max(pos["stop"], max(m["close_stop"], trail) - p["hard_stop_atr"] * atr), 2)


class OpeningRangeBreakout:
    """Intraday cash: high/low of the first `range_minutes`, OCO stop-entries on both
    sides, stop at the opposite side, fixed-R target, squared off by the engine.
    With `require_narrow_day`, only stocks whose last daily bar was an NR7 or an
    inside bar (Crabel's narrow-range ORB)."""

    product = "MIS"

    def __init__(self, name: str, p: dict, watchlist: list[str]):
        self.name, self.p, self.watchlist = name, p, watchlist
        self.start = hhmm("09:15")
        self.range_end = (datetime.combine(datetime.today(), self.start) + timedelta(minutes=p["range_minutes"])).time()
        self.last_entry = hhmm(p["last_entry"])

    def prepare(self, data, today, mem: dict) -> None:
        if not self.p.get("require_narrow_day"):
            return
        narrow = []
        for sym, d in data.daily(self.watchlist, 30, today).items():
            if len(d) < 7:
                continue
            rng = d["h"] - d["l"]
            nr7 = rng.iloc[-1] <= rng.iloc[-7:].min()
            inside = d["h"].iloc[-1] < d["h"].iloc[-2] and d["l"].iloc[-1] > d["l"].iloc[-2]
            if nr7 or inside:
                narrow.append(sym)
        mem["_narrow"] = sorted(narrow)
        log.info("%s: %d narrow-range stocks today: %s", self.name, len(narrow), ", ".join(narrow))

    def on_bar(self, symbol: str, t: datetime, bar: dict, broker, mem: dict) -> None:
        if self.p.get("require_narrow_day") and symbol not in mem.get("_narrow", []):
            return
        r = mem.setdefault(symbol, {"hi": None, "lo": None, "armed": False})
        if r["armed"] or t.time() < self.start:
            return
        if t.time() < self.range_end:
            r["hi"] = bar["h"] if r["hi"] is None else max(r["hi"], bar["h"])
            r["lo"] = bar["l"] if r["lo"] is None else min(r["lo"], bar["l"])
            return
        r["armed"] = True  # first bar after the range: decide once, never re-arm
        if r["hi"] is None or t.time() >= self.last_entry:
            return
        width_pct = (r["hi"] - r["lo"]) / r["lo"] * 100
        if not (self.p["min_range_pct"] <= width_pct <= self.p["max_range_pct"]):
            return
        expires = t.strftime("%Y-%m-%d ") + self.p["last_entry"]
        oco = f"{symbol}:{t.date()}"
        for direction, trig, stop in (("LONG", r["hi"], r["lo"]), ("SHORT", r["lo"], r["hi"])):
            if direction == "SHORT" and not self.p.get("allow_short", True):
                continue
            broker.place(self.name, symbol, direction, trigger=trig, stop=stop, product=self.product,
                         target_r=self.p["target_r"], ts=_ts(t), expires_at=expires, oco=oco,
                         meta={"range_pct": round(width_pct, 3)})


class OptionsBuyer:
    """Buys NIFTY weekly CE (LONG signal) / PE (SHORT signal) from a spot signal in
    signals.py. Exits on the spot stop/target, a premium stop, or 15:15. Sized in
    lots from an ATM-delta estimate of premium risk. Needs a Kite session for
    option prices; without one it logs the signal and stays flat."""

    product = "OPT"
    underlying = "NIFTY"

    def __init__(self, name: str, p: dict, watchlist: list[str] | None = None):
        self.name, self.p, self.watchlist = name, p, [self.underlying]
        self.signal = None  # built per day in _warmup, once the data source (and its bar size) is known
        self.squareoff = hhmm(p.get("squareoff", "15:15"))
        self.data = None  # set by the engine
        self._warm_for = None

    def _warmup(self, t: datetime) -> None:
        """Fresh signal each day, its indicators rebuilt from prior days + today before t.
        Rebuilding (not appending) keeps a long-running or restarted engine identical."""
        if self._warm_for == t.date():
            return
        self._warm_for = t.date()
        self.signal = SIGNALS[self.p["signal"]](self.p, step_minutes=getattr(self.data, "bar_minutes", 1))
        if not self.signal.needs_warmup:
            return
        hist = self.data.spot_history(self.underlying, self.p.get("warmup_days", 5), t.date())
        today = self.data.intraday([self.underlying], t.date()).get(self.underlying)
        frames = [f for f in (hist, None if today is None else today[today.index < t]) if f is not None]
        n = 0
        for f in frames:
            for bt, row in f.iterrows():
                self.signal.on_bar(bt.to_pydatetime(), dict(row), {}, allow_entry=False)
                n += 1
        log.info("%s: warmed up on %d spot bars", self.name, n)

    def _price(self, symbol: str, t: datetime, side: str):
        return self.data.option_price(symbol, t, side, self.p.get("spread_points", 1.0))

    def _exit(self, pos: dict, t: datetime, reason: str, broker) -> None:
        got = self._price(pos["symbol"], t, "sell")
        px, src = got if got else (broker.s["marks"].get(pos["symbol"], pos["entry"]), "last_mark")
        pos["meta"]["exit_source"] = src
        broker.close(pos, px, _ts(t), reason, slippage=False)

    def _manage(self, pos: dict, t: datetime, bar: dict, broker) -> None:
        m = pos["meta"]
        hit = spot_exit(m, t, bar, self.squareoff)
        if hit:
            self._exit(pos, t, hit[1], broker)
            return
        got = self._price(pos["symbol"], t, "sell")
        if got:
            broker.s["marks"][pos["symbol"]] = got[0]
            if got[0] <= pos["entry"] * (1 - self.p["premium_stop_pct"] / 100):
                self._exit(pos, t, "PREMIUM_STOP", broker)
                return
        if self.p.get("max_minutes") and t - datetime.strptime(pos["entry_ts"], "%Y-%m-%d %H:%M") >= \
                timedelta(minutes=self.p["max_minutes"]):
            self._exit(pos, t, "TIME", broker)

    def _expiry(self, today):
        for e in self.data.expiries(self.underlying):
            if e > today or (e == today and self.p.get("trade_expiry_day", False)):
                return e
        return None

    def _enter(self, sig: dict, t: datetime, broker, mem: dict) -> None:
        p = self.p
        expiry = self._expiry(t.date())
        if expiry is None:
            log.warning("%s: no option expiry available", self.name)
            return
        right = "CE" if sig["side"] == "LONG" else "PE"
        step = p.get("strike_step", 50)
        itm = p.get("strike_offset", 0) * step  # >0 = in the money
        strike = round(sig["entry"] / step) * step + (-itm if right == "CE" else itm)
        c = self.data.contract(self.underlying, expiry, strike, right)
        got = c and self._price(c["symbol"], t, "buy")
        if not got:
            log.warning("%s: no price for %s %s %s", self.name, expiry, strike, right)
            return
        premium, src = got
        spot_risk = abs(sig["entry"] - sig["stop"])
        risk_unit = min(p.get("delta", 0.5) * spot_risk, premium * p["premium_stop_pct"] / 100)
        eq = broker.equity(self.name)
        lots = math.floor(eq * p["risk_per_trade_pct"] / 100 / (risk_unit * c["lot_size"]))
        lots = min(lots, p["max_lots"], math.floor(eq * p["max_premium_pct"] / 100 / (premium * c["lot_size"])))
        if lots < 1:
            log.info("%s: signal skipped, 1 lot exceeds risk/premium limits", self.name)
            return
        broker.open(self.name, c["symbol"], premium, lots * c["lot_size"], self.product, _ts(t), risk_unit,
                    meta={**sig, **c, "lots": lots, "entry_source": src, "signal_ts": _ts(t)})

    def on_bar(self, symbol: str, t: datetime, bar: dict, broker, mem: dict) -> None:
        if symbol != self.underlying:
            return
        self._warmup(t)
        mem.setdefault("start_equity", broker.equity(self.name))
        pos = next(iter(broker.positions(self.name)), None)
        if pos:
            self._manage(pos, t, bar, broker)
            pos = next(iter(broker.positions(self.name)), None)
        sig = self.signal.on_bar(t, bar, mem.setdefault("sig", {}), allow_entry=pos is None)
        if not sig:
            return
        log.info("%s: %s signal at %s, spot %.1f stop %.1f target %.1f", self.name, sig["side"], _ts(t),
                 sig["entry"], sig["stop"], sig["target"])
        if self.p.get("only_side") and sig["side"] != self.p["only_side"]:  # e.g. "SHORT": buy puts only
            log.info("%s: %s signal ignored (only_side %s)", self.name, sig["side"], self.p["only_side"])
        elif broker.equity(self.name) <= mem["start_equity"] * (1 - self.p["max_daily_loss_pct"] / 100):
            log.info("%s: daily loss limit hit, signal ignored", self.name)
        elif not self.data.options_ready:
            log.info("%s: no Kite session, signal not traded", self.name)
        else:
            self._enter(sig, t, broker, mem)


_DAILY_MEMO: dict = {}
_EVENT_MEMO: dict = {}
def _prune_memo(today) -> None:
    for k in [k for k in _EVENT_MEMO if today not in k]:
        del _EVENT_MEMO[k]


_ENTRY_KEYS = {"event", "watchlist", "min_turnover_cr", "min_gap_pct", "vol_multiple", "close_pos", "min_ret_pct",
               "kinds"}


def _universe_daily(data, p: dict, today) -> dict[str, pd.DataFrame]:
    """60 days of daily bars before `today` for the watchlist, shared by every
    event strategy that morning (one Yahoo download, not one per strategy)."""
    key = (id(data), p.get("watchlist", "NIFTY500"), today)
    if key not in _DAILY_MEMO:
        _DAILY_MEMO.clear()
        syms = data.watchlist(key[1])
        _DAILY_MEMO[key] = {s: d for s, d in data.daily(syms, 60, today).items() if len(d)}
    return _DAILY_MEMO[key]


class EventMomentum:
    """Buy the next open after a stock *reacts* to news: the reaction (price + volume)
    is the filter, so the strategy never has to read the news itself. Picked from
    papertrade.research, where these were the only daily long signals that beat a
    matched equal-weight buy-and-hold after costs in every year 2024-26.

    `event` (all judged on the last completed session's bar, liquid Nifty 500 only):
    - gap:      gap up >= min_gap_pct, volume >= vol_multiple x 20d avg, close in the
                top (1 - close_pos) of the range and above the open   (news proxy)
    - earnings: NSE results date, 2-session reaction >= min_ret_pct on >= vol_multiple
                peak volume (post-earnings drift)
    - news:     NSE announcement of `kinds` (credit rating, order win, ...), reaction
                session >= min_ret_pct on >= vol_multiple volume
    Entry: market order at the next open. Stop: the reaction's low (never more than
    stop_atr ATRs below the close), or `stop_pct` below the fill with an optional
    `target_pct` above it. Exit: max_hold_days (engine time stop), plus an
    optional chandelier trail (highest high since entry - trail_atr x ATR14),
    ratcheted at each close and enforced intraday by the broker."""

    product = "CNC"

    def __init__(self, name: str, p: dict, watchlist: list[str] | None = None):
        self.name, self.p, self.watchlist = name, p, []
        self.data = None

    # ---- detection, on bars before `today` only

    def _liquid(self, d: pd.DataFrame) -> bool:
        tail = d.tail(20)
        return len(d) >= 30 and float((tail["c"] * tail["v"]).mean()) >= self.p.get("min_turnover_cr", 10) * 1e7 \
            and float(d["c"].iloc[-1]) >= 50

    def _ev(self, today):
        """NSE events of the last ~2 weeks (papertrade.news caches past periods on disk),
        shared by every strategy of the same kind that morning."""
        from . import news

        key = ("events", self.p["event"], today)
        if key not in _EVENT_MEMO:
            lo = today - timedelta(days=14)
            try:
                _prune_memo(today)
                _EVENT_MEMO[key] = (news.results_calendar(lo, today) if self.p["event"] == "earnings"
                                    else news.announcements(lo, today))
            except Exception as exc:  # NSE down: trade nothing today rather than guess
                log.warning("%s: NSE events unavailable: %s", self.name, exc)
                return None
        return _EVENT_MEMO[key]

    def _candidates(self, daily: dict[str, pd.DataFrame], sessions: list, today) -> list[dict]:
        p, out = self.p, []
        last = sessions[-1]
        if p["event"] == "gap":
            for sym, d in daily.items():
                if d.index[-1] != last or not self._liquid(d):
                    continue
                b, prev, vavg = d.iloc[-1], d.iloc[-2], float(d["v"].iloc[-21:-1].mean())
                rng = b["h"] - b["l"]
                if (vavg > 0 and rng > 0 and b["o"] / prev["c"] - 1 >= p["min_gap_pct"] / 100
                        and b["v"] >= p["vol_multiple"] * vavg and (b["c"] - b["l"]) / rng >= p["close_pos"]
                        and b["c"] > b["o"]):
                    out.append({"symbol": sym, "low": float(b["l"]), "rank": b["v"] / vavg,
                                "close": (b["c"] - b["l"]) / rng, "gap": b["o"] / prev["c"] - 1,
                                "why": f"gap {b['o'] / prev['c'] - 1:+.1%}, vol {b['v'] / vavg:.1f}x"})
            return out
        ev = self._ev(today)
        if ev is None or ev.empty:
            return out
        if p["event"] == "earnings":
            # results dated on/before the second-last session, reaction = that session + the last one
            if len(sessions) < 3:
                return out
            first = sessions[-2]
            ev = ev[(ev["date"] > sessions[-3]) & (ev["date"] <= first)]
            window = 2
            whys = {r.symbol: f"results {r.date}" for r in ev.itertuples()}
        else:
            from .news import reaction_session

            ev = ev[ev["kind"].isin(p["kinds"])]
            ev = ev[[reaction_session(t.to_pydatetime(), sessions) == last for t in ev["ts"]]]
            window = 1
            whys = {r.symbol: f"{r.kind.lower()} {r.ts:%d-%b %H:%M}" for r in ev.itertuples()}
        for sym, why in whys.items():
            d = daily.get(sym)
            if d is None or d.index[-1] != last or len(d) < window + 21 or not self._liquid(d):
                continue
            react = d.iloc[-window:]
            ret = float(react["c"].iloc[-1] / d["c"].iloc[-window - 1] - 1)
            vavg = float(d["v"].iloc[-window - 20:-window].mean())
            rv = float(react["v"].max()) / vavg if vavg > 0 else 0
            if ret >= p["min_ret_pct"] / 100 and rv >= p["vol_multiple"]:
                out.append({"symbol": sym, "low": float(react["l"].min()), "rank": ret,
                            "why": f"{why}: {ret:+.1%}, vol {rv:.1f}x"})
        return out

    def pre_market(self, data, today, broker, ts: str, done_as_of: str | None) -> str | None:
        bench = data.daily(["NIFTY"], 60, today).get("NIFTY")
        if bench is None or bench.empty:
            return None
        sessions = [i.date() for i in bench.index]
        as_of = str(sessions[-1])
        if as_of == done_as_of:  # holiday / restart: this session was already judged
            return None
        daily = {s: d.set_axis([i.date() for i in d.index]) for s, d in _universe_daily(data, self.p, today).items()}
        key = ("cands", today, tuple(sorted((k, str(v)) for k, v in self.p.items() if k in _ENTRY_KEYS)))
        if key not in _EVENT_MEMO:  # strategies with the same entry rules (different exits) share one scan
            _prune_memo(today)
            _EVENT_MEMO[key] = sorted(self._candidates(daily, sessions, today), key=lambda c: -c["rank"])
        cands = _EVENT_MEMO[key]
        if self.p.get("also"):  # a second event feeding the same slots, e.g. earnings reactions
            sub = EventMomentum(self.name, {**self.p, **self.p["also"], "also": None})
            sub.data = self.data
            extra = sub._candidates(daily, sessions, today)
            cands = cands + [c for c in extra if c["symbol"] not in {x["symbol"] for x in cands}]
        rank = self.p.get("rank_by")  # default: volume multiple (gap) / reaction size (earnings, news)
        if rank:
            cands = sorted(cands, key=lambda c: -c.get(rank, 0))
        regime = self.p.get("regime_sma")
        if regime:  # no new buys while NIFTY closed below its N-day average
            nifty = data.daily(["NIFTY"], int(regime * 1.6), today).get("NIFTY")
            if nifty is not None and len(nifty) >= regime and nifty["c"].iloc[-1] < nifty["c"].tail(regime).mean():
                log.info("%s: NIFTY below SMA%d, no new buys", self.name, regime)
                return as_of
        placed = 0
        for c in cands:
            if placed >= self.p["max_new_per_day"] or broker.busy(self.name, c["symbol"]):
                continue
            d = daily[c["symbol"]]
            close, atr = float(d["c"].iloc[-1]), _atr(d)
            if self.p.get("max_price") and close > self.p["max_price"]:  # small accounts: whole shares fill the slot badly
                continue
            stop = max(c["low"], close - self.p.get("stop_atr", 3.0) * atr)
            if self.p.get("stop_pct"):  # fixed % of the fill price (broker re-bases it at the fill)
                stop = close * (1 - self.p["stop_pct"] / 100)
            if broker.place(self.name, c["symbol"], "LONG", trigger=close, stop=round(stop, 2),
                            product=self.product, target_r=self.p.get("target_r"), ts=ts, sessions_left=1,
                            at_open=True, stop_pct=self.p.get("stop_pct"), target_pct=self.p.get("target_pct"),
                            meta={"event": self.p["event"], "why": c["why"], "signal_date": as_of}):
                placed += 1
                log.info("%s: buy %s at the open (%s)", self.name, c["symbol"], c["why"])
        log.info("%s: %d candidates from %s, %d orders", self.name, len(cands), as_of, placed)
        return as_of

    # ---- trailing stop, judged at the close

    def symbols(self, broker) -> set[str]:
        return {x["symbol"] for x in broker.positions(self.name)} if self.p.get("trail_atr") else set()

    def on_close(self, daily: dict[str, pd.DataFrame], broker, ts: str) -> None:
        k = self.p.get("trail_atr")
        for pos in broker.positions(self.name):
            d = daily.get(pos["symbol"])
            if not k or d is None or len(d) < 15:
                continue
            since = d[d.index >= pd.Timestamp(pos["entry_ts"][:10])]
            peak = max(pos["meta"].get("peak", pos["entry"]), float(since["h"].max()))
            pos["meta"]["peak"] = peak
            new = round(peak - k * _atr(d), 2)
            if new > pos["stop"]:
                pos["stop"] = new
                pos["meta"]["trailed"] = True


class OptionSpreadSwing:
    """Swing NIFTY debit spread, judged once a day at the close (RESEARCH.md §19, studies/swing_spread.py).

    EMA20 vs EMA50 on NIFTY's daily closes *before* today picks the side; today's close trades it, as in
    the study. Long: buy the CE `itm` points ITM, sell the CE `otm` points OTM; short: the same with puts.
    Monthly expiry with >= `min_days` left, rolled at <= `roll_days`. Both legs are managed NRML
    positions, priced off the session's last traded minute close +/- half the configured spread per leg.
    """

    product = "NRML"
    underlying = "NIFTY"

    def __init__(self, name: str, p: dict, watchlist: list[str] | None = None):
        self.name, self.p, self.watchlist = name, p, []  # no minute bars needed
        self.data = None  # set by the engine

    def symbols(self, broker) -> set[str]:
        return {self.underlying}

    def _side(self, today) -> int:
        c = self.data.daily([self.underlying], self.p.get("history_days", 400), today).get(self.underlying)
        if c is None or len(c) < self.p["ema_slow"]:
            return 0
        c = c["c"]
        return 1 if c.ewm(span=self.p["ema_fast"]).mean().iloc[-1] > c.ewm(span=self.p["ema_slow"]).mean().iloc[-1] \
            else -1

    def _monthly(self, today):
        ex = sorted(self.data.expiries(self.underlying))
        last = [e for i, e in enumerate(ex) if i + 1 == len(ex) or (ex[i + 1].year, ex[i + 1].month) != (e.year, e.month)]
        return next((e for e in last if (e - today).days >= self.p.get("min_days", 10)), None)

    def _px(self, symbol: str, day, side: str, spread: float):
        c = self.data.option_close(symbol, day)
        return None if c is None else (c + spread / 2 if side == "buy" else max(c - spread / 2, 0.05))

    def on_close(self, daily: dict[str, pd.DataFrame], broker, ts: str) -> None:
        p, today = self.p, datetime.strptime(ts, "%Y-%m-%d %H:%M").date()
        spot_df = daily.get(self.underlying)
        if spot_df is None or spot_df.empty or spot_df.index[-1].date() != today:
            log.warning("%s: no NIFTY close for %s, skipped", self.name, today)
            return
        spot = float(spot_df["c"].iloc[-1])
        side = self._side(today)
        legs = broker.positions(self.name)
        if legs:
            for pos in legs:  # mark both legs at the side we would exit on
                px = self._px(pos["symbol"], today, "sell" if pos["sign"] > 0 else "buy", 0.0)
                if px:
                    broker.s["marks"][pos["symbol"]] = px
            held = legs[0]["meta"]["side"]
            roll = (date.fromisoformat(legs[0]["meta"]["expiry"]) - today).days <= p.get("roll_days", 5)
            if side != held or roll:
                why = "ROLL" if roll and side == held else "SIGNAL"
                for pos in legs:
                    leg = "itm" if pos["sign"] > 0 else "otm"
                    px = self._px(pos["symbol"], today, "sell" if pos["sign"] > 0 else "buy", p[f"spread_{leg}"])
                    broker.close(pos, px if px else broker.s["marks"].get(pos["symbol"], pos["entry"]), ts, why,
                                 slippage=False)
                legs = []
        if legs or side == 0 or not self.data.options_ready:
            return
        expiry = self._monthly(today)
        if expiry is None:
            log.warning("%s: no monthly expiry with %d days left", self.name, p.get("min_days", 10))
            return
        right = "CE" if side > 0 else "PE"
        base = math.floor(spot / 100) * 100 if side > 0 else math.ceil(spot / 100) * 100
        long_k = base - side * (p["itm"] - 100)  # same strike rule as the study
        short_k = base + side * p["otm"]
        lc, sc = (self.data.contract(self.underlying, expiry, k, right) for k in (long_k, short_k))
        lp = lc and self._px(lc["symbol"], today, "buy", p["spread_itm"])
        sp = sc and self._px(sc["symbol"], today, "sell", p["spread_otm"])
        if not (lp and sp):
            log.warning("%s: no prices for %s %s/%s %s", self.name, expiry, long_k, short_k, right)
            return
        qty = p.get("lots", 1) * lc["lot_size"]
        meta = {"side": side, "expiry": str(expiry), "spot": spot, "debit": round(lp - sp, 2),
                "legs": [lc["symbol"], sc["symbol"]]}
        broker.open(self.name, lc["symbol"], lp, qty, self.product, ts, lp - sp, meta={**meta, **lc})
        broker.open(self.name, sc["symbol"], sp, qty, self.product, ts, 0.0, meta={**meta, **sc}, sign=-1)
        log.info("%s: opened %s spread %s/%s %s, debit %.1f", self.name, right, long_k, short_k, expiry, lp - sp)


STRATEGY_TYPES = {"swing_pattern": SwingPattern, "swing_position": SwingPosition,
                  "opening_range": OpeningRangeBreakout, "options_buyer": OptionsBuyer,
                  "event_momentum": EventMomentum, "option_spread_swing": OptionSpreadSwing}
