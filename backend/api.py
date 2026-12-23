"""FastAPI server — local-only, single file, no channels/MCP/telemetry.

Security posture:
- Binds to 127.0.0.1 by default (see config.host). Never bind 0.0.0.0.
- Every non-GET/HEAD/OPTIONS mutating request requires the bearer token
  configured at startup. The frontend fetches it once from /handshake, which
  is loopback-only and requires the OS-level session (i.e. running app).
- CORS is closed except for the Vite dev origin during dev.
- No cookie is set; the auth token lives only in the SPA's memory.
- The token is regenerated on every process start (unless pinned in .env).

There is NO MCP server, NO messaging channels, and NO exposed shell tool. The
LLM's action space is exclusively the tools declared in backend/agent/tools.py.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from backend.autopilot.scheduler import Autopilot
from backend.config import APP_DIR, settings, redacted_settings
from backend.runtime import runtime
from backend.risk.mandate import create_mandate
from backend.strategies.spec import StrategySpec

log = logging.getLogger("tradelab.api")


# ==========================================================================
# App lifecycle
# ==========================================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    runtime.autopilot = Autopilot(runtime, interval_seconds=settings.autopilot_interval_seconds)
    log.info("TradeLab backend ready on http://%s:%s", settings.host, settings.port)
    log.info("Auth token (paste into UI once): %s", settings.api_auth_token)
    yield
    if runtime.autopilot and runtime.autopilot.is_running():
        runtime.autopilot.stop("shutdown")
    runtime.store.close()


app = FastAPI(title="TradeLab", version="1.0.0", lifespan=lifespan)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    log.exception("Unhandled API error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "An unexpected internal error occurred. Check server logs for details."},
    )

# CORS: allow only the Vite dev origin (frontend fetches to same-origin in prod)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173",
                   f"http://{settings.host}:{settings.port}"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


# --------------------------------------------------------------------------
# Auth: token via Authorization: Bearer <token> OR ?ticket=<one-shot for SSE>
# --------------------------------------------------------------------------
_sse_tickets: dict[str, float] = {}       # ticket -> expiry (unix ts)


def _require_token(request: Request) -> None:
    """Bearer auth on every request except /handshake (loopback-only) and OPTIONS."""
    if request.method == "OPTIONS":
        return
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Missing bearer token")
    tok = auth[7:].strip()
    if not secrets.compare_digest(tok, settings.api_auth_token):
        raise HTTPException(401, "Invalid token")


def _require_sse_auth(request: Request) -> None:
    """EventSource can't send headers; accept a one-shot ticket via query."""
    ticket = request.query_params.get("ticket", "")
    if ticket:
        exp = _sse_tickets.pop(ticket, 0)
        if exp and exp > time.time():
            return
    _require_token(request)


