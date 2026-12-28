"""Offline tests: broker fill rules, strategies, engine session logic.

    .venv/bin/python -m unittest papertrade.tests.test_papertrade
"""

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from papertrade.broker import Broker, empty_state
from papertrade.charges import round_trip
from papertrade.core import DEFAULT_CONFIG, _deep_merge
from papertrade.engine import Engine

CFG = _deep_merge(DEFAULT_CONFIG, {
    "slippage_bps": 0,
    "strategies": {
        "nr7_swing": {"type": "swing_pattern", "pattern": "NR7", "min_score": 7, "max_new_per_day": 2,
                      "long_only": True, "entry_window_days": 3, "target_r": 2.0, "max_hold_days": 2},
        "orb": {"type": "opening_range", "watchlist": ["AAA"], "range_minutes": 15, "min_range_pct": 0.1,
                "max_range_pct": 5.0, "last_entry": "14:30", "target_r": 2.0},
    },
})


def broker():
    return Broker(empty_state(["s"], 1_000_000), CFG)


class FakeData:
    def __init__(self, rows=None, bars=None, as_of="2026-11-20"):
        self.rows, self.bars, self.as_of = rows or [], bars or {}, as_of

    def watchlist(self, name):
        return name

    def scan(self, today, patterns):
        return self.rows, self.as_of

    def intraday(self, symbols, day):
        return {s: df for s, df in self.bars.items() if s in symbols}


def bars(start, rows):
    idx = pd.date_range(start, periods=len(rows), freq="1min")
    return pd.DataFrame(rows, index=idx, columns=["o", "h", "l", "c"], dtype=float)


def scan_row(stock, score=8, trend="BULLISH", buy=100.0, stop=95.0):
    return {"Stock": stock, "Pattern": "NR7", "Score": score, "Trend": trend, "Liquidity_Cr": 50,
            "BUY_ABOVE": buy, "SELL_BELOW": stop, "StopLoss_Long": stop, "StopLoss_Short": buy,
            "Signal_Date": "2026-11-20"}


