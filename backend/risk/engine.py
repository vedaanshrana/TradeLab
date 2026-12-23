"""Risk engine — the last checkpoint before any real-money order.

Every OrderRequest — whether produced by the autopilot, the LLM agent, or a
manual UI trade — is evaluated here. The engine can:
- REJECT the order (guard tripped).
- SCALE the order (reduce quantity to fit remaining risk budget).
- HALT the autopilot (kill switch) when systemic guards trip.

The engine does NOT trust the caller: it re-reads the mandate and current
broker book, computes limits itself, and appends every decision to the journal.
"""

from __future__ import annotations

import datetime as _dt
import logging
import threading
from dataclasses import dataclass
from typing import Optional

from backend.brokers.base import (
    BrokerAdapter, Exchange, OrderRequest, OrderType, ProductType,
    TransactionType,
)
from backend.risk.mandate import Mandate

log = logging.getLogger(__name__)


@dataclass
class RiskDecision:
    approved: bool
    reason: str
    adjusted_quantity: Optional[int] = None
    halt_autopilot: bool = False
    warnings: list[str] = None

    def __post_init__(self):
        if self.warnings is None:
            self.warnings = []


class KillSwitch:
    """Global halt for all autopilot activity. Independent of any single
    mandate — flipping this stops EVERYTHING immediately until manually reset."""

    def __init__(self):
        self._tripped = False
        self._reason = ""
        self._tripped_at: Optional[_dt.datetime] = None
        self._lock = threading.Lock()

    def trip(self, reason: str) -> None:
        with self._lock:
            if not self._tripped:
                self._tripped = True
                self._reason = reason
                self._tripped_at = _dt.datetime.utcnow()
                log.warning("KILL SWITCH tripped: %s", reason)

    def reset(self) -> None:
        with self._lock:
            self._tripped = False
            self._reason = ""
            self._tripped_at = None

    def is_tripped(self) -> bool:
        return self._tripped

    def status(self) -> dict:
        return {"tripped": self._tripped, "reason": self._reason,
                "tripped_at": self._tripped_at.isoformat() if self._tripped_at else None}


