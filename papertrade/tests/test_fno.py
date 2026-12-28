"""Offline tests: the real-price weekly option backtest and index timing rules.

    .venv/bin/python -m unittest discover -s papertrade/tests -t .
"""

import unittest
from datetime import date

import pandas as pd

from papertrade import fno_research as fr


def chain(expiry, rows):
    return pd.DataFrame([{"expiry": pd.Timestamp(expiry), "strike": k, "type": t, "close": p, "settle": p,
                          "volume": 100, "oi": 1} for k, t, p in rows])


class RealOptionTests(unittest.TestCase):
    def setUp(self):
        idx = pd.to_datetime(["2026-11-03", "2026-11-04", "2026-11-10"])
        self.df = pd.DataFrame({"c": [26000.0, 26100.0, 26150.0], "vix": [12.0, 12.0, 12.0]}, index=idx)
        e1, e2 = "2026-11-03", "2026-11-10"
        self.fo = {date(2026, 11, 3): pd.concat([chain(e1, [(26000, "CE", 1.0)]),
                                                  chain(e2, [(26000, "CE", 120.0), (26000, "PE", 110.0)])]),
                   date(2026, 11, 4): chain(e2, [(26000, "CE", 190.0), (26000, "PE", 60.0)]),
                   date(2026, 11, 10): chain(e2, [(26000, "CE", 150.0), (26000, "PE", 0.05)])}

    def test_straddle_settles_at_the_expiry_close(self):
        w = fr.real_option_weeks(self.df, self.fo, "short_straddle")
        self.assertEqual(len(w), 1)
        self.assertEqual(w.credit_pts[0], 230.0)
        self.assertEqual(w.reason[0], "EXPIRY")
        # sold 230, settles at intrinsic 150 (26150 - 26000): +80 before 2 pts slippage and fees
        self.assertLess(w.net_pts[0], 78.0)
        self.assertGreater(w.net_pts[0], 70.0)

    def test_stop_uses_the_real_close_marks(self):
        w = fr.real_option_weeks(self.df, self.fo, "short_straddle", stop_mult=0.05)
        self.assertEqual(w.reason[0], "STOP")  # 190 + 60 = 250 to close vs 230 credit: > 5 % of credit


class TimingTests(unittest.TestCase):
    def test_turn_of_month_holds_last_two_and_first_two_closes(self):
        idx = pd.bdate_range("2026-01-01", "2026-02-27")  # whole months: a partial edge month would look like a turn
        df = pd.DataFrame({"c": range(len(idx)), "vix": 12.0}, index=idx, dtype=float)
        tom = fr.timing_rules(df)["turn_of_month"]
        held = [d.strftime("%m-%d") for d in tom[tom].index if "01-20" < d.strftime("%m-%d") < "02-20"]
        self.assertEqual(held, ["01-29", "01-30", "02-02", "02-03"])


if __name__ == "__main__":
    unittest.main()
