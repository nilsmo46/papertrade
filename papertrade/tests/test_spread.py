"""Offline test: swing debit spread (OptionSpreadSwing).

    .venv/bin/python -m unittest papertrade.tests.test_spread
"""

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from papertrade.broker import Broker, empty_state
from papertrade.engine import Engine
from papertrade.strategies import OptionSpreadSwing
from papertrade.tests.test_papertrade import CFG

P = {"capital": 200000, "ema_fast": 20, "ema_slow": 50, "itm": 1000, "otm": 100, "lots": 1, "min_days": 10,
     "roll_days": 5, "spread_itm": 6.0, "spread_otm": 3.0}


class FakeSpreadData:
    """Rising or falling NIFTY history; premium = intrinsic + 50."""
    options_ready = True

    def __init__(self, up=True):
        self.up, self.spot = up, 26000.0

    def daily(self, symbols, days, before):
        idx = pd.date_range(end=pd.Timestamp(before) - pd.Timedelta(days=1), periods=120, freq="B")
        c = [25000 + (i if self.up else -i) * 10 for i in range(120)]
        return {"NIFTY": pd.DataFrame({"o": c, "h": c, "l": c, "c": c, "v": 0}, index=idx)}

    def expiries(self, name):
        return [date(2026, 12, 1), date(2026, 12, 29), date(2027, 1, 5), date(2027, 1, 26)]

    def contract(self, name, expiry, strike, right):
        return {"symbol": f"N{expiry:%y%m%d}{int(strike)}{right}", "lot_size": 65, "expiry": str(expiry),
                "strike": float(strike), "right": right}

    def watchlist(self, name):
        return []

    def option_close(self, symbol, day):
        k, right = float(symbol[7:-2]), symbol[-2:]
        return max(self.spot - k if right == "CE" else k - self.spot, 0) + 50


def close(spot, d):
    idx = pd.DatetimeIndex([pd.Timestamp(d)])
    return {"NIFTY": pd.DataFrame({"o": spot, "h": spot, "l": spot, "c": spot, "v": 0}, index=idx)}


class SpreadTests(unittest.TestCase):
    def setUp(self):
        self.b = Broker(empty_state(["sp"], 200000), CFG)
        self.s = OptionSpreadSwing("sp", P)
        self.s.data = self.data = FakeSpreadData()

    def test_opens_bull_call_spread_on_monthly(self):
        self.s.on_close(close(26030, "2026-11-27"), self.b, "2026-11-27 15:45")
        legs = sorted(self.b.positions("sp"), key=lambda p: -p["sign"])
        self.assertEqual([(p["symbol"], p["sign"], p["product"]) for p in legs],
                         [("N26122925100CE", 1, "NRML"), ("N26122926100CE", -1, "NRML")])

    def test_flip_closes_both_and_opens_puts(self):
        self.s.on_close(close(26030, "2026-11-27"), self.b, "2026-11-27 15:45")
        self.data.up, self.data.spot = False, 25500.0
        self.s.on_close(close(25500, "2026-11-30"), self.b, "2026-11-30 15:45")
        self.assertEqual({p["symbol"][-2:] for p in self.b.positions("sp")}, {"PE"})
        self.assertEqual(len(self.b.positions("sp")), 2)

    def test_short_leg_pnl_sign(self):
        self.s.on_close(close(26030, "2026-11-27"), self.b, "2026-11-27 15:45")
        short = next(p for p in self.b.positions("sp") if p["sign"] < 0)
        t = self.b.close(short, short["entry"] - 10, "2026-11-30 15:45", "X", slippage=False)
        self.assertAlmostEqual(t["gross_pnl"], 10 * 65)

    def test_engine_marks_legs_intraday(self):
        e = Engine(CFG, self.data, state_path=Path(tempfile.mkdtemp()) / "state.json")
        e.broker = self.b
        e._roll_day(datetime(2026, 11, 30, 10, 0))
        self.s.on_close(close(26030, "2026-11-27"), self.b, "2026-11-27 15:45")
        self.data.spot = 26300.0
        e.mark_swing_options(datetime(2026, 11, 30, 10, 0))
        self.assertEqual(self.b.s["marks"]["N26122925100CE"], 1250.0)
        self.data.spot = 26500.0  # within MARK_EVERY_MIN: no refetch
        e.mark_swing_options(datetime(2026, 11, 30, 10, 5))
        self.assertEqual(self.b.s["marks"]["N26122925100CE"], 1250.0)
        e.mark_swing_options(datetime(2026, 11, 30, 10, 10))
        self.assertEqual(self.b.s["marks"]["N26122925100CE"], 1450.0)

    def test_rolls_near_expiry(self):
        self.s.on_close(close(26030, "2026-11-27"), self.b, "2026-11-27 15:45")
        self.s.on_close(close(26030, "2026-12-24"), self.b, "2026-12-24 15:45")
        self.assertEqual({p["meta"]["expiry"] for p in self.b.positions("sp")}, {"2027-01-26"})


if __name__ == "__main__":
    unittest.main()