@app.middleware("http")
async def _global_guard(request: Request, call_next):
    """Guard: loopback host required unless override; drop cross-site POSTs."""
    if request.url.path in ("/handshake", "/live"):
        return await call_next(request)
    host = (request.headers.get("host") or "").split(":")[0].lower()
    allowed_hosts = {"localhost", "127.0.0.1", "::1", settings.host.lower()}
    if settings.allowed_hosts:
        allowed_hosts.update(
            h.strip().lower() for h in settings.allowed_hosts.split(",") if h.strip()
        )
    if settings.host != "0.0.0.0" and not os.environ.get("VERCEL") and host and host not in allowed_hosts:
        return JSONResponse({"detail": "Host not allowed"}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sec_site = request.headers.get("sec-fetch-site", "").lower()
        if sec_site in ("cross-site", "site"):
            return JSONResponse({"detail": "Cross-site request blocked"}, status_code=403)
    return await call_next(request)


# ==========================================================================
# Handshake (loopback-only; delivers the bearer token to the SPA)
# ==========================================================================
@app.get("/handshake")
async def handshake(request: Request):
    client_ip = request.client.host if request.client else ""
    if not settings.public_handshake and client_ip not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Handshake only allowed from loopback")
    return {"token": settings.api_auth_token, "host": settings.host,
            "port": settings.port, "app": "tradelab", "version": "1.0.0"}


@app.get("/live")
async def liveness():
    return {"ok": True}


@app.post("/api/demo/reset", dependencies=[Depends(_require_token)])
async def demo_reset():
    """Restore clean demo state on new login / logout."""
    if runtime.autopilot and runtime.autopilot.is_running():
        runtime.autopilot.stop("demo_reset")
    runtime.store.reset_session()
    if getattr(runtime.broker, "is_paper", False) and hasattr(runtime.broker, "reset"):
        runtime.broker.reset()
    return {"ok": True}


# ==========================================================================
# System & settings
# ==========================================================================
@app.get("/api/system/status", dependencies=[Depends(_require_token)])
async def system_status():
    return {
        "app": "TradeLab", "version": "1.0.0",
        "broker": runtime.broker.info().__dict__,
        "kill_switch": runtime.kill_switch.status(),
        "autopilot": runtime.autopilot.status() if runtime.autopilot else None,
        "llm": {"provider": settings.llm_provider, "model": settings.llm_model,
                "configured": bool(settings.llm_api_key)},
    }


@app.get("/api/settings", dependencies=[Depends(_require_token)])
async def get_settings():
    return redacted_settings()


class SettingsUpdate(BaseModel):
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_temperature: Optional[float] = None
    broker: Optional[str] = None
    risk_max_order_value: Optional[float] = None
    risk_max_daily_loss: Optional[float] = None
    risk_max_daily_orders: Optional[int] = None
    risk_max_positions: Optional[int] = None
    risk_max_position_value_pct: Optional[float] = None
    risk_max_consecutive_losses: Optional[int] = None
    risk_max_drawdown_halt_pct: Optional[float] = None
    risk_min_price: Optional[float] = None
    risk_banned_symbols: Optional[str] = None
    risk_require_live_confirmation: Optional[bool] = None
    autopilot_interval_seconds: Optional[int] = None
    autopilot_use_llm_review: Optional[bool] = None


@app.put("/api/settings", dependencies=[Depends(_require_token)])
async def update_settings(payload: SettingsUpdate):
    changed_broker = False
    changed_llm = False
    for k, v in payload.model_dump(exclude_none=True).items():
        if k == "broker" and v != settings.broker:
            changed_broker = True
        if k.startswith("llm_") or k == "broker":
            changed_llm = True
        setattr(settings, k, v)
    _persist_env()
    if changed_broker:
        runtime.switch_broker(settings.broker)
    if changed_llm:
        from backend.agent.llm_client import LLMClient
        runtime.llm = LLMClient(
            provider=settings.llm_provider, model=settings.llm_model,
            api_key=settings.llm_api_key, base_url=settings.llm_base_url,
            temperature=settings.llm_temperature, max_tokens=settings.llm_max_tokens,
            timeout=settings.llm_timeout_seconds,
            rpm_limit=settings.llm_rpm_limit, tpm_limit=settings.llm_tpm_limit,
            max_retries=settings.llm_max_retries,
            retry_base_seconds=settings.llm_retry_base_seconds,
        )
    return {"ok": True, "settings": redacted_settings()}


def _persist_env() -> None:
    """Write current settings to .env (only for fields the user typically set)."""
    from backend.config import ENV_FILE
    fields = [
        "llm_provider", "llm_model", "llm_base_url", "llm_temperature",
        "broker",
        "risk_max_order_value", "risk_max_daily_loss", "risk_max_daily_orders",
        "risk_max_positions", "risk_max_position_value_pct", "risk_max_consecutive_losses",
        "risk_max_drawdown_halt_pct", "risk_min_price", "risk_banned_symbols",
        "risk_require_live_confirmation", "autopilot_interval_seconds",
        "autopilot_use_llm_review", "paper_initial_capital", "host", "port",
        "api_auth_token",
    ]
    lines = []
    for f in fields:
        v = getattr(settings, f)
        if isinstance(v, bool):
            v = "true" if v else "false"
        lines.append(f"{f}={v}")
    try:
        ENV_FILE.write_text("\n".join(lines) + "\n")
    except OSError as e:
        log.warning("Could not persist .env (read-only filesystem?): %s", e)


# ==========================================================================
# Broker
# ==========================================================================
@app.get("/api/broker/info", dependencies=[Depends(_require_token)])
async def broker_info():
    return runtime.broker.info().__dict__


@app.get("/api/broker/margins", dependencies=[Depends(_require_token)])
async def broker_margins():
    return runtime.broker.margins().__dict__


@app.get("/api/broker/positions", dependencies=[Depends(_require_token)])
async def broker_positions():
    return [p.__dict__ for p in runtime.broker.positions()]


@app.get("/api/broker/holdings", dependencies=[Depends(_require_token)])
async def broker_holdings():
    return [h.__dict__ for h in runtime.broker.holdings()]


@app.get("/api/broker/orders", dependencies=[Depends(_require_token)])
async def broker_orders():
    return [{**o.__dict__, "status": o.status.value,
             "placed_at": o.placed_at.isoformat() if o.placed_at else None,
             "updated_at": o.updated_at.isoformat() if o.updated_at else None}
            for o in runtime.broker.orders()]


@app.get("/api/broker/zerodha/login-url", dependencies=[Depends(_require_token)])
async def zerodha_login_url():
    if settings.broker != "zerodha":
        raise HTTPException(400, "Active broker is not Zerodha")
    from backend.brokers.zerodha import ZerodhaBroker
    if not isinstance(runtime.broker, ZerodhaBroker):
        raise HTTPException(500, "Broker instance not ZerodhaBroker")
    return {"url": runtime.broker.login_url()}


class ZerodhaFinishLogin(BaseModel):
    request_token: str


@app.post("/api/broker/zerodha/finish-login", dependencies=[Depends(_require_token)])
async def zerodha_finish_login(payload: ZerodhaFinishLogin):
    if settings.broker != "zerodha":
        raise HTTPException(400, "Active broker is not Zerodha")
    from backend.brokers.zerodha import ZerodhaBroker
    assert isinstance(runtime.broker, ZerodhaBroker)
    runtime.broker.finish_login(payload.request_token)
    return {"ok": True, "info": runtime.broker.info().__dict__}


@app.post("/api/broker/paper/reset", dependencies=[Depends(_require_token)])
async def paper_reset(initial_capital: Optional[float] = None):
    from backend.brokers.paper import PaperBroker
    if not isinstance(runtime.broker, PaperBroker):
        raise HTTPException(400, "Paper reset only when paper broker active")
    runtime.broker.reset(initial_capital or settings.paper_initial_capital)
    return {"ok": True}


# ==========================================================================
# Market data
# ==========================================================================
@app.get("/api/market/quote", dependencies=[Depends(_require_token)])
async def api_quote(symbol: str, exchange: str = "NSE"):
    q = runtime.data.quote(symbol.upper(), exchange.upper())
    return q.__dict__ | {"timestamp": q.timestamp.isoformat() if q.timestamp else None}


@app.get("/api/market/history", dependencies=[Depends(_require_token)])
async def api_history(symbol: str, exchange: str = "NSE",
                     interval: str = "day", days: int = 365):
    to_dt = datetime.now()
    from_dt = to_dt - timedelta(days=int(days))
    df = runtime.data.historical(symbol.upper(), exchange.upper(), interval, from_dt, to_dt)
    return {
        "symbol": symbol.upper(), "exchange": exchange.upper(), "interval": interval,
        "bars": [{"ts": idx.isoformat(), "open": float(r.open), "high": float(r.high),
                  "low": float(r.low), "close": float(r.close), "volume": int(r.volume)}
                 for idx, r in df.iterrows()],
    }


@app.get("/api/market/indicators", dependencies=[Depends(_require_token)])
async def api_indicators(symbol: str, indicator: str, exchange: str = "NSE",
                         days: int = 365, params_json: str = "{}"):
    from backend.data.indicators import compute_indicator
    to_dt = datetime.now()
    from_dt = to_dt - timedelta(days=int(days))
    df = runtime.data.historical(symbol.upper(), exchange.upper(), "day", from_dt, to_dt)
    if df.empty:
        raise HTTPException(404, "No data")
    try:
        params = json.loads(params_json or "{}")
        out = compute_indicator(df, indicator, **params)
    except Exception as e:
        raise HTTPException(400, f"Bad indicator/params: {e}")
    return {"symbol": symbol.upper(), "indicator": indicator,
            "series": [{"ts": idx.isoformat(),
                        **{c: (float(v) if v == v else None) for c, v in row.items()}}
                       for idx, row in out.iterrows()]}


# ==========================================================================
# Strategies
# ==========================================================================
@app.get("/api/strategies", dependencies=[Depends(_require_token)])
async def list_strategies():
    return runtime.store.list_strategies()


@app.get("/api/strategies/{name}", dependencies=[Depends(_require_token)])
async def get_strategy(name: str):
    spec = runtime.store.get_strategy(name)
    if not spec:
        raise HTTPException(404, "Not found")
    return {"name": name, "spec": json.loads(spec)}


class SaveStrategy(BaseModel):
    name: str
    spec: dict


@app.post("/api/strategies", dependencies=[Depends(_require_token)])
async def save_strategy(payload: SaveStrategy):
    parsed = StrategySpec.model_validate(payload.spec)
    runtime.store.save_strategy(payload.name, parsed.model_dump_json())
    return {"ok": True, "description": parsed.describe()}


@app.delete("/api/strategies/{name}", dependencies=[Depends(_require_token)])
async def delete_strategy(name: str):
    runtime.store.delete_strategy(name)
    return {"ok": True}


class BacktestReq(BaseModel):
    spec: dict
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    initial_capital: float = 1_000_000.0


@app.post("/api/backtest", dependencies=[Depends(_require_token)])
async def api_backtest(payload: BacktestReq):
    spec = StrategySpec.model_validate(payload.spec)
    to_dt = datetime.fromisoformat(payload.to_date) if payload.to_date else datetime.now()
    from_dt = (datetime.fromisoformat(payload.from_date)
               if payload.from_date else to_dt - timedelta(days=365 * 2))
    result = runtime.backtester.run(spec, from_dt, to_dt, payload.initial_capital)
    runtime.last_backtest = result
    return result.to_dict()


# ==========================================================================
# Journal (trades / events)
# ==========================================================================
@app.get("/api/journal/trades", dependencies=[Depends(_require_token)])
async def journal_trades(limit: int = 200, broker: Optional[str] = None):
    return runtime.store.list_trades(broker_name=broker, limit=limit)


@app.get("/api/journal/events", dependencies=[Depends(_require_token)])
async def journal_events(limit: int = 100, kind: Optional[str] = None):
    return runtime.store.recent_events(kind=kind, limit=limit)


@app.get("/api/journal/verify", dependencies=[Depends(_require_token)])
async def journal_verify():
    ok, broken = runtime.store.verify_chain()
    return {"ok": ok, "first_broken_id": broken}


# ==========================================================================
# Risk / mandate
# ==========================================================================
class MandateCreate(BaseModel):
    strategy_name: str
    capital_allocated: float
    max_positions: int = 5
    max_daily_orders: int = 10
    max_daily_loss: float
    max_order_value: float
    universe: list[str]
    broker: str
    product: str = "CNC"
    live: bool = False
    require_confirmation: bool = True
    lifetime_days: int = 7
    ordinal: int = 1
    consent_ack: bool
    consent_text: str


@app.post("/api/mandate", dependencies=[Depends(_require_token)])
async def api_create_mandate(payload: MandateCreate):
    try:
        m = create_mandate(**payload.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    runtime.store.record_mandate(m)
    return m.to_dict()


@app.get("/api/mandate/active", dependencies=[Depends(_require_token)])
async def api_get_mandate():
    m = runtime.store.get_active_mandate()
    return m.to_dict() if m else None


@app.get("/api/mandate/all", dependencies=[Depends(_require_token)])
async def api_all_mandates():
    return runtime.store.list_mandates()


@app.post("/api/mandate/{mandate_id}/revoke", dependencies=[Depends(_require_token)])
async def api_revoke_mandate(mandate_id: str, reason: str = "user"):
    runtime.store.revoke_mandate(mandate_id, reason=reason)
    if runtime.autopilot and runtime.autopilot.is_running():
        runtime.autopilot.stop("mandate_revoked")
    return {"ok": True}


@app.get("/api/risk/status", dependencies=[Depends(_require_token)])
async def api_risk_status():
    return {
        "kill_switch": runtime.kill_switch.status(),
        "day_stats": runtime.store.day_stats(runtime.broker.name),
        "equity_extremes": runtime.store.equity_extremes(runtime.broker.name),
    }


@app.post("/api/risk/kill-switch/trip", dependencies=[Depends(_require_token)])
async def api_kill_trip(reason: str = "manual"):
    runtime.kill_switch.trip(reason)
    if runtime.autopilot and runtime.autopilot.is_running():
        runtime.autopilot.stop("kill_switch")
    return runtime.kill_switch.status()


@app.post("/api/risk/kill-switch/reset", dependencies=[Depends(_require_token)])
async def api_kill_reset():
    runtime.kill_switch.reset()
    return runtime.kill_switch.status()


# ==========================================================================
# Autopilot
# ==========================================================================
@app.get("/api/autopilot/status", dependencies=[Depends(_require_token)])
async def api_autopilot_status():
    return runtime.autopilot.status()


@app.post("/api/autopilot/start", dependencies=[Depends(_require_token)])
async def api_autopilot_start():
    return runtime.autopilot.start()


@app.post("/api/autopilot/stop", dependencies=[Depends(_require_token)])
async def api_autopilot_stop(reason: str = "user"):
    return runtime.autopilot.stop(reason)


class IntervalUpdate(BaseModel):
    interval_seconds: int = Field(ge=30, le=3600)


@app.put("/api/autopilot/interval", dependencies=[Depends(_require_token)])
async def api_autopilot_interval(payload: IntervalUpdate):
    runtime.autopilot.set_interval(payload.interval_seconds)
    settings.autopilot_interval_seconds = payload.interval_seconds
    _persist_env()
    return {"ok": True, "interval_seconds": payload.interval_seconds}


# ==========================================================================
# Manual orders and pending confirmations
# ==========================================================================
class OrderPayload(BaseModel):
    symbol: str
    exchange: str = "NSE"
    side: str        # BUY | SELL
    quantity: int
    order_type: str = "MARKET"
    product: str = "CNC"
    price: Optional[float] = None
    trigger_price: Optional[float] = None
    reason: str = "manual UI order"


@app.post("/api/orders", dependencies=[Depends(_require_token)])
async def api_place_order(payload: OrderPayload):
    from backend.brokers.base import (
        Exchange, OrderRequest, OrderType, ProductType, TransactionType, Validity,
    )
    req = OrderRequest(
        symbol=payload.symbol.upper(),
        exchange=Exchange(payload.exchange.upper()),
        transaction_type=TransactionType(payload.side.upper()),
        quantity=int(payload.quantity),
        order_type=OrderType(payload.order_type.upper()),
        product=ProductType(payload.product.upper()),
        price=payload.price, trigger_price=payload.trigger_price,
        validity=Validity.DAY,
        client_order_id=f"ui-{int(time.time())}",
        reason=payload.reason[:400],
    )
    return runtime.submit_order(req, source="ui")


@app.get("/api/orders/pending", dependencies=[Depends(_require_token)])
async def api_pending_orders():
    return runtime.list_pending_orders()


@app.post("/api/orders/pending/{pid}/confirm", dependencies=[Depends(_require_token)])
async def api_confirm_pending(pid: str):
    return runtime.confirm_pending_order(pid)


@app.delete("/api/orders/pending/{pid}", dependencies=[Depends(_require_token)])
async def api_dismiss_pending(pid: str):
    return runtime.cancel_pending_order(pid)


@app.delete("/api/orders/{order_id}", dependencies=[Depends(_require_token)])
async def api_cancel_order(order_id: str):
    try:
        return {"ok": True, "order_id": runtime.broker.cancel_order(order_id)}
    except Exception as e:
        raise HTTPException(400, str(e))


# ==========================================================================
# Chat  (SSE)
# ==========================================================================
@app.post("/api/chat/sessions", dependencies=[Depends(_require_token)])
async def new_session(title: str = "New chat"):
    sid = "s_" + secrets.token_hex(8)
    runtime.store.create_chat_session(sid, title=title)
    return {"session_id": sid, "title": title}


@app.get("/api/chat/sessions", dependencies=[Depends(_require_token)])
async def list_sessions():
    return runtime.store.list_chat_sessions()


@app.get("/api/chat/sessions/{sid}", dependencies=[Depends(_require_token)])
async def get_session(sid: str):
    return {"messages": runtime.store.get_chat_history(sid)}


@app.delete("/api/chat/sessions/{sid}", dependencies=[Depends(_require_token)])
async def delete_session(sid: str):
    runtime.store.delete_chat_session(sid)
    return {"ok": True}


@app.post("/api/chat/sse-ticket", dependencies=[Depends(_require_token)])
async def issue_sse_ticket():
    ticket = secrets.token_urlsafe(24)
    _sse_tickets[ticket] = time.time() + 60          # 60s TTL, single-use
    return {"ticket": ticket, "ttl_seconds": 60}


class ChatMessage(BaseModel):
    message: str


@app.post("/api/chat/sessions/{sid}/send", dependencies=[Depends(_require_token)])
async def send_chat_stream(sid: str, payload: ChatMessage, ticket: str = ""):
    """Non-streaming send is not supported; use /stream with the ticket."""
    raise HTTPException(400, "Use GET /api/chat/sessions/{sid}/stream?ticket=...&message=... for SSE")


@app.get("/api/chat/sessions/{sid}/stream")
async def chat_stream(sid: str, request: Request,
                      message: str = Query(...), ticket: str = Query("")):
    _require_sse_auth(request)
    if not settings.llm_api_key and settings.llm_provider.lower() != "ollama":
        raise HTTPException(
            400,
            "LLM API key not configured — set LLM_API_KEY in .env or environment variables.",
        )

    from backend.agent.loop import run_agent_turn

    runtime.store.create_chat_session(sid)

    async def event_gen():
        queue: asyncio.Queue = asyncio.Queue()

        def _runner():
            try:
                for ev in run_agent_turn(runtime.llm, runtime, sid, message,
                                          max_iterations=settings.llm_max_iterations):
                    queue.put_nowait(ev)
            except Exception as e:
                queue.put_nowait({"type": "error", "message": str(e)})
            queue.put_nowait(None)

        loop = asyncio.get_event_loop()
        loop.run_in_executor(None, _runner)

        while True:
            ev = await queue.get()
            if ev is None:
                yield {"event": "end", "data": "{}"}
                break
            if await request.is_disconnected():
                break
            yield {"event": ev.get("type", "message"), "data": json.dumps(ev, default=str)}

    return EventSourceResponse(event_gen())


# ==========================================================================
# Static SPA serving (production / Docker / cloud deploy)
# ==========================================================================
_FRONTEND_DIST = APP_DIR / "frontend" / "dist"
if _FRONTEND_DIST.is_dir():
    _assets_dir = _FRONTEND_DIST / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        candidate = (_FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(_FRONTEND_DIST.resolve()):
            return FileResponse(str(candidate))
        return FileResponse(str(_FRONTEND_DIST / "index.html"))
