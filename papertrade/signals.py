"""Index signals for the options strategies, defined purely on NIFTY spot bars.

Shared by the live OptionsBuyer and by signal_check, so the free Yahoo spot
backtest and the paper month run the *same* code. Bars may be 1m (live) or 5m
(signal check); `step_minutes` tells the bucketer which.

Every signal returns {"side": "LONG"|"SHORT", "entry": spot, "stop": spot,
"target": spot} on the bar that triggers it, decided on that bar's close.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

SESSION_OPEN = time(9, 15)


def hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


class Bucketer:
    """Session-anchored (09:15) N-minute bars from smaller bars."""

    def __init__(self, minutes: int, step_minutes: int):
        self.n, self.step = minutes, step_minutes
        self.cur: dict | None = None

    def _start(self, t: datetime) -> datetime:
        open_ = datetime.combine(t.date(), SESSION_OPEN)
        return open_ + timedelta(minutes=((t - open_) // timedelta(minutes=1)) // self.n * self.n)

    def add(self, t: datetime, bar: dict) -> list[dict]:
        """Returns the buckets completed by this bar (0, 1, or 2 when bars were missing)."""
        done = []
        start = self._start(t)
        if self.cur and self.cur["t"] != start:
            done.append(self.cur)  # gap in the feed: close the stale bucket as-is
            self.cur = None
        if self.cur is None:
            self.cur = {"t": start, "o": bar["o"], "h": bar["h"], "l": bar["l"], "c": bar["c"]}
        else:
            self.cur["h"], self.cur["l"], self.cur["c"] = max(self.cur["h"], bar["h"]), min(self.cur["l"], bar["l"]), bar["c"]
        if t + timedelta(minutes=self.step) >= start + timedelta(minutes=self.n):
            done.append(self.cur)
            self.cur = None
        return done


def _ema(values: list[float], span: int) -> float:
    k, e = 2 / (span + 1), values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


def _rsi(closes: list[float], n: int = 14) -> float:
    """Wilder RSI over the full series (seeded on the first n changes)."""
    if len(closes) <= n:
        return 50.0
    ch = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(c, 0) for c in ch[:n]) / n
    loss = sum(max(-c, 0) for c in ch[:n]) / n
    for c in ch[n:]:
        gain = (gain * (n - 1) + max(c, 0)) / n
        loss = (loss * (n - 1) + max(-c, 0)) / n
    return 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)


def _levels(side: str, entry: float, stop: float, min_stop_pct: float, target_r: float) -> dict:
    sign = 1 if side == "LONG" else -1
    risk = max(abs(entry - stop), entry * min_stop_pct / 100)
    return {"side": side, "entry": entry, "stop": entry - sign * risk, "target": entry + sign * target_r * risk}


class OrbSignal:
    """First close outside the opening range, once a day. Stop at the range
    midpoint ("mid") or the far side ("opposite")."""

    needs_warmup = False

    def __init__(self, p: dict, step_minutes: int = 1):
        self.p = p
        self.range_end = (datetime.combine(datetime.today(), SESSION_OPEN)
                          + timedelta(minutes=p["range_minutes"])).time()
        self.last_entry = hhmm(p["last_entry"])

    def on_bar(self, t: datetime, bar: dict, mem: dict, allow_entry: bool = True) -> dict | None:
        p = self.p
        if t.time() < SESSION_OPEN:
            return None
        if t.time() < self.range_end:
            mem["hi"] = bar["h"] if mem.get("hi") is None else max(mem["hi"], bar["h"])
            mem["lo"] = bar["l"] if mem.get("lo") is None else min(mem["lo"], bar["l"])
            return None
        if (not allow_entry or mem.get("hi") is None or mem.get("trades", 0) >= p.get("max_trades", 1)
                or t.time() >= self.last_entry):
            return None
        hi, lo = mem["hi"], mem["lo"]
        width = (hi - lo) / lo * 100
        if not (p["min_range_pct"] <= width <= p["max_range_pct"]):
            return None
        side = "LONG" if bar["c"] > hi else "SHORT" if bar["c"] < lo else None
        if side is None:
            return None
        mem["trades"] = mem.get("trades", 0) + 1
        stop = (hi + lo) / 2 if p.get("stop", "mid") == "mid" else (lo if side == "LONG" else hi)
        return _levels(side, bar["c"], stop, p.get("min_stop_pct", 0.0), p["target_r"]) | {"range_pct": round(width, 3)}


class Nr7TrendSignal:
    """5m NR7 bar (narrowest of the day's last 7), broken by a later close in
    the direction of the 15m trend (EMA20 vs EMA50 + RSI14). Port of
    nr7-options-scanner/app.py without its VWAP filter (index volume is zero)."""

    needs_warmup = True

    def __init__(self, p: dict, step_minutes: int = 1):
        self.p = p
        self.b5 = Bucketer(p.get("bar_minutes", 5), step_minutes)
        self.b15 = Bucketer(p.get("bias_minutes", 15), step_minutes)
        self.day = None
        self.today5: list[dict] = []
        self.closes15: list[float] = []
        self.setup: dict | None = None
        self.start, self.last_entry = hhmm(p.get("start", "09:45")), hhmm(p["last_entry"])

    def bias(self) -> str | None:
        p = self.p
        c = self.closes15[-300:]
        if len(c) < p.get("ema_slow", 50):
            return None
        fast, slow, rsi = _ema(c, p.get("ema_fast", 20)), _ema(c, p.get("ema_slow", 50)), _rsi(c)
        if c[-1] > fast > slow and rsi > p.get("rsi_bull", 55):
            return "LONG"
        if c[-1] < fast < slow and rsi < p.get("rsi_bear", 45):
            return "SHORT"
        return None

    def on_bar(self, t: datetime, bar: dict, mem: dict, allow_entry: bool = True) -> dict | None:
        p = self.p
        if t.date() != self.day:
            self.day, self.today5, self.setup = t.date(), [], None
            self.b5.cur = self.b15.cur = None
        self.closes15 += [b["c"] for b in self.b15.add(t, bar)]

        signal = None
        s = self.setup
        if (allow_entry and s and self.start <= t.time() < self.last_entry
                and mem.get("trades", 0) < p.get("max_trades", 2) and mem.get("last_setup") != s["key"]):
            side = "LONG" if bar["c"] > s["h"] else "SHORT" if bar["c"] < s["l"] else None
            if side and side == self.bias():
                mem["trades"] = mem.get("trades", 0) + 1
                mem["last_setup"] = s["key"]
                stop = s["l"] if side == "LONG" else s["h"]
                signal = _levels(side, bar["c"], stop, p.get("min_stop_pct", 0.08), p["target_r"])
                self.setup = None

        for b in self.b5.add(t, bar):
            self.today5.append(b)
            if self.setup:
                self.setup["left"] -= 1
                if self.setup["left"] <= 0:
                    self.setup = None
            last7 = self.today5[-7:]
            if len(last7) == 7 and (b["h"] - b["l"]) <= min(x["h"] - x["l"] for x in last7):
                self.setup = {"h": b["h"], "l": b["l"], "left": p.get("setup_valid_bars", 3),
                              "key": b["t"].strftime("%Y-%m-%d %H:%M")}
        return signal


class MacdTrendSignal(Nr7TrendSignal):
    """5m MACD(12,26,9) histogram crosses zero in the direction of the 15m trend
    (same EMA20/50 + RSI bias as nr7_trend). Stop beyond the last 3 five-minute
    bars' extreme. MACD state runs across days, so it needs warmup."""

    def __init__(self, p: dict, step_minutes: int = 1):
        super().__init__(p, step_minutes)
        self.e_fast = self.e_slow = self.e_sig = self.hist = None

    def _macd(self, c: float) -> tuple[float | None, float | None]:
        k = lambda n: 2 / (n + 1)  # noqa: E731
        if self.e_fast is None:
            self.e_fast = self.e_slow = c
            self.e_sig = 0.0
            return None, None
        self.e_fast += k(self.p.get("macd_fast", 12)) * (c - self.e_fast)
        self.e_slow += k(self.p.get("macd_slow", 26)) * (c - self.e_slow)
        m = self.e_fast - self.e_slow
        self.e_sig += k(self.p.get("macd_signal", 9)) * (m - self.e_sig)
        prev, self.hist = self.hist, m - self.e_sig
        return prev, self.hist

    def on_bar(self, t: datetime, bar: dict, mem: dict, allow_entry: bool = True) -> dict | None:
        p = self.p
        if t.date() != self.day:
            self.day, self.today5 = t.date(), []
            self.b5.cur = self.b15.cur = None
        self.closes15 += [b["c"] for b in self.b15.add(t, bar)]
        signal = None
        for b in self.b5.add(t, bar):
            self.today5.append(b)
            prev, hist = self._macd(b["c"])
            if (prev is None or not allow_entry or len(self.today5) < 3 or mem.get("trades", 0) >= p.get("max_trades", 2)
                    or not (self.start <= t.time() < self.last_entry)):
                continue
            side = "LONG" if prev <= 0 < hist else "SHORT" if prev >= 0 > hist else None
            if side and side == self.bias():
                last3 = self.today5[-3:]
                stop = min(x["l"] for x in last3) if side == "LONG" else max(x["h"] for x in last3)
                mem["trades"] = mem.get("trades", 0) + 1
                signal = _levels(side, b["c"], stop, p.get("min_stop_pct", 0.08), p["target_r"])
        return signal


class RsiPullbackSignal(Nr7TrendSignal):
    """With the 15m trend: 5m RSI(14) pulls back below `rsi_dip` (above 100-rsi_dip
    for shorts), then recovers through 50. Stop at the pullback's extreme."""

    def __init__(self, p: dict, step_minutes: int = 1):
        super().__init__(p, step_minutes)
        self.closes5: list[float] = []

    def bias(self) -> str | None:
        """Trend only (EMA20 vs EMA50 on 15m): a pullback dips price below EMA20 and
        RSI under 55, so the entry bias of nr7_trend would veto every pullback."""
        c = self.closes15[-300:]
        if len(c) < self.p.get("ema_slow", 50):
            return None
        fast, slow = _ema(c, self.p.get("ema_fast", 20)), _ema(c, self.p.get("ema_slow", 50))
        return "LONG" if fast > slow else "SHORT"

    def on_bar(self, t: datetime, bar: dict, mem: dict, allow_entry: bool = True) -> dict | None:
        p = self.p
        if t.date() != self.day:
            self.day, self.today5 = t.date(), []
            self.b5.cur = self.b15.cur = None
            mem.pop("pull", None)
        self.closes15 += [b["c"] for b in self.b15.add(t, bar)]
        signal, dip = None, p.get("rsi_dip", 40)
        for b in self.b5.add(t, bar):
            self.today5.append(b)
            self.closes5 = (self.closes5 + [b["c"]])[-300:]
            rsi, bias = _rsi(self.closes5), self.bias()
            pull = mem.get("pull")
            if pull and pull["side"] != bias:
                pull = mem["pull"] = None
            if pull:
                pull["ext"] = min(pull["ext"], b["l"]) if pull["side"] == "LONG" else max(pull["ext"], b["h"])
            if bias == "LONG" and rsi < dip and not pull:
                mem["pull"] = {"side": "LONG", "ext": b["l"]}
            elif bias == "SHORT" and rsi > 100 - dip and not pull:
                mem["pull"] = {"side": "SHORT", "ext": b["h"]}
            elif pull and ((pull["side"] == "LONG" and rsi > 50) or (pull["side"] == "SHORT" and rsi < 50)):
                mem["pull"] = None
                if (allow_entry and mem.get("trades", 0) < p.get("max_trades", 2)
                        and self.start <= t.time() < self.last_entry):
                    mem["trades"] = mem.get("trades", 0) + 1
                    signal = _levels(pull["side"], b["c"], pull["ext"], p.get("min_stop_pct", 0.08), p["target_r"])
        return signal


def spot_exit(pos: dict, t: datetime, bar: dict, squareoff: time) -> tuple[float, str] | None:
    """Spot-level exit for an open signal: stop first, then target, then time."""
    if t.time() >= squareoff:
        return bar["o"], "SQUAREOFF"
    long_ = pos["side"] == "LONG"
    if (long_ and bar["l"] <= pos["stop"]) or (not long_ and bar["h"] >= pos["stop"]):
        return pos["stop"], "STOP"
    if (long_ and bar["h"] >= pos["target"]) or (not long_ and bar["l"] <= pos["target"]):
        return pos["target"], "TARGET"
    return None


SIGNALS = {"orb": OrbSignal, "nr7_trend": Nr7TrendSignal, "macd_trend": MacdTrendSignal,
           "rsi_pullback": RsiPullbackSignal}
