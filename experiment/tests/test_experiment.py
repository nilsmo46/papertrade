"""Focused tests for the experiment harness. stdlib unittest only (no pytest here).

    .venv/bin/python -m unittest discover -s experiment/tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experiment import report as rpt  # noqa: E402
from experiment.cli import _record_signals, _follow  # noqa: E402
from experiment.core import LOOKAHEAD_FIELDS, Ledger, load_config, run_id, signal_id  # noqa: E402
from experiment.simulate import horizon_observations, simulate_trade  # noqa: E402
from gemini_nr7_batched_volume import _confirm_breakout, _future_window  # noqa: E402

CFG = load_config()
CFG["entry"]["window_days"] = 3
CFG["exit"]["max_holding_days"] = 20


def bars(rows, start="2026-01-05"):
    idx = pd.bdate_range(start, periods=len(rows))
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx)


def flat(n, price, start="2026-01-05", vol=1_000_000):
    return [[price, price, price, price, vol] for _ in range(n)]


def make_signal(**over):
    s = {
        "signal_id": "sig_test", "stock": "TEST", "ticker": "TEST.NS", "pattern": "NR7",
        "direction": "LONG", "signal_date": "2026-02-02", "signal_close": 100.0,
        "entry_trigger": 110.0, "stop": 95.0, "score": 10, "scanner_version": "v0",
        "liquidity_cr": 50.0, "market_regime": "BULL", "market_aligned": "Yes", "label": None,
    }
    s.update(over)
    return s


class TestLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_read_roundtrip(self):
        led = Ledger("live", self.root)
        led.append("signals", [{"signal_id": "a", "x": 1}, {"signal_id": "b", "x": 2}])
        led.append("signals", {"signal_id": "c", "x": 3})
        recs = led.read("signals")
        self.assertEqual([r["signal_id"] for r in recs], ["a", "b", "c"])
        self.assertTrue(all(r["dataset"] == "live" and r["schema_version"] == 1 for r in recs))

    def test_recovers_from_truncated_final_line(self):
        led = Ledger("live", self.root)
        led.append("signals", [{"signal_id": "a"}, {"signal_id": "b"}])
        with open(led.path("signals"), "a") as fh:
            fh.write('{"signal_id": "c", "trunc')  # simulated crash mid-write
        self.assertEqual([r["signal_id"] for r in led.read("signals")], ["a", "b"])
        led.append("signals", {"signal_id": "d"})  # still writable afterwards
        self.assertIn("d", led.index("signals", "signal_id"))

    def test_nan_is_written_as_null(self):
        led = Ledger("live", self.root)
        led.append("signals", {"signal_id": "a", "rr": float("nan")})
        self.assertIsNone(json.loads(led.path("signals").read_text().strip())["rr"])

    def test_index_keeps_latest_record(self):
        led = Ledger("live", self.root)
        led.append("trades", [{"signal_id": "a", "outcome": "OPEN"}, {"signal_id": "a", "outcome": "TARGET"}])
        self.assertEqual(led.index("trades", "signal_id")["a"]["outcome"], "TARGET")
        self.assertEqual(len(led.read("trades")), 2)  # history preserved, never overwritten

    def test_live_and_backtest_are_separate_stores(self):
        Ledger("live", self.root).append("signals", {"signal_id": "L"})
        Ledger("backtest", self.root).append("signals", {"signal_id": "B"})
        self.assertEqual([r["signal_id"] for r in Ledger("live", self.root).read("signals")], ["L"])
        self.assertEqual([r["signal_id"] for r in Ledger("backtest", self.root).read("signals")], ["B"])
        with self.assertRaises(ValueError):
            Ledger("paper", self.root)


class TestIdempotency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.led = Ledger("live", Path(self.tmp.name))
        self.row = {
            "Stock": "TEST", "Signal_Date": "2026-02-02", "Pattern": "NR7", "Trend": "BULLISH",
            "Score": 10, "Price": 100.0, "BUY_ABOVE": 110.0, "SELL_BELOW": 95.0,
            "StopLoss_Long": 95.0, "StopLoss_Short": 110.0, "Liquidity_Cr": 50.0,
            "ATR_pct": 2.5, "Market_Aligned": "Yes",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_rerunning_same_day_records_no_duplicate_signals(self):
        args = ("run1", {}, {"nifty_bullish": True, "close": 100.0}, CFG, "v0", None)
        self.assertEqual(_record_signals(self.led, [dict(self.row)], *args)[1], 1)
        self.assertEqual(_record_signals(self.led, [dict(self.row)], *args)[1], 0)
        self.assertEqual(len(self.led.read("signals")), 1)

    def test_ids_are_deterministic_and_scoped(self):
        a = signal_id("live", "2026-02-02", "TEST", "NR7", "BULLISH")
        self.assertEqual(a, signal_id("live", "2026-02-02", "TEST", "NR7", "BULLISH"))
        self.assertNotEqual(a, signal_id("backtest", "2026-02-02", "TEST", "NR7", "BULLISH"))
        self.assertNotEqual(a, signal_id("live", "2026-02-02", "TEST", "INSIDE_CANDLE", "BULLISH"))
        self.assertNotEqual(run_id("live", "2026-02-02", "v1", "c"), run_id("live", "2026-02-02", "v2", "c"))

    def test_below_min_score_is_not_recorded(self):
        row = dict(self.row, Score=3)
        self.assertEqual(_record_signals(self.led, [row], "run1", {}, None, CFG, "v0", None)[1], 0)


class TestHorizons(unittest.TestCase):
    """T+1 / T+3 / T+5 / T+10 / T+20 accounting."""

    def setUp(self):
        # signal bar at index 0 (close 100), then closes 101, 102, ... 121
        rows = [[100, 100, 100, 100, 1e6]]
        rows += [[100 + i, 100 + i, 100 + i, 100 + i, 1e6] for i in range(1, 22)]
        self.df = bars(rows)
        self.sig_date = self.df.index[0].strftime("%Y-%m-%d")
        self.bench = bars(flat(len(rows), 200))

    def test_all_five_horizons_measured_from_signal_close(self):
        obs = horizon_observations(make_signal(signal_date=self.sig_date), self.df, self.bench, [1, 3, 5, 10, 20])
        self.assertEqual([o["horizon"] for o in obs], [1, 3, 5, 10, 20])
        self.assertEqual([o["return_pct"] for o in obs], [1.0, 3.0, 5.0, 10.0, 20.0])
        self.assertEqual(obs[2]["obs_date"], self.df.index[5].strftime("%Y-%m-%d"))
        self.assertTrue(all(o["condition_held"] for o in obs))

    def test_short_direction_flips_the_sign(self):
        obs = horizon_observations(
            make_signal(signal_date=self.sig_date, direction="SHORT"), self.df, self.bench, [1, 5])
        self.assertEqual([o["return_dir_pct"] for o in obs], [-1.0, -5.0])
        self.assertFalse(any(o["condition_held"] for o in obs))
        self.assertEqual(obs[1]["mae_pct_from_signal"], 5.0)  # adverse = the up-move

    def test_unobserved_horizons_are_omitted_not_guessed(self):
        short_df = self.df.iloc[:5]  # only 4 forward bars exist
        obs = horizon_observations(make_signal(signal_date=self.sig_date), short_df, self.bench, [1, 3, 5, 10, 20])
        self.assertEqual([o["horizon"] for o in obs], [1, 3])

    def test_benchmark_relative_return(self):
        bench = bars([[200, 200, 200, 200, 1e6]] + [[200 + i, 200 + i, 200 + i, 200 + i, 1e6] for i in range(1, 22)])
        obs = horizon_observations(make_signal(signal_date=self.sig_date), self.df, bench, [10])
        self.assertEqual(obs[0]["return_pct"], 10.0)
        self.assertEqual(obs[0]["benchmark_return_pct"], 5.0)
        self.assertEqual(obs[0]["relative_return_dir_pct"], 5.0)


class TestBullBearOutcomes(unittest.TestCase):
    """Bull case = target first, bear case = stop first, plus the actual outcome."""

    def _df(self, forward):
        return bars([[100, 100, 100, 100, 1e6]] + forward)

    def _sig(self, df, **kw):
        return make_signal(signal_date=df.index[0].strftime("%Y-%m-%d"), **kw)

    def test_target_reached_first_is_the_bull_case(self):
        df = self._df([[108, 112, 107, 111, 1e6], [140, 141, 139, 140, 1e6]] + flat(20, 140))
        t = simulate_trade(self._sig(df), df, CFG)
        self.assertEqual(t["outcome"], "TARGET")
        self.assertTrue(t["target_hit_first"])
        self.assertTrue(t["bull_case_hit"])
        self.assertFalse(t["bear_case_hit"])
        self.assertEqual(t["entry_price"], 110.0)
        self.assertEqual(t["target"], 140.0)
        self.assertEqual(t["r_multiple"], 2.0)
        self.assertEqual(t["holding_days"], 1)

    def test_stop_reached_first_is_the_bear_case(self):
        df = self._df([[108, 112, 107, 111, 1e6], [100, 101, 90, 92, 1e6]] + flat(20, 92))
        t = simulate_trade(self._sig(df), df, CFG)
        self.assertEqual(t["outcome"], "STOP")
        self.assertFalse(t["target_hit_first"])
        self.assertTrue(t["bear_case_hit"])
        self.assertEqual(t["exit_price"], 95.0)
        self.assertEqual(t["r_multiple"], -1.0)

    def test_same_bar_target_and_stop_resolves_conservatively(self):
        df = self._df([[108, 112, 107, 111, 1e6], [110, 141, 90, 100, 1e6]] + flat(20, 100))
        stop_first = simulate_trade(self._sig(df), df, CFG)
        self.assertEqual(stop_first["outcome"], "STOP")
        cfg = json.loads(json.dumps(CFG))
        cfg["exit"]["same_bar_resolution"] = "target_first"
        self.assertEqual(simulate_trade(self._sig(df), df, cfg)["outcome"], "TARGET")

    def test_time_stop_when_neither_level_is_touched(self):
        df = self._df([[108, 112, 107, 111, 1e6]] + flat(25, 111))
        t = simulate_trade(self._sig(df), df, CFG)
        self.assertEqual(t["outcome"], "TIME_STOP")
        self.assertEqual(t["holding_days"], CFG["exit"]["max_holding_days"] - 1)

    def test_untriggered_signal_never_becomes_a_trade(self):
        df = self._df(flat(10, 101))
        t = simulate_trade(self._sig(df), df, CFG)
        self.assertEqual(t["outcome"], "NOT_TRIGGERED")
        self.assertEqual(t["net_pnl"], 0.0)
        self.assertIsNone(t["entry_price"])

    def test_entry_window_expires(self):
        late = [[100, 101, 99, 100, 1e6]] * 3 + [[108, 120, 107, 119, 1e6]] + flat(10, 119)
        t = simulate_trade(self._sig(self._df(late)), self._df(late), CFG)
        self.assertEqual(t["outcome"], "NOT_TRIGGERED")  # breakout on day 4, window is 3

    def test_open_while_forward_data_is_incomplete(self):
        df = self._df([[108, 112, 107, 111, 1e6], [111, 112, 110, 111, 1e6]])
        self.assertEqual(simulate_trade(self._sig(df), df, CFG)["outcome"], "OPEN")
        self.assertEqual(simulate_trade(self._sig(self._df([])), self._df([]), CFG)["outcome"], "OPEN")

    def test_short_side_mirrors_long_side(self):
        df = self._df([[92, 93, 88, 89, 1e6], [70, 71, 69, 70, 1e6]] + flat(20, 70))
        sig = self._sig(df, direction="SHORT", entry_trigger=90.0, stop=100.0)
        t = simulate_trade(sig, df, CFG)
        self.assertEqual(t["entry_price"], 90.0)  # min(trigger, open) -> gap down capped at trigger
        self.assertEqual(t["target"], 90.0 - 2 * 10.0)
        self.assertEqual(t["outcome"], "TARGET")
        self.assertEqual(t["r_multiple"], 2.0)

    def test_gap_through_trigger_fills_at_the_open(self):
        df = self._df([[125, 130, 124, 129, 1e6]] + flat(25, 129))
        t = simulate_trade(self._sig(df), df, CFG)
        self.assertEqual(t["entry_price"], 125.0)  # not the 110 trigger
        self.assertEqual(t["risk_per_share"], 30.0)


class TestPnL(unittest.TestCase):
    def test_pnl_costs_and_excursions(self):
        df = bars([[100, 100, 100, 100, 1e6], [108, 112, 107, 111, 1e6],
                   [140, 141, 139, 140, 1e6]] + flat(20, 140))
        t = simulate_trade(make_signal(signal_date=df.index[0].strftime("%Y-%m-%d")), df, CFG)
        qty = 100000 / 110.0
        self.assertAlmostEqual(t["gross_pnl"], (140 - 110) * qty, places=1)
        self.assertAlmostEqual(t["costs"], (110 + 140) * qty * 8 / 10000.0, places=1)
        self.assertAlmostEqual(t["net_pnl"], t["gross_pnl"] - t["costs"], places=1)
        self.assertAlmostEqual(t["net_return_pct"], t["net_pnl"] / 100000 * 100, places=3)
        self.assertAlmostEqual(t["mfe_r"], (141 - 110) / 15.0, places=3)
        self.assertAlmostEqual(t["mae_r"], (110 - 107) / 15.0, places=3)

    def test_costs_scale_with_configured_bps(self):
        df = bars([[100, 100, 100, 100, 1e6], [108, 112, 107, 111, 1e6],
                   [140, 141, 139, 140, 1e6]] + flat(20, 140))
        sig = make_signal(signal_date=df.index[0].strftime("%Y-%m-%d"))
        cheap = json.loads(json.dumps(CFG))
        cheap["costs"] = {"fee_bps_per_side": 0.0, "slippage_bps_per_side": 0.0}
        free = simulate_trade(sig, df, cheap)
        self.assertEqual(free["costs"], 0.0)
        self.assertGreater(free["net_pnl"], simulate_trade(sig, df, CFG)["net_pnl"])
        self.assertEqual(free["net_pnl"], free["gross_pnl"])

    def test_report_metrics(self):
        trades = [
            {"signal_id": "a", "stock": "A", "pattern": "NR7", "direction": "LONG", "outcome": "TARGET",
             "net_return_pct": 2.0, "net_pnl": 2000.0, "gross_pnl": 2100.0, "costs": 100.0, "r_multiple": 2.0,
             "holding_days": 4, "mfe_r": 2.1, "mae_r": 0.3, "bull_case_hit": True, "bear_case_hit": False,
             "entry_date": "2026-02-03", "exit_date": "2026-02-09"},
            {"signal_id": "b", "stock": "B", "pattern": "NR7", "direction": "LONG", "outcome": "STOP",
             "net_return_pct": -1.0, "net_pnl": -1000.0, "gross_pnl": -900.0, "costs": 100.0, "r_multiple": -1.0,
             "holding_days": 2, "mfe_r": 0.4, "mae_r": 1.0, "bull_case_hit": False, "bear_case_hit": True,
             "entry_date": "2026-02-05", "exit_date": "2026-02-11"},
        ]
        signals = [make_signal(signal_id="a", stock="A"), make_signal(signal_id="b", stock="B")]
        r = rpt.build_report(signals, trades, [], {"A": "Metals", "B": "Metals"}, {"dataset": "backtest"})
        o = r["overall"]
        self.assertEqual(o["n"], 2)
        self.assertEqual(o["win_rate"], 0.5)
        self.assertEqual(o["expectancy_pct"], 0.5)
        self.assertEqual(o["profit_factor"], 2.0)
        self.assertEqual(o["cumulative_net_pnl"], 1000.0)
        self.assertEqual(o["max_drawdown"], -1000.0)
        self.assertEqual(o["target_hit_rate"], 0.5)
        self.assertEqual(o["stop_hit_rate"], 0.5)
        self.assertEqual(o["avg_holding_days"], 3.0)
        self.assertEqual(r["diagnostics"]["sector_concentration"]["herfindahl_index"], 1.0)
        self.assertEqual(r["diagnostics"]["overlapping_trades"]["max_concurrent_trades"], 2)
        self.assertFalse(r["diagnostics"]["statistical_significance"]["adequate_sample"])


class TestLookAheadPrevention(unittest.TestCase):
    def test_truncated_frame_exposes_no_future_bars_to_the_scanner(self):
        df = bars(flat(70, 100))
        as_of = df.index[40]
        truncated = df[df.index <= as_of]
        self.assertTrue(_future_window(truncated, as_of).empty)
        self.assertFalse(_confirm_breakout(truncated, as_of, 101, 99, True))
        self.assertEqual(truncated.index[-1], as_of)

    def test_outcome_logic_ignores_the_scanner_forward_columns(self):
        df = bars([[100, 100, 100, 100, 1e6], [108, 112, 107, 111, 1e6],
                   [140, 141, 139, 140, 1e6]] + flat(20, 140))
        sig_date = df.index[0].strftime("%Y-%m-%d")
        poisoned = make_signal(signal_date=sig_date)
        poisoned["scanner_row"] = {f: 999 for f in LOOKAHEAD_FIELDS}
        clean = make_signal(signal_date=sig_date)
        self.assertEqual(simulate_trade(poisoned, df, CFG), simulate_trade(clean, df, CFG))
        self.assertEqual(horizon_observations(poisoned, df, None, [1, 3]),
                         horizon_observations(clean, df, None, [1, 3]))

    def test_pre_signal_breakout_does_not_trigger_entry(self):
        pre = [[100, 150, 99, 100, 1e6]] * 5  # trigger far exceeded BEFORE the signal
        df = bars(pre + [[100, 100, 100, 100, 1e6]] + flat(10, 101))
        sig = make_signal(signal_date=df.index[5].strftime("%Y-%m-%d"))
        self.assertEqual(simulate_trade(sig, df, CFG)["outcome"], "NOT_TRIGGERED")

    def test_observations_use_only_bars_after_the_signal(self):
        df = bars(flat(5, 500) + [[100, 100, 100, 100, 1e6]] + flat(5, 110))
        obs = horizon_observations(make_signal(signal_date=df.index[5].strftime("%Y-%m-%d")), df, None, [1])
        self.assertEqual(obs[0]["close"], 110.0)  # not influenced by the 500s before it


class TestSignalLifecycle(unittest.TestCase):
    """SIGNAL GENERATED -> FOLLOWED -> OUTCOME OBSERVED -> PERFORMANCE AGGREGATED."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.led = Ledger("live", Path(self.tmp.name))
        self.df = bars([[100, 100, 100, 100, 1e6], [108, 112, 107, 111, 1e6],
                        [140, 141, 139, 140, 1e6]] + flat(25, 140))
        self.sig = make_signal(signal_date=self.df.index[0].strftime("%Y-%m-%d"))
        self.bars = {"TEST.NS": self.df}
        self.bench = bars(flat(len(self.df), 200))

    def tearDown(self):
        self.tmp.cleanup()

    def test_follow_is_idempotent_and_closes_the_trade(self):
        self.led.append("signals", self.sig)
        n_obs, n_tr = _follow(self.led, [self.sig], self.bars, self.bench, CFG)
        self.assertEqual((n_obs, n_tr), (5, 1))
        self.assertEqual(_follow(self.led, [self.sig], self.bars, self.bench, CFG), (0, 0))
        self.assertEqual(len(self.led.read("observations")), 5)
        self.assertEqual(self.led.index("trades", "signal_id")["sig_test"]["outcome"], "TARGET")

    def test_open_trade_is_resimulated_when_more_data_arrives(self):
        partial = {"TEST.NS": self.df.iloc[:2]}
        _follow(self.led, [self.sig], partial, self.bench, CFG)
        self.assertEqual(self.led.index("trades", "signal_id")["sig_test"]["outcome"], "OPEN")
        _follow(self.led, [self.sig], self.bars, self.bench, CFG)
        self.assertEqual(self.led.index("trades", "signal_id")["sig_test"]["outcome"], "TARGET")
        self.assertEqual(len(self.led.read("trades")), 2)  # both versions retained

    def test_missing_bars_are_logged_as_a_data_gap(self):
        _follow(self.led, [self.sig], {}, self.bench, CFG)
        errs = self.led.read("errors")
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["stage"], "follow")


if __name__ == "__main__":
    unittest.main(verbosity=2)
