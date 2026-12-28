"""Offline tests: spot signals, swing-position, narrow-day ORB, options buyer.

    .venv/bin/python -m unittest discover papertrade/tests
"""

import unittest
from datetime import date, datetime, time

import pandas as pd

from papertrade.broker import Broker, empty_state
from papertrade.charges import round_trip
from papertrade.signals import Bucketer, Nr7TrendSignal, OrbSignal
from papertrade.strategies import OpeningRangeBreakout, OptionsBuyer, SwingPosition
from papertrade.tests.test_papertrade import CFG, scan_row


def daily(rows):
    """rows: (h, l, c, v) per session, ending 2026-11-20."""
    idx = pd.date_range(end="2026-11-20", periods=len(rows), freq="B")
    return pd.DataFrame([{"o": c, "h": h, "l": l, "c": c, "v": v} for h, l, c, v in rows], index=idx)


OPT_P = {"signal": "orb", "capital": 200000, "range_minutes": 15, "min_range_pct": 0.1, "max_range_pct": 2.0,
         "stop": "mid", "target_r": 2.0, "max_trades": 1, "last_entry": "14:30", "risk_per_trade_pct": 1.0,
         "max_daily_loss_pct": 2.0, "max_lots": 2, "max_premium_pct": 40, "premium_stop_pct": 35,
         "strike_offset": 0, "delta": 0.5, "spread_points": 1.0}


class FakeOptions:
    """Premium = 100 + 0.5 x (spot - 26000) for CE, mirrored for PE."""

    def __init__(self, ready=True):
        self.options_ready, self.spot = ready, 26000.0

    def expiries(self, name):
        return [date(2026, 11, 24), date(2026, 12, 1)]

    def contract(self, name, expiry, strike, right):
        return {"symbol": f"NIFTY{expiry:%y%b}{int(strike)}{right}".upper(), "lot_size": 65,
                "expiry": str(expiry), "strike": strike, "right": right}

    def option_price(self, symbol, t, side, spread):
        mid = 100 + 0.5 * (self.spot - 26000) * (1 if symbol.endswith("CE") else -1)
        return (mid + spread / 2 if side == "buy" else mid - spread / 2), "fake"


def bar(o, h, l, c):
    return {"o": o, "h": h, "l": l, "c": c}


class SignalTests(unittest.TestCase):
    def test_bucketer_builds_session_anchored_bars(self):
        b, out = Bucketer(5, 1), []
        for i, t in enumerate(pd.date_range("2026-11-23 09:15", periods=10, freq="1min")):
            out += b.add(t.to_pydatetime(), bar(100 + i, 101 + i, 99 + i, 100 + i))
        self.assertEqual([x["t"].strftime("%H:%M") for x in out], ["09:15", "09:20"])
        self.assertEqual((out[0]["o"], out[0]["h"], out[0]["l"], out[0]["c"]), (100, 105, 99, 104))

    def test_orb_signal_once_with_mid_stop(self):
        sig, mem = OrbSignal(OPT_P), {}
        for t in pd.date_range("2026-11-23 09:15", periods=15, freq="1min"):
            sig.on_bar(t.to_pydatetime(), bar(26000, 26050, 25950, 26000), mem)
        self.assertIsNone(sig.on_bar(datetime(2026, 11, 23, 9, 30), bar(26000, 26040, 25990, 26030), mem))
        s = sig.on_bar(datetime(2026, 11, 23, 9, 31), bar(26040, 26070, 26040, 26060), mem)
        self.assertEqual((s["side"], s["stop"], s["target"]), ("LONG", 26000, 26180))
        self.assertIsNone(sig.on_bar(datetime(2026, 11, 23, 9, 32), bar(26060, 26100, 26060, 26090), mem))

    def test_nr7_trend_needs_bias_and_breaks_narrow_bar(self):
        sig, px = Nr7TrendSignal({"last_entry": "14:30", "target_r": 2.0, "min_stop_pct": 0.0}), 26000.0
        for t in pd.date_range("2026-11-19 09:15", "2026-11-20 15:29", freq="1min"):
            if time(9, 15) <= t.time() <= time(15, 29):
                px += 0.05
                sig.on_bar(t.to_pydatetime(), bar(px, px + 1, px - 1, px), {}, allow_entry=False)
        self.assertEqual(sig.bias(), "LONG")
        mem = {}
        for t in pd.date_range("2026-11-23 09:15", periods=35, freq="1min"):
            px += 0.05
            w = 0.25 if t.time() >= time(9, 45) else 1.0  # the 09:45 bucket is the narrowest of 7
            self.assertIsNone(sig.on_bar(t.to_pydatetime(), bar(px, px + w, px - w, px), mem))
        s = sig.on_bar(datetime(2026, 11, 23, 9, 50), bar(px, px + 3, px, px + 2), mem)
        self.assertEqual(s["side"], "LONG")
        self.assertLess(s["stop"], px)

    def test_nr7_trend_silent_without_bias(self):
        sig, mem = Nr7TrendSignal({"last_entry": "14:30", "target_r": 2.0}), {}
        for t in pd.date_range("2026-11-23 09:15", periods=60, freq="1min"):
            self.assertIsNone(sig.on_bar(t.to_pydatetime(), bar(100, 101, 99, 100), mem))


