"""Paper broker: per-strategy accounts, stop-entry orders, bracket exits, costs.

Pure state machine — no network, no clock. The engine feeds it completed bars in
time order; every decision uses only bars already seen. All state lives in one
JSON-able dict so the engine can persist it after each poll and resume on restart.

Fill rules (conservative, mirrored from experiment/simulate.py):
- Stop-entry fills at max(trigger, bar open) for longs — a gap through the
  trigger fills at the worse open, never at the trigger.
- Stop and target touched in the same bar -> stop first.
- On the entry bar only the stop is checked (the bar's high may predate the fill).
- Slippage is applied against us on every fill.

Two extensions used by the swing-position and options strategies:
- `on_close` orders are never filled intraday; the strategy fills them at EOD.
- `managed` positions are never stopped or targeted by on_bar; the strategy
  owning them exits explicitly (options exit on spot levels, not premium bars).
"""

from __future__ import annotations

import hashlib
import math

from .charges import round_trip


def _id(prefix: str, *parts) -> str:
    return prefix + "_" + hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12]


def empty_state(strategies: list[str], capital: float) -> dict:
    return {
        "accounts": {s: {"capital": capital, "realized": 0.0, "charges": 0.0} for s in strategies},
        "orders": {},  # id -> pending order
        "positions": {},  # id -> open position
        "marks": {},  # symbol -> last seen close
    }


