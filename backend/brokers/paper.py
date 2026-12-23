"""Paper broker — realistic simulator that never contacts a real broker.

Prices come from the market-data layer. Fills apply slippage + the Indian
transaction-cost model from backtest/costs.py. State persists to SQLite so
your paper P&L survives restarts.

The paper adapter is the DEFAULT broker; every user starts here and only
opts into Zerodha/Groww after they trust the app.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Optional

from backend.brokers.base import (
    BrokerAdapter, BrokerInfo, BrokerOrderError, Candle, Exchange,
    Holding, Margins, Order, OrderRequest, OrderStatus, OrderType,
    Position, ProductType, Quote, TransactionType,
)
from backend.backtest.costs import ZERODHA_PLAN, CostConfig, transaction_cost


class PaperBroker(BrokerAdapter):
    name = "paper"
    is_paper = True

    def __init__(self, initial_capital: float, data_provider,
                 slippage_pct: float = 0.0005, store=None):
        self._cash = float(initial_capital)
        self._data = data_provider
        self._slippage = float(slippage_pct)
        self._store = store            # journal.store.JournalStore
        self._positions: dict[str, Position] = {}
        self._holdings: dict[str, Holding] = {}
        self._orders: dict[str, Order] = {}
        self._cost = CostConfig(brokerage=ZERODHA_PLAN)
        if store is not None:
            self._load_from_store()

    # ------------------------------------------------------------------ info
    def info(self) -> BrokerInfo:
        return BrokerInfo(name=self.name, connected=True, user_id="paper",
                         message=f"Paper trading with ₹{self._cash:,.2f} available", is_paper=True)

    # ------------------------------------------------------------ market data
    def quote(self, symbol: str, exchange: Exchange = Exchange.NSE) -> Quote:
        return self._data.quote(symbol, exchange.value)

    def historical(self, symbol: str, exchange: Exchange, interval: str,
                   from_dt: datetime, to_dt: datetime) -> list[Candle]:
        df = self._data.historical(symbol, exchange.value, interval, from_dt, to_dt)
        return [Candle(ts=idx.to_pydatetime(), open=r.open, high=r.high, low=r.low,
                       close=r.close, volume=int(r.volume))
                for idx, r in df.iterrows()]

    # ------------------------------------------------------------------ book
    def margins(self) -> Margins:
        used = sum(abs(p.quantity) * p.average_price for p in self._positions.values())
        held = sum(h.current_value for h in self._holdings.values())
        return Margins(available_cash=self._cash, used_margin=used,
                       total_equity=self._cash + used + held)

    def positions(self) -> list[Position]:
        self._refresh_marks()
        return list(self._positions.values())

    def holdings(self) -> list[Holding]:
        self._refresh_marks()
        return list(self._holdings.values())

    # ---------------------------------------------------------------- orders
    def place_order(self, req: OrderRequest) -> str:
        # only MARKET fully supported in v1 for paper; LIMIT filled when price crossed
        q = self.quote(req.symbol, req.exchange)
        if q.last_price <= 0:
            raise BrokerOrderError(f"No live price for {req.symbol}")

        if req.order_type == OrderType.MARKET:
            fill_price = self._slip(q.last_price, req.transaction_type)
        elif req.order_type == OrderType.LIMIT:
            if req.price is None:
                raise BrokerOrderError("LIMIT order requires price")
            crossed = ((req.transaction_type == TransactionType.BUY and q.last_price <= req.price)
                       or (req.transaction_type == TransactionType.SELL and q.last_price >= req.price))
            if not crossed:
                order_id = f"paper-{uuid.uuid4().hex[:12]}"
                self._orders[order_id] = self._pending_order(order_id, req)
                return order_id
            fill_price = req.price
        else:
            raise BrokerOrderError(f"Paper broker: {req.order_type.value} not yet supported")

        order_id = f"paper-{uuid.uuid4().hex[:12]}"
        self._apply_fill(order_id, req, fill_price)
        return order_id

    def modify_order(self, order_id: str, price=None, quantity=None, trigger_price=None) -> str:
        o = self._orders.get(order_id)
        if not o or o.status != OrderStatus.OPEN:
            raise BrokerOrderError(f"Order {order_id} not modifiable")
        if price is not None: o.price = float(price)
        if quantity is not None: o.quantity = int(quantity)
        if trigger_price is not None: o.trigger_price = float(trigger_price)
        o.updated_at = datetime.utcnow()
        return order_id

    def cancel_order(self, order_id: str) -> str:
        o = self._orders.get(order_id)
        if not o:
            raise BrokerOrderError(f"Unknown order {order_id}")
        if o.status not in (OrderStatus.PENDING, OrderStatus.OPEN):
            raise BrokerOrderError(f"Order {order_id} already {o.status.value}")
        o.status = OrderStatus.CANCELLED
        o.updated_at = datetime.utcnow()
        return order_id

    def orders(self) -> list[Order]:
        return list(self._orders.values())

    def order_status(self, order_id: str) -> Order:
        o = self._orders.get(order_id)
        if not o:
            raise BrokerOrderError(f"Unknown order {order_id}")
        return o

    # -------------------------------------------------------------- internal
    def _slip(self, ref: float, side: TransactionType) -> float:
        return ref * (1 + self._slippage) if side == TransactionType.BUY else ref * (1 - self._slippage)

    def _pending_order(self, order_id: str, req: OrderRequest) -> Order:
        now = datetime.utcnow()
        return Order(order_id=order_id, client_order_id=req.client_order_id,
                     symbol=req.symbol, exchange=req.exchange.value,
                     transaction_type=req.transaction_type.value, quantity=req.quantity,
                     filled_quantity=0, pending_quantity=req.quantity,
                     order_type=req.order_type.value, product=req.product.value,
                     price=req.price, trigger_price=req.trigger_price,
                     average_price=None, status=OrderStatus.OPEN,
                     placed_at=now, updated_at=now)

    def _apply_fill(self, order_id: str, req: OrderRequest, fill_price: float) -> None:
        now = datetime.utcnow()
        turnover = fill_price * req.quantity
        intraday = req.product == ProductType.MIS
        cost = transaction_cost(fill_price, req.quantity, req.transaction_type.value,
                                intraday, req.exchange.value, self._cost).total

        if req.transaction_type == TransactionType.BUY:
            required = turnover + cost
            if required > self._cash:
                raise BrokerOrderError(
                    f"Insufficient paper margin: need ₹{required:,.2f}, have ₹{self._cash:,.2f}")
            self._cash -= required
            self._add_to_book(req, fill_price, intraday)
        else:
            self._reduce_book(req, fill_price, intraday)
            self._cash += turnover - cost

        order = Order(order_id=order_id, client_order_id=req.client_order_id,
                      symbol=req.symbol, exchange=req.exchange.value,
                      transaction_type=req.transaction_type.value, quantity=req.quantity,
                      filled_quantity=req.quantity, pending_quantity=0,
                      order_type=req.order_type.value, product=req.product.value,
                      price=req.price, trigger_price=req.trigger_price,
                      average_price=fill_price, status=OrderStatus.COMPLETE,
                      placed_at=now, updated_at=now)
        self._orders[order_id] = order

        if self._store is not None:
            self._store.record_order(self.name, order, req.reason, cost)
            self._store.snapshot_book(self.name, self._cash, self._positions, self._holdings)

    def _add_to_book(self, req: OrderRequest, fill_price: float, intraday: bool) -> None:
        book = self._positions if intraday else self._holdings
        key = f"{req.exchange.value}:{req.symbol}"
        existing = book.get(key)
        if existing is None:
            if intraday:
                book[key] = Position(symbol=req.symbol, exchange=req.exchange.value,
                                     product=req.product.value, quantity=req.quantity,
                                     average_price=fill_price, last_price=fill_price,
                                     pnl=0.0, day_buy_quantity=req.quantity)
            else:
                book[key] = Holding(symbol=req.symbol, exchange=req.exchange.value,
                                    quantity=req.quantity, average_price=fill_price,
                                    last_price=fill_price, pnl=0.0,
                                    invested_value=fill_price * req.quantity,
                                    current_value=fill_price * req.quantity)
        else:
            total_qty = existing.quantity + req.quantity
            existing.average_price = ((existing.average_price * existing.quantity)
                                      + (fill_price * req.quantity)) / max(total_qty, 1)
            existing.quantity = total_qty
            if intraday:
                existing.day_buy_quantity += req.quantity

    def _reduce_book(self, req: OrderRequest, fill_price: float, intraday: bool) -> None:
        book = self._positions if intraday else self._holdings
        key = f"{req.exchange.value}:{req.symbol}"
        existing = book.get(key)
        if existing is None or existing.quantity < req.quantity:
            raise BrokerOrderError(f"Not enough {req.symbol} to sell "
                                   f"(have {existing.quantity if existing else 0})")
        existing.quantity -= req.quantity
        if intraday:
            existing.day_sell_quantity += req.quantity
        if existing.quantity == 0:
            del book[key]

    def _refresh_marks(self) -> None:
        for coll in (self._positions, self._holdings):
            for key, item in list(coll.items()):
                try:
                    q = self._data.quote(item.symbol, item.exchange)
                    item.last_price = q.last_price
                    if isinstance(item, Position):
                        item.pnl = (item.last_price - item.average_price) * item.quantity
                    else:
                        item.current_value = item.last_price * item.quantity
                        item.pnl = item.current_value - item.invested_value
                except Exception:
                    continue

    def reset(self, initial_capital: Optional[float] = None) -> None:
        """Wipe paper state (used by the "reset paper account" settings action)."""
        if initial_capital is not None:
            self._cash = float(initial_capital)
        self._positions.clear()
        self._holdings.clear()
        self._orders.clear()
        if self._store is not None:
            self._store.reset_paper()

    # persistence -------------------------------------------------------------
    def _load_from_store(self) -> None:
        state = self._store.load_paper_state()
        if state is None:
            return
        self._cash = state.get("cash", self._cash)
        # positions/holdings/orders are re-derived from journal on demand;
        # here we only restore the cash balance so a restart isn't a fresh account.

    def total_equity(self) -> float:
        self._refresh_marks()
        return (self._cash
                + sum(abs(p.quantity) * p.last_price for p in self._positions.values())
                + sum(h.current_value for h in self._holdings.values()))
