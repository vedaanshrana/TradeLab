"""Runtime — the singleton container the API and background workers share.

Wires together: settings + journal + broker + market-data + risk engine +
kill switch + autopilot + LLM. This is created once at startup and threaded
through as `ctx` into every request handler and tool call.

Order submission is centralised here so paper trades, LLM-proposed trades,
autopilot trades, and manual UI trades ALL pass through the same risk engine.
"""

from __future__ import annotations

import logging
import secrets
import threading
from dataclasses import dataclass, field
from typing import Optional

from backend.brokers.base import BrokerAdapter, BrokerOrderError, OrderRequest
from backend.brokers.paper import PaperBroker
from backend.config import settings
from backend.data.market_data import MarketData
from backend.journal.store import JournalStore
from backend.risk.engine import KillSwitch, RiskDecision, RiskEngine

log = logging.getLogger(__name__)


@dataclass
class PendingOrder:
    """Live order awaiting UI confirmation."""
    id: str
    req: OrderRequest
    proposed_at: float
    reason: str
    source: str
    risk_decision: RiskDecision


class Runtime:
    def __init__(self):
        self.settings = settings
        from backend.config import DATA_DIR
        self.store = JournalStore(DATA_DIR / "app.db")
        self.kill_switch = KillSwitch()
        self.risk = RiskEngine(settings, self.store, self.kill_switch)
        self.data = MarketData(broker=None, cache_dir=DATA_DIR / "cache",
                               cache_enabled=settings.data_cache_enabled,
                               yfinance_enabled=settings.yfinance_enabled)
        self.broker: BrokerAdapter = self._make_broker()
        self.data.set_broker(self.broker)
        from backend.backtest.engine import BacktestEngine
        self.backtester = BacktestEngine(self.data)
        from backend.agent.llm_client import LLMClient
        self.llm = LLMClient(
            provider=settings.llm_provider, model=settings.llm_model,
            api_key=settings.llm_api_key, base_url=settings.llm_base_url,
            temperature=settings.llm_temperature, max_tokens=settings.llm_max_tokens,
            timeout=settings.llm_timeout_seconds,
            rpm_limit=settings.llm_rpm_limit, tpm_limit=settings.llm_tpm_limit,
            max_retries=settings.llm_max_retries,
            retry_base_seconds=settings.llm_retry_base_seconds,
        )
        self._pending_orders: dict[str, PendingOrder] = {}
        self._pending_lock = threading.Lock()
        self.last_backtest = None
        self.autopilot = None                    # set by autopilot.scheduler

    # ---------------------------------------------------------- broker mgmt
    def _make_broker(self) -> BrokerAdapter:
        s = settings
        if s.broker == "paper":
            return PaperBroker(initial_capital=s.paper_initial_capital,
                               data_provider=self.data,
                               slippage_pct=s.paper_slippage_pct, store=self.store)
        if s.broker == "zerodha":
            from backend.brokers.zerodha import ZerodhaBroker
            from backend.config import DATA_DIR
            return ZerodhaBroker(api_key=s.zerodha_api_key,
                                 api_secret=s.zerodha_api_secret,
                                 token_dir=DATA_DIR / "tokens")
        if s.broker == "groww":
            from backend.brokers.groww import GrowwBroker
            return GrowwBroker(api_key=s.groww_api_key,
                               api_secret=s.groww_api_secret,
                               totp_secret=s.groww_totp_secret,
                               access_token=s.groww_access_token)
        raise ValueError(f"Unknown broker: {s.broker}")

    def switch_broker(self, name: str) -> None:
        """Called by the settings endpoint after a broker change."""
        # never allow autopilot to survive broker switches
        if self.autopilot and self.autopilot.is_running():
            self.autopilot.stop("broker_switched")
        settings.broker = name  # type: ignore[assignment]
        self.broker = self._make_broker()
        self.data.set_broker(self.broker)
        with self._pending_lock:
            self._pending_orders.clear()

    # ---------------------------------------------------------- orders API
    def submit_order(self, req: OrderRequest, source: str = "manual",
                     mandate=None) -> dict:
        """The one and only path for placing an order.

        Returns a dict describing what happened: approved+placed / queued for
        confirmation / rejected. The LLM's propose_order tool calls this.
        """
        mandate = mandate or self.store.get_active_mandate()
        decision = self.risk.evaluate_order(req, self.broker, mandate)
        if not decision.approved:
            return {
                "status": "rejected", "reason": decision.reason,
                "halt_autopilot": decision.halt_autopilot,
                "warnings": decision.warnings,
            }
        if decision.adjusted_quantity is not None:
            req.quantity = decision.adjusted_quantity

        # Live confirmation gate — for real-money orders unless mandate opts out
        needs_confirmation = (
            not self.broker.is_paper and (
                mandate is None or mandate.require_confirmation
                or settings.risk_require_live_confirmation
            )
        )
        if needs_confirmation:
            pending_id = "po_" + secrets.token_hex(8)
            with self._pending_lock:
                self._pending_orders[pending_id] = PendingOrder(
                    id=pending_id, req=req,
                    proposed_at=__import__("time").time(),
                    reason=req.reason, source=source, risk_decision=decision,
                )
            self.store.record_autopilot("order_pending_confirmation",
                                         {"pending_id": pending_id, "source": source,
                                          "symbol": req.symbol, "qty": req.quantity,
                                          "side": req.transaction_type.value})
            return {"status": "pending_confirmation", "pending_id": pending_id,
                    "warnings": decision.warnings}

        try:
            oid = self.broker.place_order(req)
        except BrokerOrderError as e:
            return {"status": "broker_rejected", "reason": str(e)}
        return {"status": "placed", "order_id": oid,
                "warnings": decision.warnings}

    def confirm_pending_order(self, pending_id: str) -> dict:
        with self._pending_lock:
            po = self._pending_orders.pop(pending_id, None)
        if not po:
            return {"status": "rejected", "reason": "no such pending order"}
        try:
            oid = self.broker.place_order(po.req)
        except BrokerOrderError as e:
            return {"status": "broker_rejected", "reason": str(e)}
        self.store.record_autopilot("order_confirmed",
                                     {"pending_id": pending_id, "order_id": oid,
                                      "source": po.source})
        return {"status": "placed", "order_id": oid}

    def cancel_pending_order(self, pending_id: str) -> dict:
        with self._pending_lock:
            po = self._pending_orders.pop(pending_id, None)
        if not po:
            return {"status": "unknown"}
        self.store.record_autopilot("order_dismissed", {"pending_id": pending_id})
        return {"status": "dismissed"}

    def list_pending_orders(self) -> list[dict]:
        with self._pending_lock:
            items = list(self._pending_orders.values())
        return [{
            "pending_id": p.id, "symbol": p.req.symbol,
            "exchange": p.req.exchange.value, "side": p.req.transaction_type.value,
            "quantity": p.req.quantity, "order_type": p.req.order_type.value,
            "product": p.req.product.value, "price": p.req.price,
            "trigger_price": p.req.trigger_price, "reason": p.reason,
            "source": p.source, "proposed_at": p.proposed_at,
            "warnings": p.risk_decision.warnings,
        } for p in items]


# module singleton — imported everywhere as `runtime`
runtime = Runtime()