class Broker:
    def __init__(self, state: dict, cfg: dict, ledger=None):
        self.s = state
        self.cfg = cfg
        self.ledger = ledger
        self.slip = cfg["slippage_bps"] / 10_000

    # ------------------------------------------------------------ accounting

    def ensure_account(self, strategy: str, capital: float | None = None) -> None:
        self.s["accounts"].setdefault(
            strategy, {"capital": capital or self.cfg["capital_per_strategy"], "realized": 0.0, "charges": 0.0})

    def equity(self, strategy: str, with_mtm: bool = False) -> float:
        a = self.s["accounts"][strategy]
        eq = a["capital"] + a["realized"] - a["charges"]
        if with_mtm:
            eq += sum(self.unrealized(p) for p in self.positions(strategy))
        return eq

    def unrealized(self, pos: dict) -> float:
        mark = self.s["marks"].get(pos["symbol"], pos["entry"])
        return (mark - pos["entry"]) * pos["qty"] * pos["sign"]

    def positions(self, strategy: str | None = None, symbol: str | None = None) -> list[dict]:
        return [p for p in self.s["positions"].values()
                if (strategy is None or p["strategy"] == strategy) and (symbol is None or p["symbol"] == symbol)]

    def orders(self, strategy: str | None = None, symbol: str | None = None) -> list[dict]:
        return [o for o in self.s["orders"].values()
                if (strategy is None or o["strategy"] == strategy) and (symbol is None or o["symbol"] == symbol)]

    def busy(self, strategy: str, symbol: str) -> bool:
        return bool(self.positions(strategy, symbol) or self.orders(strategy, symbol))

    def _log(self, kind: str, rec: dict) -> None:
        if self.ledger is not None:
            self.ledger.append(kind, rec)

    # ------------------------------------------------------------ orders

    def place(self, strategy: str, symbol: str, direction: str, trigger: float, stop: float,
              product: str, target_r: float, ts: str, sessions_left: int | None = None,
              expires_at: str | None = None, oco: str | None = None, meta: dict | None = None,
              on_close: bool = False, at_open: bool = False, stop_pct: float | None = None,
              target_pct: float | None = None) -> dict | None:
        """Stop-entry order (or, with at_open, a market order for the next bar's open;
        `trigger` is then just the reference price). Qty is sized at fill time."""
        sign = 1 if direction == "LONG" else -1
        if (trigger - stop) * sign <= 0:
            return None
        self.ensure_account(strategy)
        oid = _id("ord", strategy, symbol, direction, ts, trigger)
        if oid in self.s["orders"]:
            return None
        o = {"order_id": oid, "strategy": strategy, "symbol": symbol, "direction": direction, "sign": sign,
             "trigger": float(trigger), "stop": float(stop), "product": product,
             "target_r": None if target_r is None else float(target_r), "on_close": on_close, "at_open": at_open,
             "stop_pct": stop_pct, "target_pct": target_pct,
             "placed_at": ts, "sessions_left": sessions_left, "expires_at": expires_at, "oco": oco,
             "meta": meta or {}}
        self.s["orders"][oid] = o
        self._log("orders", {"event": "PLACED", **o})
        return o

    def cancel(self, order_id: str, reason: str, ts: str) -> None:
        o = self.s["orders"].pop(order_id, None)
        if o:
            self._log("orders", {"event": "CANCELLED", "reason": reason, "at": ts, **o})

    def _limit(self, strategy: str, key: str):
        """Sizing/limit setting: the strategy's own value in config, else the global one."""
        return self.cfg.get("strategies", {}).get(strategy, {}).get(key, self.cfg[key])

    def size_mult(self, strategy: str) -> float:
        """Drawdown brake (opt-in): new positions at `dd_size_mult` x normal size while closed-trade
        equity is more than `dd_cut_pct` below its high-water mark."""
        cut = self._limit(strategy, "dd_cut_pct")
        if not cut:
            return 1.0
        eq, a = self.equity(strategy), self.s["accounts"][strategy]
        a["peak"] = max(a.get("peak", a["capital"]), eq)
        return self._limit(strategy, "dd_size_mult") if eq < a["peak"] * (1 - cut / 100) else 1.0

    def _size(self, o: dict, price: float) -> int:
        eq = self.equity(o["strategy"])
        open_notional = sum(p["entry"] * p["qty"] for p in self.positions(o["strategy"]))
        slots, mult = self._limit(o["strategy"], "slots"), self.size_mult(o["strategy"])
        if slots:  # fully invested: equity split into equal slots, whole shares, no risk-based sizing
            free = eq - open_notional
            return max(math.floor(min(eq / slots * mult, free) / price), 0)
        risk_per_share = abs(price - o["stop"])
        qty = math.floor(eq * self._limit(o["strategy"], "risk_per_trade_pct") / 100 * mult / risk_per_share)
        qty = min(qty, math.floor(eq * self._limit(o["strategy"], "max_position_pct") / 100 / price))
        qty = min(qty, math.floor((eq * self._limit(o["strategy"], "max_gross_exposure_x") - open_notional) / price))
        return max(qty, 0)

    # ------------------------------------------------------------ bar processing

    def on_bar(self, symbol: str, ts: str, o: float, h: float, l: float, c: float) -> None:
        self.s["marks"][symbol] = c
        for pos in self.positions(symbol=symbol):
            if not pos.get("managed"):
                self._check_exit(pos, ts, o, h, l, check_target=True)
        for order in sorted(self.orders(symbol=symbol), key=lambda x: x["placed_at"]):
            if order["order_id"] in self.s["orders"] and not order.get("on_close"):  # OCO sibling may be gone
                self._check_entry(order, ts, o, h, l)

    def _check_entry(self, order: dict, ts: str, o: float, h: float, l: float) -> None:
        if order["expires_at"] and ts >= order["expires_at"]:
            self.cancel(order["order_id"], "EXPIRED", ts)
            return
        sign, trig = order["sign"], order["trigger"]
        if order.get("at_open"):
            raw = o
        elif not ((sign > 0 and h >= trig) or (sign < 0 and l <= trig)):
            return
        else:
            raw = max(trig, o) if sign > 0 else min(trig, o)
        pos = self.fill(order, raw, ts)
        if pos:
            self._check_exit(pos, ts, o, h, l, check_target=False)

    def fill(self, order: dict, raw_price: float, ts: str) -> dict | None:
        """Turn a pending order into a position at raw_price (+ slippage), or cancel it."""
        sign = order["sign"]
        price = raw_price * (1 + sign * self.slip)
        if order.get("stop_pct"):  # stop/target as % of the actual fill, not of a pre-market estimate
            order["stop"] = round(price * (1 - sign * order["stop_pct"] / 100), 2)
        if (price - order["stop"]) * sign <= 0:  # gapped through the stop too: no trade
            self.cancel(order["order_id"], "GAPPED_PAST_STOP", ts)
            return None
        if len(self.positions(order["strategy"])) >= self._limit(order["strategy"], "max_open_positions"):
            self.cancel(order["order_id"], "MAX_POSITIONS", ts)
            return None
        qty = self._size(order, price)
        if qty < 1:
            self.cancel(order["order_id"], "NO_CAPITAL", ts)
            return None

        self.s["orders"].pop(order["order_id"])
        if order["oco"]:
            for sib in self.orders(order["strategy"], order["symbol"]):
                if sib["oco"] == order["oco"]:
                    self.cancel(sib["order_id"], "OCO", ts)
        risk = abs(price - order["stop"])
        target = None if order["target_r"] is None else round(price + sign * order["target_r"] * risk, 2)
        if order.get("target_pct"):
            target = round(price * (1 + sign * order["target_pct"] / 100), 2)
        pos = {"position_id": _id("pos", order["order_id"], ts), "order_id": order["order_id"],
               "strategy": order["strategy"], "symbol": order["symbol"], "direction": order["direction"],
               "sign": sign, "product": order["product"], "qty": qty, "entry": round(price, 2),
               "entry_ts": ts, "stop": order["stop"],
               "target": target,
               "initial_risk": round(risk, 4), "sessions_held": 0, "at_open": bool(order.get("at_open")),
               "meta": order["meta"]}
        self.s["positions"][pos["position_id"]] = pos
        self._log("fills", {"event": "ENTRY", **pos})
        return pos

    def open(self, strategy: str, symbol: str, price: float, qty: int, product: str, ts: str,
             risk_per_unit: float, meta: dict | None = None, sign: int = 1) -> dict:
        """Strategy-managed position (options). Price is the actual fill, spread included;
        sign=-1 is a short leg (the written side of a spread)."""
        pos = {"position_id": _id("pos", strategy, symbol, ts), "order_id": None, "strategy": strategy,
               "symbol": symbol, "direction": "LONG" if sign > 0 else "SHORT", "sign": sign, "product": product,
               "qty": qty,
               "entry": round(price, 2), "entry_ts": ts, "stop": None, "target": None,
               "initial_risk": round(risk_per_unit, 4), "sessions_held": 0, "managed": True, "meta": meta or {}}
        self.s["positions"][pos["position_id"]] = pos
        self.s["marks"][symbol] = price
        self._log("fills", {"event": "ENTRY", **pos})
        return pos

    def _check_exit(self, pos: dict, ts: str, o: float, h: float, l: float, check_target: bool) -> None:
        sign = pos["sign"]
        if (sign > 0 and l <= pos["stop"]) or (sign < 0 and h >= pos["stop"]):
            raw = min(pos["stop"], o) if sign > 0 else max(pos["stop"], o)
            reason = "STOP"
            if pos["entry_ts"] == ts:  # stopped on the entry bar: the open predates the fill
                raw = pos["stop"]
                if not pos.get("at_open"):  # filled mid-bar: which came first is unknowable; tagged for reports
                    reason = "STOP_SAME_BAR"
            self.close(pos, raw, ts, reason)
        elif check_target and pos["target"] is not None and ((sign > 0 and h >= pos["target"]) or (sign < 0 and l <= pos["target"])):
            raw = max(pos["target"], o) if sign > 0 else min(pos["target"], o)
            self.close(pos, raw, ts, "TARGET")

    def close(self, pos: dict, raw_price: float, ts: str, reason: str, slippage: bool = True) -> dict:
        """Exit at raw_price (less slippage unless the price is already a bid), book P&L and charges."""
        self.s["positions"].pop(pos["position_id"], None)
        sign, qty = pos["sign"], pos["qty"]
        exit_px = round(raw_price * (1 - sign * self.slip) if slippage else raw_price, 2)
        gross = (exit_px - pos["entry"]) * qty * sign
        buy_val, sell_val = (pos["entry"] * qty, exit_px * qty) if sign > 0 else (exit_px * qty, pos["entry"] * qty)
        costs = round_trip(pos["product"], buy_val, sell_val, self.cfg.get("broker", "zerodha"))
        acct = self.s["accounts"][pos["strategy"]]
        acct["realized"] += gross
        acct["charges"] += costs
        trade = {**{k: v for k, v in pos.items() if k != "sign"}, "exit": exit_px, "exit_ts": ts, "reason": reason,
                 "gross_pnl": round(gross, 2), "charges": costs, "net_pnl": round(gross - costs, 2),
                 "r_multiple": round((gross - costs) / (pos["initial_risk"] * qty), 3) if pos["initial_risk"] else None}
        self._log("trades", trade)
        return trade