class RiskEngine:
    def __init__(self, settings, journal, kill_switch: KillSwitch):
        self._settings = settings
        self._journal = journal
        self._kill = kill_switch
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- main
    def evaluate_order(
        self, req: OrderRequest, broker: BrokerAdapter,
        mandate: Optional[Mandate] = None,
    ) -> RiskDecision:
        """Approve, reject, or scale one order request."""
        with self._lock:
            return self._evaluate_locked(req, broker, mandate)

    def _evaluate_locked(self, req, broker, mandate) -> RiskDecision:
        s = self._settings

        # ----- global gates -----
        if self._kill.is_tripped():
            return self._deny(f"Kill switch tripped: {self._kill._reason}",
                              halt=True, req=req, broker=broker)

        if req.symbol.upper() in s.banned_symbols_set:
            return self._deny(f"{req.symbol} is on banned list", req=req, broker=broker)

        if req.quantity <= 0:
            return self._deny("Quantity must be positive", req=req, broker=broker)

        # ----- price sanity check via best-effort quote -----
        try:
            quote = broker.quote(req.symbol, req.exchange)
            ref_price = float(quote.last_price)
        except Exception as e:
            return self._deny(f"Cannot fetch quote for {req.symbol}: {e}",
                              req=req, broker=broker)

        if ref_price <= 0:
            return self._deny(f"Invalid quote for {req.symbol}", req=req, broker=broker)
        if ref_price < s.risk_min_price:
            return self._deny(
                f"{req.symbol} price ₹{ref_price:.2f} below floor ₹{s.risk_min_price}",
                req=req, broker=broker)

        # LIMIT orders — cap distance from LTP so a hallucinated price
        # (e.g. ₹1 instead of ₹100) can't get filled by market crash.
        if req.order_type == OrderType.LIMIT and req.price:
            distance = abs(req.price - ref_price) / ref_price
            if distance > 0.20:
                return self._deny(
                    f"LIMIT price ₹{req.price} is {distance*100:.0f}% from LTP ₹{ref_price} — refusing",
                    req=req, broker=broker)

        # ----- order-value cap -----
        order_value = ref_price * req.quantity
        hard_cap = s.risk_max_order_value
        if mandate is not None:
            hard_cap = min(hard_cap, mandate.max_order_value)

        adjusted_qty: Optional[int] = None
        warnings: list[str] = []
        if order_value > hard_cap:
            new_qty = int(hard_cap // ref_price)
            if new_qty < 1:
                return self._deny(
                    f"Order value ₹{order_value:,.0f} exceeds cap ₹{hard_cap:,.0f}, "
                    f"cannot scale down below 1 share", req=req, broker=broker)
            warnings.append(
                f"Scaled qty {req.quantity}→{new_qty} to fit order-value cap ₹{hard_cap:,.0f}")
            adjusted_qty = new_qty
            order_value = ref_price * new_qty

        # ----- daily order count / loss -----
        stats = self._journal.day_stats(broker.name)
        if stats["orders"] >= s.risk_max_daily_orders:
            return self._deny(
                f"Daily order limit reached ({stats['orders']}/{s.risk_max_daily_orders})",
                req=req, broker=broker)

        if stats["realized_pnl"] <= -abs(s.risk_max_daily_loss):
            return self._deny(
                f"Daily loss halt: PnL ₹{stats['realized_pnl']:,.0f} <= -₹{s.risk_max_daily_loss:,.0f}",
                halt=True, req=req, broker=broker)

        # ----- consecutive-loss circuit breaker -----
        if stats["consecutive_losses"] >= s.risk_max_consecutive_losses:
            return self._deny(
                f"Circuit breaker: {stats['consecutive_losses']} consecutive losing trades",
                halt=True, req=req, broker=broker)

        # ----- mandate-scoped gates -----
        if mandate is not None:
            if not mandate.active():
                return self._deny(
                    "Mandate expired or revoked", halt=True, req=req, broker=broker)
            if req.symbol.upper() not in mandate.universe:
                return self._deny(
                    f"{req.symbol} not in mandate universe", req=req, broker=broker)
            if mandate.broker != broker.name:
                return self._deny(
                    f"Mandate is for {mandate.broker}, active broker is {broker.name}",
                    req=req, broker=broker)
            if req.product.value != mandate.product:
                return self._deny(
                    f"Mandate is for {mandate.product}, order is {req.product.value}",
                    req=req, broker=broker)
            positions = 0
            try:
                positions = sum(1 for p in broker.positions() if p.quantity != 0)
                positions += sum(1 for h in broker.holdings() if h.quantity != 0)
            except Exception:
                pass
            if req.transaction_type == TransactionType.BUY and positions >= mandate.max_positions:
                return self._deny(
                    f"Mandate max_positions reached ({positions}/{mandate.max_positions})",
                    req=req, broker=broker)

        # ----- max concurrent positions (global) -----
        try:
            open_positions = sum(1 for p in broker.positions() if p.quantity != 0)
            open_positions += sum(1 for h in broker.holdings() if h.quantity != 0)
        except Exception:
            open_positions = 0
        if req.transaction_type == TransactionType.BUY and open_positions >= s.risk_max_positions:
            return self._deny(
                f"Global max_positions reached ({open_positions}/{s.risk_max_positions})",
                req=req, broker=broker)

        # ----- margin check -----
        try:
            margins = broker.margins()
            if req.transaction_type == TransactionType.BUY and order_value > margins.available_cash:
                return self._deny(
                    f"Insufficient margin: need ₹{order_value:,.0f}, have ₹{margins.available_cash:,.0f}",
                    req=req, broker=broker)
        except Exception as e:
            log.debug("Margin fetch failed: %s", e)

        # ----- max drawdown halt (autopilot only) -----
        equity_stats = self._journal.equity_extremes(broker.name)
        if equity_stats["peak"] > 0 and equity_stats["current"] > 0:
            dd = (equity_stats["current"] - equity_stats["peak"]) / equity_stats["peak"] * 100.0
            if dd <= -abs(s.risk_max_drawdown_halt_pct):
                return self._deny(
                    f"Max drawdown halt: {dd:.1f}% (limit -{s.risk_max_drawdown_halt_pct}%)",
                    halt=True, req=req, broker=broker)

        self._journal.record_risk_decision(broker.name, req, True, "approved", warnings)
        return RiskDecision(approved=True, reason="approved",
                            adjusted_quantity=adjusted_qty, warnings=warnings)

    def _deny(self, reason: str, req: OrderRequest, broker: BrokerAdapter,
              halt: bool = False) -> RiskDecision:
        if halt:
            self._kill.trip(reason)
        self._journal.record_risk_decision(broker.name, req, False, reason, [])
        return RiskDecision(approved=False, reason=reason, halt_autopilot=halt)
