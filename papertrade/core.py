"""Paths, config, state persistence. The trade/fill/order history reuses the
experiment JSONL ledger (append-only, torn-line safe) under papertrade/ledger/."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from experiment.core import Ledger, _deep_merge

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "state.json"
LEDGER_ROOT = ROOT / "ledger"
CACHE_DIR = ROOT / "cache"
LOG_DIR = ROOT / "logs"
IST = ZoneInfo("Asia/Kolkata")

DEFAULT_CONFIG = {
    "capital_per_strategy": 1_000_000,
    "risk_per_trade_pct": 0.5,
    "max_position_pct": 20,
    "max_gross_exposure_x": 1.0,
    "max_open_positions": 5,
    "slots": None,  # set per strategy for fully-invested equal-slot sizing (small accounts)
    "dd_cut_pct": None,  # drawdown brake (opt-in): size new positions at dd_size_mult x while this far below peak
    "dd_size_mult": 0.5,
    "slippage_bps": 5,
    "broker": "zerodha",  # charge rates: "zerodha" or "kotak_neo" (charges.py); switch only between paper months
    "data_source": "auto",  # "auto": Kotak Neo if neo.env is set up, else today's Kite session, else Yahoo
    "poll_seconds": 60,
    "scan_at": "08:45",
    "market_open": "09:15",
    "squareoff_at": "15:15",
    "market_close": "15:30",
    "eod_at": "15:45",
    "strategies": {},
}


def load_config(path: str | Path | None = None) -> dict:
    path = Path(path) if path else ROOT / "config.json"
    return _deep_merge(DEFAULT_CONFIG, json.loads(path.read_text())) if path.exists() else dict(DEFAULT_CONFIG)


def ledger() -> Ledger:
    return Ledger("live", root=LEDGER_ROOT)


def load_state(path: Path = STATE_PATH) -> dict | None:
    return json.loads(path.read_text()) if path.exists() else None


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    """Atomic: a crash mid-write leaves the previous state intact."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, default=str))
    os.replace(tmp, path)


def setup_logging(verbose: bool = False) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.FileHandler(LOG_DIR / "papertrade.log"), logging.StreamHandler()],
        force=True,
    )