class SwingPositionTests(unittest.TestCase):
    def test_confirms_on_close_with_volume_then_trails_out(self):
        b = Broker(empty_state([], 1_000_000), CFG)
        sp = SwingPosition("pos", {"pattern": "NR7", "min_score": 7, "max_new_per_day": 3, "entry_window_days": 3,
                                   "volume_multiple": 1.5, "trail_atr": 3.0, "hard_stop_atr": 1.0})
        sp.on_scan([scan_row("A", buy=100, stop=95) | {"ATR_pct": 2.0, "Price": 99}], b, "2026-11-23 08:45")
        b.on_bar("A", "2026-11-23 10:00", 99, 110, 98, 101)  # intraday touch: on_close orders ignore it
        self.assertEqual(b.positions(), [])
        base = [(100, 96, 98, 1000)] * 25
        sp.on_close({"A": daily(base + [(102, 98, 101, 1200)])}, b, "2026-11-23 15:45")  # volume too low
        self.assertEqual(b.positions(), [])
        sp.on_close({"A": daily(base + [(102, 98, 101, 2000)])}, b, "2026-11-24 15:45")
        (pos,) = b.positions()
        self.assertEqual((pos["entry"], pos["target"]), (101, None))
        hard = pos["stop"]
        up = base + [(102, 98, 101, 2000), (121, 118, 120, 1000)]
        sp.on_close({"A": daily(up)}, b, "2026-11-25 15:45")
        self.assertGreater(pos["stop"], hard, "hard stop ratchets up behind the trail")
        trades = []
        b.ledger = type("L", (), {"append": lambda self, kind, rec: trades.append((kind, rec))})()
        sp.on_close({"A": daily(up + [(101, 97, 98, 1000)])}, b, "2026-11-26 15:45")  # trail ~100.5, stop 95
        self.assertEqual(b.positions(), [])
        self.assertEqual([r["reason"] for k, r in trades if k == "trades"], ["TRAIL"])


class NarrowOrbTests(unittest.TestCase):
    def test_only_nr7_or_inside_stocks_are_traded(self):
        class D:
            def daily(self, syms, days, before):
                return {"NARROW": daily([(110, 90, 100, 1)] * 6 + [(101, 99, 100, 1)]),
                        "WIDE": daily([(101, 99, 100, 1)] * 6 + [(110, 90, 100, 1)])}

        orb, mem = OpeningRangeBreakout("o", {"range_minutes": 15, "last_entry": "14:30", "min_range_pct": 0.1,
                                              "max_range_pct": 5, "target_r": 2, "require_narrow_day": True},
                                        ["NARROW", "WIDE"]), {}
        orb.prepare(D(), date(2026, 11, 23), mem)
        self.assertEqual(mem["_narrow"], ["NARROW"])
        b = Broker(empty_state(["o"], 1_000_000), CFG)
        for sym in ("NARROW", "WIDE"):
            for t in pd.date_range("2026-11-23 09:15", periods=16, freq="1min"):
                orb.on_bar(sym, t.to_pydatetime(), bar(100, 101, 99, 100), b, mem)
        self.assertEqual({o["symbol"] for o in b.orders()}, {"NARROW"})


