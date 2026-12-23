"""Broker abstraction layer.

Every broker (Zerodha, Groww, Paper) implements BrokerAdapter. The rest of the
app only ever talks to this interface, so the risk engine and autopilot are
broker-agnostic. All monetary values are rupees as float; quantities are ints.

Design rules (enforced by the risk engine, restated here for adapter authors):
- Adapters NEVER decide to trade. They only execute already-approved orders.
- Adapters MUST NOT log credentials or tokens.
- place_order() must be idempotent-safe: callers pass a client_order_id tag so
  a retried call can be detected upstream.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Protocol, runtime_checkable


class Exchange(str, enum.Enum):
    NSE = "NSE"
    BSE = "BSE"
    NFO = "NFO"  # NSE F&O (view/data support; order support gated by config)


class TransactionType(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, enum.Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    SL = "SL"        # stop-loss limit
    SL_M = "SL-M"    # stop-loss market


class ProductType(str, enum.Enum):
    CNC = "CNC"      # delivery (Cash N Carry)
    MIS = "MIS"      # intraday (Margin Intraday Square-off)


class OrderStatus(str, enum.Enum):
    PENDING = "PENDING"          # created locally, not yet at broker
    OPEN = "OPEN"                # accepted by exchange, waiting to fill
    COMPLETE = "COMPLETE"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class Validity(str, enum.Enum):
    DAY = "DAY"
    IOC = "IOC"


@dataclass
class OrderRequest:
    """A fully-specified order, produced ONLY by the risk engine."""
    symbol: str                     # tradingsymbol, e.g. "RELIANCE", "TCS"
    exchange: Exchange
    transaction_type: TransactionType
    quantity: int
    order_type: OrderType
    product: ProductType
    price: Optional[float] = None       # required for LIMIT / SL
    trigger_price: Optional[float] = None  # required for SL / SL-M
    validity: Validity = Validity.DAY
    client_order_id: str = ""           # our internal id, tagged on the order
    reason: str = ""                    # human-readable rationale for the journal


@dataclass
class Order:
    """Order state as reported by the broker."""
    order_id: str
    client_order_id: str
    symbol: str
    exchange: str
    transaction_type: str
    quantity: int
    filled_quantity: int
    pending_quantity: int
    order_type: str
    product: str
    price: Optional[float]
    trigger_price: Optional[float]
    average_price: Optional[float]
    status: OrderStatus
    status_message: str = ""
    placed_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


@dataclass
class Position:
    symbol: str
    exchange: str
    product: str
    quantity: int               # signed: negative = short
    average_price: float
    last_price: float
    pnl: float                  # unrealized + realized for the day
    day_buy_quantity: int = 0
    day_sell_quantity: int = 0


@dataclass
class Holding:
    symbol: str
    exchange: str
    quantity: int
    average_price: float
    last_price: float
    pnl: float
    invested_value: float = 0.0
    current_value: float = 0.0


@dataclass
class Quote:
    symbol: str
    exchange: str
    last_price: float
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: Optional[float] = None       # previous close
    volume: Optional[int] = None
    upper_circuit: Optional[float] = None
    lower_circuit: Optional[float] = None
    bid: Optional[float] = None
    ask: Optional[float] = None
    timestamp: Optional[datetime] = None


@dataclass
class Margins:
    available_cash: float
    used_margin: float
    total_equity: float


@dataclass
class Candle:
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass
class BrokerInfo:
    name: str                   # "zerodha" | "groww" | "paper"
    connected: bool
    user_id: str = ""
    message: str = ""
    is_paper: bool = True


class BrokerError(Exception):
    """Base error for all broker failures."""


class BrokerAuthError(BrokerError):
    """Token expired / not connected — surface a reconnect prompt in the UI."""


class BrokerOrderError(BrokerError):
    """Order rejected or could not be placed."""


@runtime_checkable
class BrokerAdapter(Protocol):
    """The single surface the app uses to talk to any broker."""

    name: str
    is_paper: bool

    def info(self) -> BrokerInfo: ...

    # --- market data -----------------------------------------------------
    def quote(self, symbol: str, exchange: Exchange = Exchange.NSE) -> Quote: ...

    def historical(
        self,
        symbol: str,
        exchange: Exchange,
        interval: str,          # "minute" | "5minute" | "15minute" | "60minute" | "day"
        from_dt: datetime,
        to_dt: datetime,
    ) -> list[Candle]: ...

    # --- account ---------------------------------------------------------
    def margins(self) -> Margins: ...
    def positions(self) -> list[Position]: ...
    def holdings(self) -> list[Holding]: ...

    # --- orders ----------------------------------------------------------
    def place_order(self, req: OrderRequest) -> str:
        """Returns broker order_id. Raises BrokerOrderError on rejection."""
        ...

    def modify_order(self, order_id: str, price: Optional[float] = None,
                     quantity: Optional[int] = None,
                     trigger_price: Optional[float] = None) -> str: ...

    def cancel_order(self, order_id: str) -> str: ...
    def orders(self) -> list[Order]: ...
    def order_status(self, order_id: str) -> Order: ...
