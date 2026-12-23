"""Zerodha Kite Connect adapter.

Login flow (daily):
    1. GET /broker/zerodha/login-url  ->  returns kite.zerodha.com/connect/login?api_key=...
    2. User opens link, logs in, is redirected back to your registered redirect URL
       with ?request_token=XXX
    3. POST /broker/zerodha/finish-login {"request_token": "XXX"}
    4. Backend exchanges request_token + api_secret -> access_token
       and persists it to data/tokens/zerodha.json (0600) with today's date.

The access_token expires around 06:00 IST daily; call finish-login again in the
morning. This adapter never logs credentials and holds them only in memory.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import stat
from pathlib import Path
from typing import Optional

from backend.brokers.base import (
    BrokerAdapter, BrokerAuthError, BrokerError, BrokerInfo, BrokerOrderError,
    Candle, Exchange, Holding, Margins, Order, OrderRequest, OrderStatus,
    OrderType, Position, ProductType, Quote, TransactionType, Validity,
)

_KITE_STATUS_MAP = {
    "COMPLETE": OrderStatus.COMPLETE,
    "REJECTED": OrderStatus.REJECTED,
    "CANCELLED": OrderStatus.CANCELLED,
    "OPEN": OrderStatus.OPEN,
    "TRIGGER PENDING": OrderStatus.OPEN,
    "PUT ORDER REQ RECEIVED": OrderStatus.PENDING,
    "VALIDATION PENDING": OrderStatus.PENDING,
}


class ZerodhaBroker(BrokerAdapter):
    name = "zerodha"
    is_paper = False

    def __init__(self, api_key: str, api_secret: str, token_dir: Path):
        if not api_key or not api_secret:
            raise BrokerAuthError("Zerodha API key/secret missing — configure in Settings")
        try:
            from kiteconnect import KiteConnect
        except ImportError as e:
            raise BrokerError(
                "kiteconnect not installed. Run: pip install kiteconnect"
            ) from e

        self._KiteConnect = KiteConnect
        self._api_key = api_key
        self._api_secret = api_secret
        self._token_path = token_dir / "zerodha.json"
        self._instrument_cache: dict[tuple[str, str], int] = {}
        self._client = KiteConnect(api_key=api_key)
        self._loaded_token: Optional[str] = None
        self._load_token()

    # ------------------------------------------------------------- auth flow
    def login_url(self) -> str:
        return self._client.login_url()

    def finish_login(self, request_token: str) -> None:
        try:
            data = self._client.generate_session(request_token, api_secret=self._api_secret)
        except Exception as e:
            raise BrokerAuthError(f"Zerodha login failed: {e}") from e
        access_token = data["access_token"]
        self._save_token(access_token)
        self._client.set_access_token(access_token)
        self._loaded_token = access_token

    def _load_token(self) -> None:
        if not self._token_path.exists():
            return
        try:
            payload = json.loads(self._token_path.read_text())
            issued = _dt.date.fromisoformat(payload["date"])
            if issued != _dt.date.today():
                return                   # stale — user must reauthenticate
            self._client.set_access_token(payload["access_token"])
            self._loaded_token = payload["access_token"]
        except Exception:
            return

    def _save_token(self, access_token: str) -> None:
        payload = {"date": _dt.date.today().isoformat(), "access_token": access_token}
        self._token_path.parent.mkdir(parents=True, exist_ok=True)
        self._token_path.write_text(json.dumps(payload))
        try:
            os.chmod(self._token_path, stat.S_IRUSR | stat.S_IWUSR)
        except Exception:
            pass                          # Windows chmod is a no-op; NTFS ACLs already protect

    def _require_auth(self):
        if not self._loaded_token:
            raise BrokerAuthError("Zerodha not authenticated. Complete login for today.")

    def info(self) -> BrokerInfo:
        if not self._loaded_token:
            return BrokerInfo(name=self.name, connected=False, is_paper=False,
                             message="Not logged in — visit Settings → Zerodha to authenticate today.")
        try:
            profile = self._client.profile()
            return BrokerInfo(name=self.name, connected=True, is_paper=False,
                             user_id=profile.get("user_id", ""),
                             message=f"Connected as {profile.get('user_name', '')}")
        except Exception as e:
            return BrokerInfo(name=self.name, connected=False, is_paper=False,
                             message=f"Session invalid: {e}")

    # ---------------------------------------------------------- market data
    def _resolve_instrument(self, symbol: str, exchange: str) -> int:
        key = (exchange, symbol.upper())
        if key in self._instrument_cache:
            return self._instrument_cache[key]
        self._require_auth()
        for inst in self._client.instruments(exchange):
            if inst.get("tradingsymbol") == symbol.upper():
                token = int(inst["instrument_token"])
                self._instrument_cache[key] = token
                return token
        raise BrokerError(f"Instrument {symbol} not found on {exchange}")

    def quote(self, symbol: str, exchange: Exchange = Exchange.NSE) -> Quote:
        self._require_auth()
        full = f"{exchange.value}:{symbol.upper()}"
        data = self._client.quote([full]).get(full, {})
        if not data:
            raise BrokerError(f"No quote for {symbol}")
        ohlc = data.get("ohlc", {}) or {}
        depth = (data.get("depth") or {})
        bid = depth.get("buy", [{}])[0].get("price") if depth.get("buy") else None
        ask = depth.get("sell", [{}])[0].get("price") if depth.get("sell") else None
        return Quote(
            symbol=symbol, exchange=exchange.value, last_price=float(data.get("last_price", 0.0)),
            open=ohlc.get("open"), high=ohlc.get("high"), low=ohlc.get("low"),
            close=ohlc.get("close"), volume=data.get("volume"),
            upper_circuit=data.get("upper_circuit_limit"),
            lower_circuit=data.get("lower_circuit_limit"),
            bid=bid, ask=ask, timestamp=_dt.datetime.now(),
        )

    def historical(self, symbol: str, exchange: Exchange, interval: str,
                   from_dt: _dt.datetime, to_dt: _dt.datetime) -> list[Candle]:
        self._require_auth()
        token = self._resolve_instrument(symbol, exchange.value)
        rows = self._client.historical_data(token, from_dt, to_dt, interval)
        return [Candle(ts=r["date"], open=r["open"], high=r["high"], low=r["low"],
                       close=r["close"], volume=int(r["volume"])) for r in rows]

    # ------------------------------------------------------------------ book
    def margins(self) -> Margins:
        self._require_auth()
        m = self._client.margins()
        eq = m.get("equity", {}) or {}
        return Margins(
            available_cash=float(eq.get("available", {}).get("cash", 0.0)),
            used_margin=float(eq.get("utilised", {}).get("debits", 0.0)),
            total_equity=float(eq.get("net", 0.0)),
        )

    def positions(self) -> list[Position]:
        self._require_auth()
        raw = self._client.positions().get("day", [])
        return [Position(
            symbol=p["tradingsymbol"], exchange=p["exchange"], product=p["product"],
            quantity=int(p["quantity"]), average_price=float(p["average_price"]),
            last_price=float(p["last_price"]), pnl=float(p["pnl"]),
            day_buy_quantity=int(p.get("buy_quantity", 0)),
            day_sell_quantity=int(p.get("sell_quantity", 0)),
        ) for p in raw]

    def holdings(self) -> list[Holding]:
        self._require_auth()
        raw = self._client.holdings()
        out: list[Holding] = []
        for h in raw:
            qty = int(h.get("quantity", 0)) + int(h.get("t1_quantity", 0))
            avg = float(h.get("average_price", 0.0))
            last = float(h.get("last_price", 0.0))
            out.append(Holding(
                symbol=h["tradingsymbol"], exchange=h["exchange"],
                quantity=qty, average_price=avg, last_price=last,
                invested_value=avg * qty, current_value=last * qty,
                pnl=(last - avg) * qty,
            ))
        return out

    # ---------------------------------------------------------------- orders
    def place_order(self, req: OrderRequest) -> str:
        self._require_auth()
        try:
            order_id = self._client.place_order(
                variety=self._client.VARIETY_REGULAR,
                exchange=req.exchange.value, tradingsymbol=req.symbol,
                transaction_type=req.transaction_type.value, quantity=req.quantity,
                order_type=self._order_type_map(req.order_type),
                product=req.product.value,
                price=req.price if req.order_type in (OrderType.LIMIT, OrderType.SL) else None,
                trigger_price=req.trigger_price if req.order_type in (OrderType.SL, OrderType.SL_M) else None,
                validity=req.validity.value if isinstance(req.validity, Validity) else str(req.validity),
                tag=req.client_order_id[:20] if req.client_order_id else None,
            )
        except Exception as e:
            raise BrokerOrderError(f"Zerodha rejected order: {e}") from e
        return str(order_id)

    def modify_order(self, order_id, price=None, quantity=None, trigger_price=None) -> str:
        self._require_auth()
        kwargs = {}
        if price is not None: kwargs["price"] = price
        if quantity is not None: kwargs["quantity"] = quantity
        if trigger_price is not None: kwargs["trigger_price"] = trigger_price
        self._client.modify_order(variety=self._client.VARIETY_REGULAR,
                                  order_id=order_id, **kwargs)
        return str(order_id)

    def cancel_order(self, order_id: str) -> str:
        self._require_auth()
        self._client.cancel_order(variety=self._client.VARIETY_REGULAR, order_id=order_id)
        return str(order_id)

    def orders(self) -> list[Order]:
        self._require_auth()
        return [self._to_order(o) for o in self._client.orders()]

    def order_status(self, order_id: str) -> Order:
        self._require_auth()
        history = self._client.order_history(order_id)
        if not history:
            raise BrokerError(f"No order history for {order_id}")
        return self._to_order(history[-1])

    # -------------------------------------------------------------- internal
    @staticmethod
    def _order_type_map(t: OrderType) -> str:
        return {OrderType.MARKET: "MARKET", OrderType.LIMIT: "LIMIT",
                OrderType.SL: "SL", OrderType.SL_M: "SL-M"}[t]

    @staticmethod
    def _to_order(raw: dict) -> Order:
        status = _KITE_STATUS_MAP.get(str(raw.get("status", "")).upper(), OrderStatus.PENDING)
        return Order(
            order_id=str(raw["order_id"]), client_order_id=str(raw.get("tag", "")),
            symbol=raw["tradingsymbol"], exchange=raw["exchange"],
            transaction_type=raw["transaction_type"], quantity=int(raw["quantity"]),
            filled_quantity=int(raw.get("filled_quantity", 0)),
            pending_quantity=int(raw.get("pending_quantity", 0)),
            order_type=raw["order_type"], product=raw["product"],
            price=raw.get("price"), trigger_price=raw.get("trigger_price"),
            average_price=raw.get("average_price"),
            status=status, status_message=str(raw.get("status_message", "")),
            placed_at=raw.get("order_timestamp"),
            updated_at=raw.get("exchange_update_timestamp") or raw.get("order_timestamp"),
        )
