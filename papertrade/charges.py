"""Approximate broker charges, INR: NSE equity (CNC/MIS), NFO futures (FUT) and index options (OPT).

Two rate cards: "zerodha" (the default; all research uses it) and "kotak_neo",
which differs only in F&O brokerage (flat Rs 10 per order). Kotak's equity
brokerage and DP charge are plan-dependent and not yet confirmed, so CNC/MIS
reuse the Zerodha values. Statutory charges (STT, stamp, exchange, SEBI, GST)
are the same at every broker.

Rates as published for 2025-26; they drift (STT changed in Oct 2024 and is a
budget item every year). Treat the result as a realistic cost drag, not a
contract-note reconciliation. Options values are on *premium* turnover.
"""

from __future__ import annotations

RATES_VERIFIED = "2025-26 Zerodha brokerage page — re-check before going live"

RATES = {
    # CNC = delivery (swing), MIS = intraday, OPT = intraday index options (buy side)
    "CNC": {"brokerage_pct": 0.0, "brokerage_cap": 0.0, "brokerage_flat": 0.0, "stt_buy": 0.001,
            "stt_sell": 0.001, "stamp_buy": 0.00015, "exchange": 0.0000297, "dp_per_sell": 15.34},
    "MIS": {"brokerage_pct": 0.0003, "brokerage_cap": 20.0, "brokerage_flat": 0.0, "stt_buy": 0.0,
            "stt_sell": 0.00025, "stamp_buy": 0.00003, "exchange": 0.0000297, "dp_per_sell": 0.0},
    "FUT": {"brokerage_pct": 0.0003, "brokerage_cap": 20.0, "brokerage_flat": 0.0, "stt_buy": 0.0,
            "stt_sell": 0.0002, "stamp_buy": 0.00002, "exchange": 0.0000173, "dp_per_sell": 0.0},
    "OPT": {"brokerage_pct": 0.0, "brokerage_cap": 0.0, "brokerage_flat": 20.0, "stt_buy": 0.0,
            "stt_sell": 0.001, "stamp_buy": 0.00003, "exchange": 0.0003503, "dp_per_sell": 0.0},
}
RATES["NRML"] = RATES["OPT"]  # options carried overnight: same statutory rates as intraday
BROKER_RATES = {
    "zerodha": RATES,
    "kotak_neo": {**RATES,
                  "FUT": {**RATES["FUT"], "brokerage_pct": 0.0, "brokerage_cap": 0.0, "brokerage_flat": 10.0},
                  "OPT": {**RATES["OPT"], "brokerage_flat": 10.0},
                  "NRML": {**RATES["OPT"], "brokerage_flat": 10.0}},
}
SEBI_FEE = 0.000001  # Rs 10 / crore
GST = 0.18  # on brokerage + exchange + SEBI


def round_trip(product: str, buy_value: float, sell_value: float, broker: str = "zerodha") -> float:
    r = BROKER_RATES[broker][product]
    brokerage = sum(min(v * r["brokerage_pct"], r["brokerage_cap"]) + r["brokerage_flat"]
                    for v in (buy_value, sell_value))
    turnover = buy_value + sell_value
    exchange = turnover * r["exchange"]
    sebi = turnover * SEBI_FEE
    stt = buy_value * r["stt_buy"] + sell_value * r["stt_sell"]
    stamp = buy_value * r["stamp_buy"]
    gst = GST * (brokerage + exchange + sebi)
    return round(brokerage + exchange + sebi + stt + stamp + gst + r["dp_per_sell"], 2)