class BrokerTests(unittest.TestCase):
    def test_gap_fills_at_open_not_trigger(self):
        b = broker()
        b.place("s", "X", "LONG", 100, 95, "CNC", 2.0, "2026-11-23 09:00")
        b.on_bar("X", "2026-11-23 09:15", 102, 103, 101, 102)
        (pos,) = b.positions()
        self.assertEqual(pos["entry"], 102)
        self.assertEqual(pos["target"], 102 + 2 * 7)

    def test_no_fill_without_touch(self):
        b = broker()
        b.place("s", "X", "LONG", 100, 95, "CNC", 2.0, "t0")
        b.on_bar("X", "t1", 98, 99.9, 97, 99)
        self.assertEqual(len(b.positions()), 0)
        self.assertEqual(len(b.orders()), 1)

    def test_stop_first_when_both_touched(self):
        b = broker()
        b.place("s", "X", "LONG", 100, 95, "CNC", 2.0, "t0")
        b.on_bar("X", "t1", 99, 100.5, 99, 100)
        b.on_bar("X", "t2", 100, 200, 90, 100)
        self.assertEqual(len(b.positions()), 0)
        self.assertLess(b.s["accounts"]["s"]["realized"], 0)

    def test_target_hit_books_profit_net_of_charges(self):
        b = broker()
        b.place("s", "X", "LONG", 100, 95, "CNC", 2.0, "t0")
        b.on_bar("X", "t1", 99, 100, 99, 100)
        b.on_bar("X", "t2", 105, 111, 104, 110)
        a = b.s["accounts"]["s"]
        self.assertEqual(len(b.positions()), 0)
        self.assertGreater(a["realized"], 0)
        self.assertGreater(a["charges"], 0)
        self.assertAlmostEqual(b.equity("s"), 1_000_000 + a["realized"] - a["charges"])

    def test_sizing_respects_risk_and_position_cap(self):
        b = broker()
        b.place("s", "X", "LONG", 100, 99, "CNC", 2.0, "t0")  # Rs 1 risk -> risk sizing says 5000 sh
        b.on_bar("X", "t1", 99.5, 100, 99.5, 100)
        self.assertEqual(b.positions()[0]["qty"], 2000)  # capped at 20% of 10L

    def test_drawdown_brake_halves_new_size(self):
        cfg = _deep_merge(CFG, {"strategies": {"s": {"slots": 2, "dd_cut_pct": 10}}})
        b = Broker(empty_state(["s"], 100_000), cfg)
        b.place("s", "X", "LONG", 100, 95, "CNC", 2.0, "t0", at_open=True)
        b.on_bar("X", "t1", 100, 100, 100, 100)
        self.assertEqual(b.positions()[0]["qty"], 500)  # half the equity: brake off
        b.close(b.positions()[0], 70, "t2", "STOP")  # -15 % of equity
        b.place("s", "Y", "LONG", 100, 95, "CNC", 2.0, "t3", at_open=True)
        b.on_bar("Y", "t4", 100, 100, 100, 100)
        eq = b.equity("s")
        self.assertEqual(b.positions()[0]["qty"], int(eq / 2 * 0.5 / 100))

    def test_short_mirrors_long(self):
        b = broker()
        b.place("s", "X", "SHORT", 100, 105, "MIS", 2.0, "t0")
        b.on_bar("X", "t1", 101, 101, 99, 99.5)
        b.on_bar("X", "t2", 95, 95, 89, 90)
        self.assertGreater(b.s["accounts"]["s"]["realized"], 0)

    def test_oco_cancels_sibling(self):
        b = broker()
        b.place("s", "X", "LONG", 101, 99, "MIS", 2.0, "t0", oco="g")
        b.place("s", "X", "SHORT", 99, 101, "MIS", 2.0, "t0", oco="g")
        b.on_bar("X", "t1", 100, 101.5, 100, 101.2)
        self.assertEqual(len(b.positions()), 1)
        self.assertEqual(len(b.orders()), 0)

    def test_charges_delivery_vs_intraday(self):
        self.assertGreater(round_trip("CNC", 100_000, 100_000), round_trip("MIS", 100_000, 100_000))
        self.assertAlmostEqual(round_trip("MIS", 100_000, 100_000), 82.45, delta=0.05)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "state.json"

    def engine(self, data):
        return Engine(CFG, data, state_path=self.tmp)

    def test_scan_places_top_long_setups_only(self):
        rows = [scan_row("A", 9), scan_row("B", 8), scan_row("C", 10, trend="BEARISH"),
                scan_row("D", 6), scan_row("E", 7)]
        e = self.engine(FakeData(rows=rows))
        e.tick(datetime(2026, 11, 23, 8, 50))
        self.assertEqual(sorted(o["symbol"] for o in e.broker.orders("nr7_swing")), ["A", "B"])
        e.day["scan_done"] = False  # holiday re-scan of the same session must not duplicate
        e.daily_scan(datetime(2026, 11, 23, 9, 0))
        self.assertEqual(len(e.broker.orders("nr7_swing")), 2)

    def test_symbols_missing_from_the_live_feed_are_dropped(self):
        data = FakeData(rows=[scan_row("A", 9), scan_row("GONE", 10)])
        data.tradable = lambda s: s != "GONE"
        e = self.engine(data)
        e.broker.place("nr7_swing", "GONE", "LONG", 100, 95, "CNC", 2.0, "2026-11-20 09:00")
        e.tick(datetime(2026, 11, 23, 8, 50))
        self.assertEqual([o["symbol"] for o in e.broker.orders("nr7_swing")], ["A"])

    def test_orb_trades_and_squares_off(self):
        rng = [[100, 100.5, 99.5, 100]] * 15
        after = [[100, 100.4, 99.8, 100.2]] * 5 + [[100.5, 101, 100.4, 100.9]] + [[100.9, 101, 100.8, 100.9]] * 10
        df = pd.concat([bars("2026-11-23 09:15", rng + after),
                        bars("2026-11-23 15:15", [[101, 101.1, 100.9, 101]] * 3)])
        e = self.engine(FakeData(bars={"AAA": df}))
        e.tick(datetime(2026, 11, 23, 15, 20))
        self.assertEqual(len(e.broker.positions()), 0, "MIS must be flat after 15:15")
        self.assertNotEqual(e.broker.s["accounts"]["orb"]["realized"], 0)

    def test_squares_off_on_clock_when_bars_stop_at_1514(self):
        rng = [[100, 100.5, 99.5, 100]] * 15
        after = [[100, 100.4, 99.8, 100.2]] * 5 + [[100.5, 101, 100.4, 100.9]]
        df = bars("2026-11-23 09:15", rng + after + [[100.9, 101, 100.8, 100.9]] * (360 - 21))  # last bar 15:14
        e = self.engine(FakeData(bars={"AAA": df}))
        e.tick(datetime(2026, 11, 23, 15, 17))
        self.assertEqual(len(e.broker.positions()), 1, "still inside the grace window")
        e.tick(datetime(2026, 11, 23, 15, 21))
        self.assertEqual(len(e.broker.positions()), 0, "MIS must be flat by the clock")
        self.assertNotEqual(e.broker.s["accounts"]["orb"]["realized"], 0)

    def test_catch_up_is_idempotent(self):
        df = bars("2026-11-23 09:15", [[100, 101, 99, 100]] * 30)
        e = self.engine(FakeData(bars={"AAA": df}))
        self.assertEqual(e.poll(datetime(2026, 11, 23, 10, 0)), 30)
        self.assertEqual(e.poll(datetime(2026, 11, 23, 10, 1)), 0)

    def test_incomplete_bar_is_not_processed(self):
        df = bars("2026-11-23 09:15", [[100, 101, 99, 100]] * 3)  # 09:15, 09:16, 09:17
        e = self.engine(FakeData(bars={"AAA": df}))
        self.assertEqual(e.poll(datetime(2026, 11, 23, 9, 17, 30)), 2)

    def test_swing_expiry_and_time_stop_count_sessions_with_bars(self):
        e = self.engine(FakeData(rows=[scan_row("A", 9)]))
        e.tick(datetime(2026, 11, 23, 8, 50))
        e.eod(datetime(2026, 11, 23, 15, 50))  # no bars at all: holiday, nothing ages
        self.assertEqual(e.broker.orders("nr7_swing")[0]["sessions_left"], 3)

        for d in (24, 25, 26):
            e.data = FakeData(rows=[scan_row("A", 9)], as_of=f"2026-11-{d - 1}",
                              bars={"A": bars(f"2026-11-{d} 09:15", [[98, 99, 97, 98]] * 5)})
            e.tick(datetime(2026, 11, d, 8, 50))
            e.tick(datetime(2026, 11, d, 15, 50))
        self.assertEqual(e.broker.orders("nr7_swing"), [], "untriggered order expires after 3 sessions")

        e.broker.place("nr7_swing", "B", "LONG", 100, 90, "CNC", 2.0, "2026-11-27 08:50")
        for d in (27, 30):
            e.data = FakeData(as_of=f"x{d}", bars={"B": bars(f"2026-11-{d} 09:15", [[100, 101, 99, 100]] * 5)})
            e.tick(datetime(2026, 11, d, 8, 50))
            e.tick(datetime(2026, 11, d, 15, 50))
        self.assertEqual(e.broker.positions(), [], "max_hold_days=2 time stop")

    def test_weekend_is_idle(self):
        e = self.engine(FakeData(rows=[scan_row("A", 9)]))
        e.tick(datetime(2026, 11, 22, 10, 0))  # Sunday
        self.assertEqual(e.broker.orders(), [])


if __name__ == "__main__":
    unittest.main()
