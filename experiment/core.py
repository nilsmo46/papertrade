"""Config, deterministic IDs and the JSON-Lines ledger.

Ledger = one .jsonl file per record kind. Append-only, so a crash can only ever
lose/corrupt the final line, which the reader drops. Every record is a flat dict
of scalars + a few small nested blocks, so `CREATE TABLE` + `INSERT` is a direct
port when this outgrows files.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
ROOT = Path(__file__).resolve().parent
LEDGER_ROOT = ROOT / "ledger"
CACHE_DIR = ROOT / "cache"
LOG_DIR = ROOT / "logs"

# Scanner columns computed from bars AFTER the signal bar. Recorded for
# provenance, never read by follow-through / trade simulation. See test_no_lookahead.
LOOKAHEAD_FIELDS = (
    "RR",
    "Forward_5D_Move",
    "Forward_5D_Drawdown",
    "Breakout_Confirmed",
    "Status",
)

DEFAULT_CONFIG = {
    "horizons": [1, 3, 5, 10, 20],
    "entry": {
        # intraday_touch: trigger price touched. close_confirm_volume: mirrors the
        # scanner's own note (close beyond trigger on >= volume_multiple x avg vol).
        "rule": "intraday_touch",
        "window_days": 3,  # scanner's "cancel if not triggered in 2-3 sessions"
        "volume_multiple": 1.5,
        "volume_lookback": 10,
    },
    "exit": {
        "target_r_multiple": 2.0,
        "max_holding_days": 20,
        "same_bar_resolution": "stop_first",  # conservative: daily bars hide intrabar order
    },
    "costs": {"fee_bps_per_side": 3.0, "slippage_bps_per_side": 5.0},
    "position": {"notional_inr": 100000.0},
    "universe": {"min_score": 6, "patterns": ["NR7", "INSIDE_CANDLE"], "max_signals_per_day": 0},
    "benchmark": "^NSEI",
    "data": {"history_days": 400},
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        out[k] = _deep_merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_config(path: str | Path | None = None) -> dict:
    path = Path(path) if path else ROOT / "config.json"
    if path.exists():
        return _deep_merge(DEFAULT_CONFIG, json.loads(path.read_text()))
    return dict(DEFAULT_CONFIG)


def _sha(text: str, n: int = 12) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:n]


def config_hash(cfg: dict) -> str:
    return _sha(json.dumps(cfg, sort_keys=True))


def scanner_version() -> str:
    """Content hash of the scanner module — results from different logic stay comparable."""
    src = ROOT.parent / "gemini_nr7_batched_volume.py"
    return _sha(src.read_text()) if src.exists() else "unknown"


def signal_id(dataset: str, signal_date: str, stock: str, pattern: str, direction: str) -> str:
    return "sig_" + _sha(f"{dataset}|{signal_date}|{stock}|{pattern}|{direction}", 16)


def run_id(dataset: str, scan_date: str, scanner_ver: str, cfg_hash: str) -> str:
    return "run_" + _sha(f"{dataset}|{scan_date}|{scanner_ver}|{cfg_hash}", 16)


def json_safe(obj):
    """NaN/Inf -> None (JSON has no NaN), numpy/pandas scalars -> python."""
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, (bool, str)) or obj is None:
        return obj
    if hasattr(obj, "item") and not isinstance(obj, (int, float)):
        try:
            obj = obj.item()
        except Exception:
            return str(obj)
    if isinstance(obj, float):
        return obj if obj == obj and abs(obj) != float("inf") else None
    if isinstance(obj, int):
        return obj
    return str(obj)


class Ledger:
    """Append-only JSONL store, one directory per dataset ('live' / 'backtest')."""

    KINDS = ("runs", "signals", "observations", "trades", "errors")

    def __init__(self, dataset: str, root: Path | None = None):
        if dataset not in ("live", "backtest"):
            raise ValueError(f"dataset must be live|backtest, got {dataset!r}")
        self.dataset = dataset
        self.dir = Path(root or LEDGER_ROOT) / dataset
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log = logging.getLogger("experiment.ledger")

    def path(self, kind: str) -> Path:
        return self.dir / f"{kind}.jsonl"

    def append(self, kind: str, records: dict | list) -> int:
        if isinstance(records, dict):
            records = [records]
        if not records:
            return 0
        stamped = [
            json_safe({"schema_version": SCHEMA_VERSION, "dataset": self.dataset, "recorded_at": now_iso(), **r})
            for r in records
        ]
        p = self.path(kind)
        # Heal a torn final line from a previous crash, so this write isn't glued onto it.
        if p.exists() and p.stat().st_size and not p.read_bytes().endswith(b"\n"):
            with open(p, "a", encoding="utf-8") as fh:
                fh.write("\n")
        with open(p, "a", encoding="utf-8") as fh:
            for r in stamped:
                fh.write(json.dumps(r, default=str, allow_nan=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return len(stamped)

    def read(self, kind: str) -> list[dict]:
        """Tolerant read: a truncated or corrupt line is skipped, not fatal."""
        p = self.path(kind)
        if not p.exists():
            return []
        out = []
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                self.log.warning("dropping corrupt %s line %d in %s", kind, lineno, p)
        return out

    def index(self, kind: str, key: str) -> dict[str, dict]:
        """Latest record per key — how re-runs supersede earlier observations."""
        return {r[key]: r for r in self.read(kind) if key in r}

    def error(self, stage: str, detail: str, **extra) -> None:
        self.append("errors", {"stage": stage, "detail": str(detail)[:500], **extra})


def setup_logging(verbose: bool = False) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.FileHandler(LOG_DIR / "experiment.log"), logging.StreamHandler()],
        force=True,
    )
