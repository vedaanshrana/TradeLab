"""Groww trading API adapter.

Auth: Groww uses TOTP-based access tokens that expire daily. Two supported flows:

1) `groww_access_token` in .env — paste the daily token yourself (simplest).
2) `groww_api_key` + `groww_totp_secret` — the adapter mints a token via pyotp
   on demand. Requires `pip install growwapi pyotp`.

Groww's Python SDK is comparatively young; error handling here is defensive.
Symbols follow Groww's tradingsymbol convention (same as NSE tradingsymbol for
most equities: RELIANCE, TCS, HDFCBANK, ...).
"""

from __future__ import annotations

import datetime as _dt
from typing import Optional

from backend.brokers.base import (
    BrokerAdapter, BrokerAuthError, BrokerError, BrokerInfo, BrokerOrderError,
    Candle, Exchange, Holding, Margins, Order, OrderRequest, OrderStatus,
    OrderType, Position, ProductType, Quote, TransactionType,
)


class GrowwBroker(BrokerAdapter):
    name = "groww"
    is_paper = False

    def __init__(self, api_key: str = "", api_secret: str = "",
                 totp_secret: str = "", access_token: str = ""):
        try:
            from growwapi import GrowwAPI
        except ImportError as e:
            raise BrokerError(
                "growwapi not installed. Run: pip install growwapi pyotp"
            ) from e

        self._GrowwAPI = GrowwAPI
        self._api_key = api_key
        self._api_secret = api_secret
        self._totp_secret = totp_secret
        self._token = access_token
        if not self._token:
            self._refresh_token()
        self._client = GrowwAPI(self._token)

    def _refresh_token(self) -> None:
        """Mint a fresh access_token from api_key + TOTP secret."""
        if not (self._api_key and self._totp_secret):
            raise BrokerAuthError(
                "Groww not configured — set groww_access_token OR "
                "(groww_api_key + groww_totp_secret) in Settings.")
        try:
            import pyotp
        except ImportError as e:
            raise BrokerError("pyotp not installed. Run: pip install pyotp") from e
        try:
            totp = pyotp.TOTP(self._totp_secret).now()
            self._token = self._GrowwAPI.get_access_token(self._api_key, totp)
        except Exception as e:
            raise BrokerAuthError(f"Groww token refresh failed: {e}") from e

    def _reauth_and_retry(self, call):
        try:
            return call()
        except Exception as e:
            msg = str(e).lower()
            if "unauthor" in msg or "token" in msg or "session" in msg:
                self._refresh_token()
                self._client = self._GrowwAPI(self._token)
                return call()
            raise

    def info(self) -> BrokerInfo:
        try:
            _ = self._client.get_holdings()
            return BrokerInfo(name=self.name, connected=True, is_paper=False,
                             message="Groww connected")
        except Exception as e:
            return BrokerInfo(name=self.name, connected=False, is_paper=False,
                             message=f"Groww not connected: {e}")

    def quote(self, symbol: str, exchange: Exchange = Exchange.NSE) -> Quote:
        def _q():
            return self._client.get_quote(trading_symbol=symbol.upper(),
                                          exchange=exchange.value, segment="CASH")
        raw = self._reauth_and_retry(_q)
        return Quote(
            symbol=symbol, exchange=exchange.value,
            last_price=float(raw.get("last_price", 0.0) or raw.get("ltp", 0.0)),
            open=raw.get("open"), high=raw.get("high"),
            low=raw.get("low"), close=raw.get("close"),
            volume=raw.get("volume"),
            upper_circuit=raw.get("upper_circuit"),
            lower_circuit=raw.get("lower_circuit"),
            bid=raw.get("best_bid_price"), ask=raw.get("best_ask_price"),
            timestamp=_dt.datetime.now(),
        )

    def historical(self, symbol: str, exchange: Exchange, interval: str,
                   from_dt: _dt.datetime, to_dt: _dt.datetime) -> list[Candle]:
        interval_map = {"minute": 1, "5minute": 5, "15minute": 15, "60minute": 60, "day": 1440}
        gr_interval = interval_map.get(interval, 1440)
        def _h():
            return self._client.get_historical_candle_data(
                trading_symbol=symbol.upper(), exchange=exchange.value,
                segment="CASH", start_time=from_dt.isoformat(),
                end_time=to_dt.isoformat(), interval_in_minutes=gr_interval)
        rows = self._reauth_and_retry(_h) or []
        return [Candle(
            ts=_dt.datetime.fromtimestamp(r[0] / 1000) if isinstance(r[0], (int, float)) else r[0],
            open=float(r[1]), high=float(r[2]), low=float(r[3]),
            close=float(r[4]), volume=int(r[5])) for r in rows]

    def margins(self) -> Margins:
        def _m():
            return self._client.get_margin_details() or {}
        raw = self._reauth_and_retry(_m)
        eq = raw.get("equity", raw) or {}
        return Margins(
            available_cash=float(eq.get("available_margin", eq.get("net_marginal_amount", 0.0)) or 0),
            used_margin=float(eq.get("utilised_margin", 0.0) or 0),
            total_equity=float(eq.get("total_margin", 0.0) or 0),
        )

    def positions(self) -> list[Position]:
        def _p():
            return self._client.get_positions_for_user() or []
        raw = self._reauth_and_retry(_p)
        return [Position(
            symbol=p.get("trading_symbol", p.get("symbol", "")),
            exchange=p.get("exchange", "NSE"),
            product=p.get("product", "MIS"),
            quantity=int(p.get("net_quantity", p.get("quantity", 0))),
            average_price=float(p.get("net_price", p.get("average_price", 0.0))),
            last_price=float(p.get("last_price", 0.0)),
            pnl=float(p.get("pnl", 0.0)),
        ) for p in raw]

    def holdings(self) -> list[Holding]:
        def _h():
            return self._client.get_holdings() or []
        raw = self._reauth_and_retry(_h)
        out = []
        for h in raw:
            qty = int(h.get("quantity", 0))
            avg = float(h.get("average_price", 0.0))
            last = float(h.get("last_price", avg))
            out.append(Holding(
                symbol=h.get("trading_symbol", ""), exchange=h.get("exchange", "NSE"),
                quantity=qty, average_price=avg, last_price=last,
                invested_value=avg * qty, current_value=last * qty,
                pnl=(last - avg) * qty))
        return out

    def place_order(self, req: OrderRequest) -> str:
        def _place():
            return self._client.place_order(
                trading_symbol=req.symbol.upper(), quantity=req.quantity,
                validity=req.validity.value if hasattr(req.validity, "value") else str(req.validity),
                exchange=req.exchange.value, segment="CASH",
                product=req.product.value, order_type=req.order_type.value,
                transaction_type=req.transaction_type.value,
                price=req.price if req.order_type != OrderType.MARKET else None,
                trigger_price=req.trigger_price if req.order_type in (OrderType.SL, OrderType.SL_M) else None,
                order_reference_id=req.client_order_id[:20] if req.client_order_id else None,
            )
        try:
            resp = self._reauth_and_retry(_place)
        except Exception as e:
            raise BrokerOrderError(f"Groww rejected order: {e}") from e
        oid = resp.get("groww_order_id") or resp.get("order_id") or resp
        return str(oid)

    def modify_order(self, order_id, price=None, quantity=None, trigger_price=None) -> str:
        def _mod():
            kwargs = {"groww_order_id": order_id, "segment": "CASH"}
            if price is not None: kwargs["price"] = price
            if quantity is not None: kwargs["quantity"] = quantity
            if trigger_price is not None: kwargs["trigger_price"] = trigger_price
            return self._client.modify_order(**kwargs)
        self._reauth_and_retry(_mod)
        return str(order_id)

    def cancel_order(self, order_id: str) -> str:
        def _cancel():
            return self._client.cancel_order(groww_order_id=order_id, segment="CASH")
        self._reauth_and_retry(_cancel)
        return str(order_id)

    def orders(self) -> list[Order]:
        def _o():
            return self._client.get_order_list() or []
        raw = self._reauth_and_retry(_o)
        return [self._to_order(o) for o in raw]

    def order_status(self, order_id: str) -> Order:
        def _o():
            return self._client.get_order_status(groww_order_id=order_id, segment="CASH")
        return self._to_order(self._reauth_and_retry(_o))

    @staticmethod
    def _to_order(raw: dict) -> Order:
        status_str = str(raw.get("order_status", "")).upper()
        status = {"EXECUTED": OrderStatus.COMPLETE, "COMPLETE": OrderStatus.COMPLETE,
                  "REJECTED": OrderStatus.REJECTED, "CANCELLED": OrderStatus.CANCELLED,
                  "NEW": OrderStatus.OPEN, "OPEN": OrderStatus.OPEN,
                  "PENDING": OrderStatus.PENDING}.get(status_str, OrderStatus.PENDING)
        return Order(
            order_id=str(raw.get("groww_order_id", raw.get("order_id", ""))),
            client_order_id=str(raw.get("order_reference_id", "")),
            symbol=raw.get("trading_symbol", ""), exchange=raw.get("exchange", "NSE"),
            transaction_type=raw.get("transaction_type", ""),
            quantity=int(raw.get("quantity", 0)),
            filled_quantity=int(raw.get("filled_quantity", 0)),
            pending_quantity=int(raw.get("remaining_quantity", 0)),
            order_type=raw.get("order_type", ""), product=raw.get("product", ""),
            price=raw.get("price"), trigger_price=raw.get("trigger_price"),
            average_price=raw.get("average_fill_price", raw.get("average_price")),
            status=status, status_message=str(raw.get("remark", "")),
            placed_at=raw.get("created_at"), updated_at=raw.get("updated_at"),
        )
