"""Offline tests: event strategies, at-open orders, per-strategy limits, news timing,
the new intraday signals.

    .venv/bin/python -m unittest discover -s papertrade/tests -t .
"""

import unittest
from datetime import date, datetime

import pandas as pd

from papertrade.broker import Broker, empty_state
from papertrade.core import DEFAULT_CONFIG, _deep_merge
from papertrade.news import reaction_session
from papertrade.signals import MacdTrendSignal, RsiPullbackSignal
from papertrade import strategies as st
from papertrade.strategies import EventMomentum

GAP = {"type": "event_momentum", "event": "gap", "min_gap_pct": 3.0, "vol_multiple": 3.0, "close_pos": 0.7,
       "min_turnover_cr": 1, "max_new_per_day": 3, "stop_atr": 3.0, "max_hold_days": 20, "max_open_positions": 8,
       "max_position_pct": 12}
CFG = _deep_merge(DEFAULT_CONFIG, {"slippage_bps": 0, "strategies": {"gap": GAP}})


def history(last=None, n=40, end="2026-11-20"):
    """Flat 100 stock with 1M volume; `last` overrides the final session's bar."""
    idx = pd.date_range(end=end, periods=n, freq="B")
    df = pd.DataFrame({"o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0, "v": 1e6}, index=idx)
    if last:
        for k, v in last.items():
            df.loc[idx[-1], k] = v
    return df


class FakeDaily:
    def __init__(self, frames):
        self.frames = frames

    def watchlist(self, name):
        return [s for s in self.frames if s != "NIFTY"]

    def daily(self, symbols, days, before):
        return {s: d[d.index < pd.Timestamp(before)] for s in symbols if (d := self.frames.get(s)) is not None}


class EventMomentumTests(unittest.TestCase):
    def setUp(self):
        st._DAILY_MEMO.clear()
        self.b = Broker(empty_state([], 1_000_000), CFG)
        self.s = EventMomentum("gap", GAP)

    def run_pre_market(self, frames):
        return self.s.pre_market(FakeDaily(frames), date(2026, 11, 23), self.b, "2026-11-23 08:45", None)

    def test_gap_with_volume_and_strong_close_buys_next_open(self):
        frames = {"NIFTY": history(), "GAPPER": history({"o": 104.0, "h": 110.0, "l": 103.0, "c": 109.0, "v": 5e6}),
                  "WEAK": history({"o": 104.0, "h": 110.0, "l": 103.0, "c": 104.5, "v": 5e6}),  # faded close
                  "QUIET": history({"o": 104.0, "h": 110.0, "l": 103.0, "c": 109.0, "v": 1.5e6})}  # no volume
        self.assertEqual(self.run_pre_market(frames), "2026-11-20")
        orders = self.b.orders("gap")
        self.assertEqual([o["symbol"] for o in orders], ["GAPPER"])
        self.assertTrue(orders[0]["at_open"])
        self.assertEqual(orders[0]["stop"], 103.0)  # the gap day's low (within 3 ATR of the close)

    def test_same_session_is_not_judged_twice(self):
        frames = {"NIFTY": history(), "GAPPER": history({"o": 104.0, "h": 110.0, "l": 103.0, "c": 109.0, "v": 5e6})}
        as_of = self.run_pre_market(frames)
        again = self.s.pre_market(FakeDaily(frames), date(2026, 11, 24), self.b, "2026-11-24 08:45", as_of)
        self.assertIsNone(again)

    def test_at_open_order_fills_at_open_and_stop_same_bar_is_not_ambiguous(self):
        trades = []
        self.b.ledger = type("L", (), {"append": lambda _, k, r: trades.append(r) if k == "trades" else None})()
        self.b.place("gap", "X", "LONG", trigger=109.0, stop=103.0, product="CNC", target_r=None,
                     ts="2026-11-23 08:45", sessions_left=1, at_open=True)
        self.b.on_bar("X", "2026-11-23 09:15", 107.0, 108.0, 102.0, 104.0)  # opens below "trigger", then stops
        self.assertEqual(trades[0]["entry"], 107.0)
        self.assertEqual(trades[0]["reason"], "STOP")  # the open came first, so this order is known
        self.assertEqual(trades[0]["exit"], 103.0)

    def test_per_strategy_limits_override_global(self):
        o = self.b.place("gap", "X", "LONG", trigger=100.0, stop=99.0, product="CNC", target_r=None,
                         ts="2026-11-23 08:45", at_open=True)
        pos = self.b.fill(o, 100.0, "2026-11-23 09:15")
        self.assertEqual(pos["qty"], 1200)  # 12% of 10L at 100, not the global 20%

    def test_slots_fully_invest_in_whole_shares_and_pct_levels_follow_the_fill(self):
        b = Broker(empty_state([], 1_000_000), _deep_merge(CFG, {"strategies": {"small": {"slots": 2}}}))
        b.ensure_account("small", 25_000)
        o = b.place("small", "X", "LONG", trigger=1000.0, stop=930.0, product="CNC", target_r=None,
                    ts="2026-11-23 08:45", at_open=True, stop_pct=7, target_pct=15)
        pos = b.fill(o, 1100.0, "2026-11-23 09:15")  # gapped above the estimate
        self.assertEqual(pos["qty"], 11)  # 12,500 slot / 1,100
        self.assertEqual((pos["stop"], pos["target"]), (1023.0, 1265.0))
        o2 = b.place("small", "Y", "LONG", trigger=20000.0, stop=18600.0, product="CNC", target_r=None,
                     ts="2026-11-23 08:45", at_open=True, stop_pct=7)
        self.assertIsNone(b.fill(o2, 20000.0, "2026-11-23 09:15"))  # one share exceeds the slot: skipped

    def test_trail_ratchets_up_never_down(self):
        s = EventMomentum("gap", {**GAP, "trail_atr": 2.0})
        o = self.b.place("gap", "X", "LONG", trigger=100.0, stop=95.0, product="CNC", target_r=None,
                         ts="2026-11-02 08:45", at_open=True)
        pos = self.b.fill(o, 100.0, "2026-11-02 09:15")
        d = history(n=40)
        d.loc[d.index[-5:], ["h", "c"]] = [[120.0, 119.0]] * 5
        s.on_close({"X": d}, self.b, "2026-11-20 15:45")
        high_stop = pos["stop"]
        self.assertGreater(high_stop, 95.0)  # peak 120 - 2 x ATR (the jump widened ATR)
        wide = pd.DataFrame([{"o": 118.0, "h": 119.0, "l": 90.0, "c": 101.0, "v": 1e6}],
                            index=[pd.Timestamp("2026-11-23")])  # wide bar: ATR up, so the raw trail drops
        s.on_close({"X": pd.concat([d, wide])}, self.b, "2026-11-23 15:45")
        self.assertEqual(pos["stop"], high_stop)


class NewsTimingTests(unittest.TestCase):
    def test_reaction_session(self):
        sessions = [date(2026, 11, 20), date(2026, 11, 23), date(2026, 11, 24)]
        self.assertEqual(reaction_session(datetime(2026, 11, 20, 11, 0), sessions), date(2026, 11, 20))
        self.assertEqual(reaction_session(datetime(2026, 11, 20, 18, 0), sessions), date(2026, 11, 23))  # after close
        self.assertEqual(reaction_session(datetime(2026, 11, 22, 10, 0), sessions), date(2026, 11, 23))  # weekend


P = {"bar_minutes": 5, "bias_minutes": 15, "ema_fast": 20, "ema_slow": 50, "rsi_bull": 55, "rsi_bear": 45,
     "min_stop_pct": 0.08, "target_r": 2.0, "max_trades": 2, "start": "09:45", "last_entry": "14:30"}


def feed(sig, closes, start="2026-11-16 09:15"):
    out = []
    for i, c in enumerate(closes):
        t = pd.Timestamp(start) + pd.Timedelta(minutes=5 * (i % 75)) + pd.Timedelta(days=i // 75)
        r = sig.on_bar(t.to_pydatetime(), {"o": c, "h": c + 1, "l": c - 1, "c": c}, {}, allow_entry=True)
        if r:
            out.append(r)
    return out


class IntradaySignalTests(unittest.TestCase):
    def test_macd_trend_needs_a_trend_and_never_fires_in_a_flat_market(self):
        self.assertEqual(feed(MacdTrendSignal(P, step_minutes=5), [26000.0] * 400), [])

    def test_rsi_pullback_long_in_uptrend(self):
        sig = RsiPullbackSignal({**P, "rsi_dip": 40}, step_minutes=5)
        up = [26000 + 2 * i for i in range(300)]
        dip = [up[-1] - 8 * i for i in range(1, 8)]
        rec = [dip[-1] + 10 * i for i in range(1, 10)]
        mem, fired = {}, []
        for i, c in enumerate(up + dip + rec):
            t = (pd.Timestamp("2026-11-16 09:15") + pd.Timedelta(minutes=5 * (i % 75)) + pd.Timedelta(days=i // 75))
            if i // 75 != (i - 1) // 75:
                mem = {}
            r = sig.on_bar(t.to_pydatetime(), {"o": c, "h": c + 1, "l": c - 1, "c": c}, mem)
            if r:
                fired.append(r)
        self.assertTrue(fired and fired[0]["side"] == "LONG")
        self.assertLess(fired[0]["stop"], fired[0]["entry"])


if __name__ == "__main__":
    unittest.main()
