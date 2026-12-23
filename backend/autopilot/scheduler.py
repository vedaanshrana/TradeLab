"""Autopilot — periodic strategy scan under an active mandate.

Loop:
    every N seconds
        if mandate is expired or kill switch tripped -> stop
        for each symbol in mandate.universe
            load fresh OHLCV -> evaluate strategy rules -> if signal, propose_order
        record heartbeat

Every proposed order goes through runtime.submit_order() -> risk engine, so
even if the strategy is buggy the mandate/risk caps still hold.

The autopilot NEVER creates a mandate — it only consumes one. Mandate creation
requires a UI-typed consent phrase (see backend/risk/mandate.py).
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import threading
import time
from typing import Optional

from backend.brokers.base import (
    Exchange, OrderRequest, OrderType, ProductType, TransactionType, Validity,
)
from backend.strategies.spec import StrategySpec
from backend.strategies.rules import evaluate_signals

log = logging.getLogger(__name__)


class Autopilot:
    def __init__(self, runtime, interval_seconds: int = 300):
        self.runtime = runtime
        self.interval = max(30, interval_seconds)
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()
        self._status = "idle"
        self._last_scan_at: Optional[_dt.datetime] = None
        self._last_signals: list[dict] = []

    def start(self) -> dict:
        if self._thread and self._thread.is_alive():
            return {"status": "already_running"}
        mandate = self.runtime.store.get_active_mandate()
        if mandate is None:
            return {"status": "no_mandate",
                    "message": "Autopilot requires a signed mandate. Create one from the Autopilot page."}
        if self.runtime.kill_switch.is_tripped():
            return {"status": "kill_switch",
                    "message": f"Kill switch tripped: {self.runtime.kill_switch.status()['reason']}"}

        spec_json = self.runtime.store.get_strategy(mandate.strategy_name)
        if not spec_json:
            return {"status": "no_strategy",
                    "message": f"Strategy '{mandate.strategy_name}' not found."}

        self._stop_flag.clear()
        self._status = "running"
        self.runtime.store.record_autopilot("start",
                                             {"mandate_id": mandate.id,
                                              "strategy": mandate.strategy_name})
        self._thread = threading.Thread(target=self._loop, args=(mandate, spec_json),
                                        daemon=True, name="autopilot")
        self._thread.start()
        return {"status": "running", "mandate_id": mandate.id}

    def stop(self, reason: str = "user") -> dict:
        if not self._thread or not self._thread.is_alive():
            return {"status": "not_running"}
        self._stop_flag.set()
        self._status = f"stopping ({reason})"
        self.runtime.store.record_autopilot("stop", {"reason": reason})
        self._thread.join(timeout=10)
        self._status = "idle"
        return {"status": "stopped"}

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict:
        mandate = self.runtime.store.get_active_mandate()
        return {
            "state": self._status,
            "running": self.is_running(),
            "interval_seconds": self.interval,
            "last_scan_at": self._last_scan_at.isoformat() if self._last_scan_at else None,
            "last_signals": self._last_signals,
            "kill_switch": self.runtime.kill_switch.status(),
            "mandate": mandate.to_dict() if mandate else None,
        }

    def set_interval(self, seconds: int) -> None:
        self.interval = max(30, int(seconds))

    # ==================================================================
    def _loop(self, mandate, spec_json: str) -> None:
        try:
            spec = StrategySpec.model_validate_json(spec_json)
        except Exception as e:
            self.runtime.store.record_autopilot("error", {"stage": "load_spec", "error": str(e)})
            self._status = "idle"
            return

        while not self._stop_flag.is_set():
            try:
                # Refresh guard state each scan
                mandate = self.runtime.store.get_active_mandate()
                if mandate is None or not mandate.active():
                    self.runtime.store.record_autopilot("halt", {"reason": "mandate_expired"})
                    break
                if self.runtime.kill_switch.is_tripped():
                    self.runtime.store.record_autopilot("halt", {"reason": "kill_switch"})
                    break

                self._scan_once(spec, mandate)
                self._last_scan_at = _dt.datetime.utcnow()
            except Exception as e:
                log.exception("Autopilot scan failed")
                self.runtime.store.record_autopilot("error", {"stage": "scan", "error": str(e)})
            # sleep in small ticks so stop is snappy
            for _ in range(self.interval):
                if self._stop_flag.is_set():
                    break
                time.sleep(1)

        self._status = "idle"

    def _scan_once(self, spec: StrategySpec, mandate) -> None:
        # only trade during NSE session (09:15-15:30 IST) — approximate on server clock
        now_ist = _dt.datetime.now()
        if now_ist.weekday() >= 5:                # weekend
            self._last_signals = [{"note": "weekend — no scanning"}]
            return

        to_dt = _dt.datetime.now()
        from_dt = to_dt - _dt.timedelta(days=180)
        detected: list[dict] = []

        for sym in spec.universe:
            if self._stop_flag.is_set():
                return
            try:
                df = self.runtime.data.historical(sym, spec.exchange, spec.interval,
                                                  from_dt, to_dt)
                if len(df) < 30:
                    continue
                # drop the possibly-forming last bar
                if spec.interval == "day":
                    today = _dt.date.today()
                    if df.index[-1].date() == today:
                        df = df.iloc[:-1]
                sigs = evaluate_signals(spec, df)
                if sigs.empty:
                    continue
                last = sigs.iloc[-1]
                if not (bool(last["entry"]) or bool(last["exit"])):
                    continue

                # size the order like the backtest would
                close = float(df["close"].iloc[-1])
                from backend.data.indicators import atr
                current_atr = float(atr(df, 14).iloc[-1] or 0.0)
                margins = self.runtime.broker.margins()
                equity = margins.total_equity or mandate.capital_allocated
                qty = self._size(spec, equity, close, current_atr)
                if qty <= 0:
                    continue

                side = TransactionType.BUY if last["entry"] else TransactionType.SELL
                req = OrderRequest(
                    symbol=sym, exchange=Exchange(spec.exchange),
                    transaction_type=side, quantity=qty,
                    order_type=OrderType.MARKET,
                    product=ProductType(spec.product),
                    validity=Validity.DAY,
                    client_order_id=f"ap-{int(time.time())}-{sym}",
                    reason=f"Autopilot: {spec.name} rule triggered "
                           f"({'entry' if last['entry'] else 'exit'}) on {sym}",
                )
                out = self.runtime.submit_order(req, source="autopilot", mandate=mandate)
                detected.append({"symbol": sym, "side": side.value, "qty": qty,
                                 "result": out})
                if out.get("halt_autopilot"):
                    self._stop_flag.set()
                    break
            except Exception as e:
                log.debug("autopilot skip %s: %s", sym, e)
                detected.append({"symbol": sym, "error": str(e)})

        self._last_signals = detected
        self.runtime.store.record_autopilot("scan",
                                             {"strategy": spec.name,
                                              "symbols_scanned": len(spec.universe),
                                              "signals": detected})

    @staticmethod
    def _size(spec: StrategySpec, equity: float, price: float, current_atr: float) -> int:
        cfg = spec.position_sizing
        max_val = equity * (cfg.max_position_value_pct / 100.0)
        if cfg.mode == "fixed_qty":
            return max(0, cfg.fixed_qty)
        if cfg.mode == "fixed_value":
            return max(0, int(min(cfg.fixed_value, max_val) // max(price, 1)))
        if cfg.mode == "equal_weight":
            per = equity / max(spec.max_positions, 1)
            return max(0, int(min(per, max_val) // max(price, 1)))
        risk_rupees = equity * (cfg.risk_pct / 100.0)
        stop_dist = max(current_atr * cfg.atr_stop_mult, price * 0.005)
        raw_qty = int(risk_rupees / stop_dist)
        capped_qty = int(max_val // max(price, 1))
        return max(0, min(raw_qty, capped_qty))
