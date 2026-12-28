"""Offline tests: chart-pattern detection (causal swings) and short simulation.

    .venv/bin/python -m unittest discover -s papertrade/tests -t .
"""

import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from papertrade import research as rs


def fake_panel(path):
    """One stock tracing `path` (closes); highs/lows 0.5% around it."""
    idx = pd.date_range("2025-01-01", periods=len(path), freq="B")
    c = pd.DataFrame({"X": np.asarray(path, float)}, index=idx)
    return SimpleNamespace(idx=idx, syms=["X"], c=c, o=c.shift().fillna(c), h=c * 1.005, l=c * 0.995,
                           in_range=pd.Series(True, index=idx))


def leg(a, b, n):
    return list(np.linspace(a, b, n, endpoint=False))


class PatternTests(unittest.TestCase):
    def fired(self, P, name, k=5):
        fire, stop, target, bull = rs._chart_patterns(P, k)[name]
        days = list(np.flatnonzero(fire["X"].to_numpy()))
        return days, stop["X"].to_numpy(), target["X"].to_numpy(), bull

    def test_double_bottom_fires_once_on_the_neckline_break(self):
        # decline 130 -> 100, rally to 112, back to 100.5, then up through 112
        path = [130.0] * 130 + leg(130, 100, 20) + leg(100, 112, 15) + leg(112, 100.5, 15) + leg(100.5, 125, 25)
        P = fake_panel(path)
        days, stop, target, bull = self.fired(P, "double_bottom")
        self.assertTrue(bull)
        self.assertEqual(len(days), 1)
        s = days[0]
        neck = P.h["X"].iloc[150:181].max()
        self.assertGreater(P.c["X"].iloc[s], neck)
        self.assertLessEqual(P.c["X"].iloc[s - 1], neck)
        self.assertAlmostEqual(stop[s], P.l["X"].iloc[150:181].min())
        self.assertAlmostEqual(target[s], 2 * neck - stop[s])

    def test_no_pattern_in_a_straight_trend(self):
        P = fake_panel(leg(100, 200, 300))
        for name in rs.PATTERN_IDEAS:
            self.assertEqual(self.fired(P, name)[0], [], name)

    def test_double_top_is_a_short_and_profits_when_price_falls(self):
        path = [100.0] * 130 + leg(100, 130, 20) + leg(130, 118, 15) + leg(118, 129.5, 15) + leg(129.5, 100, 25)
        P = fake_panel(path)
        days, stop, target, bull = self.fired(P, "double_top")
        self.assertFalse(bull)
        self.assertEqual(len(days), 1)
        self.assertGreater(stop[days[0]], P.c["X"].iloc[days[0]])  # stop above for a short
        o, h, l, c = (-P.o["X"].to_numpy(), -P.l["X"].to_numpy(), -P.h["X"].to_numpy(), -P.c["X"].to_numpy())
        i = days[0] + 1
        k, px, why = rs._exit("time_10", o, h, l, c, np.ones(len(c)), c, None, i, o[i], -stop[days[0]])
        self.assertGreater(rs._net(-o[i], -px, short=True), 0)


if __name__ == "__main__":
    unittest.main()
