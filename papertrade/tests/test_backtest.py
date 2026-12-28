"""Offline tests for the backtest data source: option model sanity and no look-ahead.

    .venv/bin/python -m unittest discover -s papertrade/tests -t .
"""

import unittest
from datetime import date, datetime, time
from math import exp

import pandas as pd

from papertrade.backtest import BacktestData, bs_price, implied_vol


def fake_data() -> BacktestData:
    d = object.__new__(BacktestData)
    days = pd.bdate_range("2026-11-02", "2026-11-20")
    daily = pd.DataFrame({"o": range(len(days)), "h": 1.0, "l": 1.0, "c": [100.0 + i for i in range(len(days))],
                          "v": 1.0}, index=days)
    d.bench = daily.rename(columns={"c": "Close"})
    d._daily = {"AAA": daily, "NIFTY": daily}
    minutes = pd.date_range("2026-11-19 09:15", periods=375, freq="1min").append(
        pd.date_range("2026-11-20 09:15", periods=375, freq="1min"))
    d.minute = {"NIFTY": pd.DataFrame({"o": 26000.0, "h": 26001.0, "l": 25999.0,
                                       "c": [26000.0 + i * 0.1 for i in range(len(minutes))]}, index=minutes)}
    d.vix = pd.Series([12.0, 99.0], index=pd.to_datetime(["2026-11-18", "2026-11-20"]))
    d.start, d.end, d.lot_size, d.expiry_weekday, d.specs = date(2026, 11, 2), date(2026, 11, 20), 65, 1, {}
    d.fo, d._fo_days, d._iv = {}, [], {}
    return d


class OptionModelTests(unittest.TestCase):
    def test_put_call_parity(self):
        s, k, t, v, r = 26000, 26100, 3 / 365, 0.13, 0.065
        c, p = bs_price(s, k, t, v, "CE", r), bs_price(s, k, t, v, "PE", r)
        self.assertAlmostEqual(c - p, s - k * exp(-r * t), places=6)

    def test_itm_costs_more_and_decays_to_intrinsic(self):
        self.assertGreater(bs_price(26000, 25900, 3 / 365, 0.13, "CE"), bs_price(26000, 26000, 3 / 365, 0.13, "CE"))
        self.assertAlmostEqual(bs_price(26000, 25900, 1e-9, 0.13, "CE"), 100, places=2)

    def test_option_price_uses_previous_session_vix_and_spot_at_t(self):
        d = fake_data()
        c = d.contract("NIFTY", date(2026, 11, 24), 26000, "CE")
        t = datetime(2026, 11, 20, 10, 0)
        buy, src = d.option_price(c["symbol"], t, "buy", 1.0)
        sell, _ = d.option_price(c["symbol"], t, "sell", 1.0)
        self.assertEqual(src, "model_bs")
        self.assertAlmostEqual(buy - sell, 1.0)
        spot = float(d.minute["NIFTY"].loc[t, "c"])
        years = (datetime(2026, 11, 24, 15, 30) - t).total_seconds() / (365 * 86400)
        self.assertAlmostEqual(buy - 0.5, bs_price(spot, 26000, years, 0.12, "CE"), places=6)  # VIX 12, not 99


class NoLookaheadTests(unittest.TestCase):
    def test_daily_and_spot_history_stop_before_the_day(self):
        d = fake_data()
        self.assertEqual(d.daily(["AAA"], 30, date(2026, 11, 20))["AAA"].index[-1], pd.Timestamp("2026-11-19"))
        hist = d.spot_history("NIFTY", 5, date(2026, 11, 20))
        self.assertTrue((hist.index.date < date(2026, 11, 20)).all())

    def test_intraday_falls_back_to_that_days_daily_bar(self):
        d = fake_data()
        out = d.intraday(["NIFTY", "AAA"], date(2026, 11, 20))
        self.assertEqual(len(out["NIFTY"]), 375)
        self.assertEqual(list(out["AAA"].index), [datetime(2026, 11, 20, 9, 15)])
        self.assertEqual(out["AAA"]["c"].iloc[0], d._daily["AAA"].loc["2026-11-20", "c"])

    def test_weekly_expiries_are_tuesdays(self):
        d = fake_data()
        self.assertTrue(all(e.weekday() == 1 for e in d.expiries() if e <= date(2026, 11, 20)))


class RealIVTests(unittest.TestCase):
    """bhav_iv pricing: each contract's IV from its own previous-session NSE close."""

    def setUp(self):
        self.d = d = fake_data()
        prev, exp_ = date(2026, 11, 19), date(2026, 11, 24)
        spot = float(d._daily["NIFTY"].loc["2026-11-19", "c"])
        self.years = (datetime.combine(exp_, time(15, 30)) - datetime.combine(prev, time(15, 30))).days / 365
        self.ce = bs_price(spot, 100, self.years, 0.20, "CE")
        self.pe = bs_price(spot, 110, self.years, 0.30, "PE")  # skew: OTM put at a higher IV
        d.fo = {prev: pd.DataFrame({"expiry": pd.Timestamp(exp_), "strike": [100.0, 110.0, 110.0],
                                    "type": ["CE", "PE", "CE"], "close": [self.ce, self.pe, 1.0],
                                    "volume": [10, 10, 0]})}
        d._fo_days = [prev]
        d.minute["NIFTY"]["c"] = 118.0  # spot at the minute being priced
        self.exp = exp_

    def test_implied_vol_round_trips(self):
        self.assertAlmostEqual(implied_vol(bs_price(26000, 26100, 0.02, 0.17, "CE"), 26000, 26100, 0.02, "CE"),
                               0.17, places=4)
        self.assertIsNone(implied_vol(0.0, 26000, 25000, 0.02, "CE"))  # below intrinsic

    def test_each_contract_keeps_its_own_iv_and_real_expiries(self):
        d = self.d
        self.assertEqual(d.expiries(), [self.exp])
        self.assertAlmostEqual(d._bhav_iv({"expiry": self.exp, "strike": 100.0, "right": "CE"}, date(2026, 11, 20)),
                               0.20, places=4)
        self.assertAlmostEqual(d._bhav_iv({"expiry": self.exp, "strike": 110.0, "right": "PE"}, date(2026, 11, 20)),
                               0.30, places=4)
        # 110 CE never traded: falls back to the nearest-to-spot traded call of that expiry (100 CE)
        self.assertAlmostEqual(d._bhav_iv({"expiry": self.exp, "strike": 110.0, "right": "CE"}, date(2026, 11, 20)),
                               0.20, places=4)

    def test_price_uses_spot_at_t_with_previous_close_iv(self):
        d = self.d
        d.contract("NIFTY", self.exp, 110, "PE")
        t = datetime(2026, 11, 20, 10, 0)
        px, src = d.option_price("NIFTY26112411" + "0PE", t, "buy", 1.0)
        years = (datetime.combine(self.exp, time(15, 30)) - t).total_seconds() / (365 * 86400)
        self.assertEqual(src, "model_bhav_iv")
        self.assertAlmostEqual(px, bs_price(118.0, 110, years, 0.30, "PE") + 0.5, places=4)


if __name__ == "__main__":
    unittest.main()
