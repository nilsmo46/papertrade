"""Offline tests: the Kotak Neo data adapter (fake SDK client) and the Kotak rate card.

    .venv/bin/python -m unittest discover -s papertrade/tests -t .
"""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

import pandas as pd

from papertrade import data, neo
from papertrade.charges import round_trip

EXPIRY = date(2026, 12, 1)
EXPIRY_SECS = int(pd.Timestamp("2026-12-01 14:30", tz="Asia/Kolkata").timestamp())

CM = "pSymbol,pTrdSymbol,pSymbolName,pGroup\n2885,RELIANCE-EQ,RELIANCE,EQ\n2886,RELIANCE-BE,RELIANCE,BE\n"
FO = ("pSymbol,pTrdSymbol,pSymbolName,pInstType,pOptionType,dStrikePrice;,lLotSize,pExpiryDate\n"
      f"40001,NIFTY26D0126000CE,NIFTY,OPTIDX,CE,2600000,65,{EXPIRY_SECS}\n"
      f"40002,NIFTY26D0126000PE,NIFTY,OPTIDX,PE,2600000,65,{EXPIRY_SECS}\n"
      f"40003,NIFTY26DECFUT,NIFTY,FUTIDX,XX,-1,65,{EXPIRY_SECS}\n"
      f"50001,BANKNIFTY26D0150000CE,BANKNIFTY,OPTIDX,CE,5000000,30,{EXPIRY_SECS}\n")


class FakeClient:
    def __init__(self):
        self.history_calls = []

    def scrip_master(self, exchange_segment=None):
        return f"https://example.invalid/{exchange_segment}.csv"

    def historical_data(self, neosymbol, interval, from_date, to_date):
        self.history_calls.append((neosymbol, interval, from_date, to_date))
        if interval == "D":
            return {"status": "success", "data": {"candles": [
                [f"{from_date}T00:00:00+0530", 100, 105, 99, 104, 1000, 0]]}}
        return {"status": "success", "data": {"candles": [
            [f"{from_date}T09:15:00+0530", 10, 11, 9, 10.5, 50, 0],
            [f"{from_date}T09:16:00+0530", 10.5, 12, 10, 11.5, 60, 0]]}}

    def quotes(self, instrument_tokens, quote_type):
        out = []
        for t in instrument_tokens:
            if t["instrument_token"] == "Nifty 50":  # the index comes back under a numeric token
                out.append({"exchange": "nse_cm", "exchange_token": "26000", "ltp": "26010.5", "depth": {}})
            else:
                out.append({"exchange": t["exchange_segment"], "exchange_token": t["instrument_token"],
                            "ltp": "120.0000", "depth": {"buy": [{"price": "0"}, {"price": "119.5"}],
                                                         "sell": [{"price": "120.5000"}]}})
        return out


def fake_get(url, timeout=None):
    r = mock.Mock()
    r.text = CM if "nse_cm" in url else FO
    r.raise_for_status = lambda: None
    return r


class NeoTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(neo, "CACHE_DIR", __import__("pathlib").Path(__import__("tempfile").mkdtemp()))
        p.start()
        self.addCleanup(p.stop)
        g = mock.patch.object(neo.requests, "get", fake_get)
        g.start()
        self.addCleanup(g.stop)
        self.client = FakeClient()
        self.nd = neo.NeoData("key", client=self.client)

    def test_instruments_and_contracts(self):
        self.assertEqual(self.nd.neosymbol("RELIANCE"), ("nse_cm", "2885"))
        self.assertEqual(self.nd.expiries(), [EXPIRY])
        c = self.nd.contract("NIFTY", EXPIRY, 26000, "PE")
        self.assertEqual(c, {"symbol": "NIFTY26D0126000PE", "lot_size": 65, "expiry": str(EXPIRY),
                             "strike": 26000.0, "right": "PE"})  # strike was in paise; futures/BANKNIFTY dropped
        self.assertEqual(self.nd.neosymbol("NIFTY26D0126000PE"), ("nse_fo", "40002"))
        self.assertIsNone(self.nd.contract("NIFTY", EXPIRY, 26050, "CE"))

    def test_tradable(self):
        self.assertTrue(self.nd.tradable("RELIANCE"))
        self.assertTrue(self.nd.tradable("NIFTY26D0126000PE"))
        self.assertFalse(self.nd.tradable("HEG"))

    def test_expiry_epoch_variants(self):
        s = pd.Series([EXPIRY_SECS])
        self.assertEqual(neo._expiry_dates(s)[0], EXPIRY)
        self.assertEqual(neo._expiry_dates(s - neo.NEO_EPOCH_OFFSET)[0], EXPIRY)  # 1980-based file

    def test_minute_history_is_split_into_30_day_requests(self):
        start = datetime(2026, 9, 1, 9, 15)
        df = self.nd.candles("RELIANCE", start, start + timedelta(days=44, hours=6), "minute")
        self.assertEqual([c[2:] for c in self.client.history_calls],
                         [("2026-09-01", "2026-09-30"), ("2026-10-01", "2026-10-15")])
        self.assertEqual(self.client.history_calls[0][:2], ("nse_cm|2885", "1min"))
        self.assertEqual(list(df.columns), ["o", "h", "l", "c", "v"])
        self.assertEqual(df.index[0], pd.Timestamp("2026-09-01 09:15"))  # naive IST
        self.assertEqual(len(df), 4)

    def test_daily_excludes_the_before_day(self):
        out = self.nd.daily(["RELIANCE", "UNKNOWN"], 5, date(2026, 11, 24))
        self.assertEqual(list(out), ["RELIANCE"])
        self.assertTrue((out["RELIANCE"].index.date < date(2026, 11, 24)).all())

    def test_quotes_best_bid_ask_and_index(self):
        q = self.nd.quote(["NIFTY26D0126000CE", "NIFTY"])
        self.assertEqual(q["NIFTY26D0126000CE"], {"ltp": 120.0, "bid": 119.5, "ask": 120.5})
        self.assertEqual(q["NIFTY"], {"ltp": 26010.5, "bid": None, "ask": None})

    def test_rate_limit_is_retried(self):
        calls = []

        def flaky(*a):
            calls.append(a)
            return {"code": 429, "error": "Rate limit exceeded", "rateLimit": {"Retry-After": "0"}} if len(calls) == 1 \
                else FakeClient().historical_data(*a)

        self.client.historical_data = flaky
        df = self.nd.candles("RELIANCE", datetime(2026, 11, 2), datetime(2026, 11, 3), "day")
        self.assertEqual((len(calls), len(df)), (2, 1))

    def test_sdk_error_dicts_raise(self):
        self.client.historical_data = lambda *a: {"error": [{"code": "403", "message": "Invalid session"}]}
        with self.assertRaises(neo.NeoError):
            self.nd.candles("RELIANCE", datetime(2026, 11, 2), datetime(2026, 11, 3), "day")


class FeedSelectionTests(unittest.TestCase):
    def test_neo_used_when_key_present_and_allowed(self):
        with mock.patch.object(neo, "consumer_key", return_value="k"), \
                mock.patch.object(neo, "NeoData", return_value="neo-feed"):
            self.assertEqual(data.HybridData(source="auto").feed, "neo-feed")
            self.assertIsNone(data.HybridData(source="yahoo").feed)

    def test_no_credentials_no_feed(self):
        with mock.patch.object(neo, "consumer_key", return_value=None), \
                mock.patch("papertrade.kite.load_session", return_value=None):
            self.assertIsNone(data.HybridData().feed)


class KotakChargeTests(unittest.TestCase):
    def test_fno_brokerage_is_10_per_order(self):
        z, k = round_trip("OPT", 10_000, 11_000), round_trip("OPT", 10_000, 11_000, "kotak_neo")
        self.assertAlmostEqual(z - k, 2 * 10 * 1.18, places=2)  # Rs 20 -> 10 per order, plus GST
        fz, fk = round_trip("FUT", 15e5, 15e5), round_trip("FUT", 15e5, 15e5, "kotak_neo")
        self.assertAlmostEqual(fz - fk, 2 * 10 * 1.18, places=2)  # Zerodha's 0.03 % hits its Rs 20 cap here
        self.assertEqual(round_trip("CNC", 1e5, 1e5), round_trip("CNC", 1e5, 1e5, "kotak_neo"))


if __name__ == "__main__":
    unittest.main()