class OptionsBuyerTests(unittest.TestCase):
    def setup(self, ready=True):
        b = Broker(empty_state([], 1_000_000), CFG)
        ob = OptionsBuyer("opt", OPT_P)
        ob.data = FakeOptions(ready)
        b.ensure_account("opt", OPT_P["capital"])
        mem = {}
        for t in pd.date_range("2026-11-23 09:15", periods=15, freq="1min"):
            self.feed(ob, b, mem, t.to_pydatetime(), 26000, 26050, 25950, 26000)
        return b, ob, mem

    def feed(self, ob, b, mem, t, o, h, l, c):
        ob.data.spot = c
        ob.on_bar("NIFTY", t, bar(o, h, l, c), b, mem)

    def test_buys_atm_ce_in_lots_and_exits_on_spot_stop(self):
        b, ob, mem = self.setup()
        self.feed(ob, b, mem, datetime(2026, 11, 23, 9, 31), 26040, 26070, 26040, 26060)
        (pos,) = b.positions("opt")
        self.assertTrue(pos["symbol"].endswith("26050CE"))
        self.assertEqual(pos["meta"]["expiry"], "2026-11-24")
        self.assertEqual(pos["entry"], 130.5)  # 100 + 0.5*60 + half spread
        self.assertEqual(pos["qty"], 65)  # Rs 2000 risk / (0.5*60 pts * 65) -> 1 lot
        self.assertEqual(b.s["accounts"]["opt"]["capital"], 200000)
        self.feed(ob, b, mem, datetime(2026, 11, 23, 9, 40), 26010, 26010, 25990, 25995)
        self.assertEqual(b.positions("opt"), [])
        self.assertLess(b.s["accounts"]["opt"]["realized"], 0)

    def test_squares_off_at_1515(self):
        b, ob, mem = self.setup()
        self.feed(ob, b, mem, datetime(2026, 11, 23, 9, 31), 26040, 26070, 26040, 26060)
        self.feed(ob, b, mem, datetime(2026, 11, 23, 15, 15), 26080, 26090, 26070, 26080)
        self.assertEqual(b.positions("opt"), [])

    def test_skips_expiry_day_contract(self):
        b, ob, mem = self.setup()
        self.assertEqual(ob._expiry(date(2026, 11, 24)), date(2026, 12, 1))

    def test_stays_flat_without_kite(self):
        b, ob, mem = self.setup(ready=False)
        self.feed(ob, b, mem, datetime(2026, 11, 23, 9, 31), 26040, 26070, 26040, 26060)
        self.assertEqual(b.positions("opt"), [])

    def test_engine_gives_options_their_own_capital(self):
        import tempfile
        from pathlib import Path

        from papertrade.core import DEFAULT_CONFIG, _deep_merge
        from papertrade.engine import Engine
        from papertrade.tests.test_papertrade import FakeData

        cfg = _deep_merge(DEFAULT_CONFIG, {"strategies": {"opt": {"type": "options_buyer", **OPT_P}}})
        e = Engine(cfg, FakeData(), state_path=Path(tempfile.mkdtemp()) / "s.json")
        self.assertEqual(e.state["accounts"]["opt"]["capital"], 200000)

    def test_option_charges(self):
        self.assertAlmostEqual(round_trip("OPT", 10_000, 11_000), 67.21, delta=0.05)


if __name__ == "__main__":
    unittest.main()
