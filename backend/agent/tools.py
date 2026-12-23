"""Agent tools — the whitelisted actions the LLM may invoke.

Every tool is a pure function of (args, app_context). No eval/exec/subprocess/
file writes outside data/ are exposed. Trade-placement tools DO NOT bypass the
risk engine — they call submit_order() on the runtime, which runs the same
guards as manual orders.

Categories:
  market_data      -> quote / historical / indicators
  research         -> news headlines (via yfinance-only, no third-party proxy)
  analysis         -> compute_indicator / suggest_indicator_settings
  strategy         -> validate/backtest/save/load strategy specs
  book             -> holdings, positions, orders, PnL
  trading          -> propose_order (paper OR after mandate confirmation, live)

Web browsing and shell execution are intentionally omitted — the LLM cannot
reach the network directly from within the tool set.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
from typing import Any, Callable

log = logging.getLogger(__name__)


class ToolResult(dict):
    """Uniform tool return shape. `ok=False` puts the tool in an error state
    (visible to the LLM as JSON) but does not raise, so the loop continues."""

    @classmethod
    def ok(cls, **data): return cls({"ok": True, **data})

    @classmethod
    def err(cls, message: str, **data): return cls({"ok": False, "error": message, **data})


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------
_TOOLS: dict[str, dict] = {}


def tool(name: str, description: str, parameters: dict,
         readonly: bool = True, dangerous: bool = False):
    def wrap(fn: Callable[..., ToolResult]):
        _TOOLS[name] = {
            "spec": {
                "type": "function",
                "function": {"name": name, "description": description,
                             "parameters": parameters},
            },
            "fn": fn, "readonly": readonly, "dangerous": dangerous,
        }
        return fn
    return wrap


def all_tool_specs() -> list[dict]:
    return [t["spec"] for t in _TOOLS.values()]


def call_tool(name: str, arguments: dict, ctx) -> ToolResult:
    if name not in _TOOLS:
        return ToolResult.err(f"Unknown tool '{name}'")
    try:
        return _TOOLS[name]["fn"](arguments or {}, ctx)
    except Exception as e:
        log.exception("Tool %s crashed", name)
        return ToolResult.err(f"{type(e).__name__}: {e}")


def is_readonly(name: str) -> bool:
    return _TOOLS.get(name, {}).get("readonly", True)


def is_dangerous(name: str) -> bool:
    return _TOOLS.get(name, {}).get("dangerous", False)


# ==========================================================================
# Market data
# ==========================================================================

@tool("get_quote",
      "Fetch the latest quote for one symbol (last_price, day OHLC, bid/ask if available).",
      {"type": "object", "properties": {
          "symbol": {"type": "string", "description": "NSE tradingsymbol, e.g. RELIANCE"},
          "exchange": {"type": "string", "enum": ["NSE", "BSE"], "default": "NSE"},
      }, "required": ["symbol"]})
def _get_quote(args, ctx):
    q = ctx.data.quote(args["symbol"], args.get("exchange", "NSE"))
    return ToolResult.ok(quote={
        "symbol": q.symbol, "exchange": q.exchange, "last_price": q.last_price,
        "open": q.open, "high": q.high, "low": q.low, "prev_close": q.close,
        "volume": q.volume, "upper_circuit": q.upper_circuit,
        "lower_circuit": q.lower_circuit,
        "bid": q.bid, "ask": q.ask,
    })


@tool("get_historical_ohlcv",
      "Fetch historical OHLCV candles. Default lookback=180 days, interval=day.",
      {"type": "object", "properties": {
          "symbol": {"type": "string"},
          "exchange": {"type": "string", "enum": ["NSE", "BSE"], "default": "NSE"},
          "interval": {"type": "string",
                       "enum": ["minute", "5minute", "15minute", "60minute", "day"],
                       "default": "day"},
          "days": {"type": "integer", "default": 180, "minimum": 1, "maximum": 1825},
      }, "required": ["symbol"]})
def _get_historical(args, ctx):
    days = int(args.get("days", 180))
    interval = args.get("interval", "day")
    to_dt = _dt.datetime.now()
    from_dt = to_dt - _dt.timedelta(days=days)
    df = ctx.data.historical(args["symbol"], args.get("exchange", "NSE"),
                             interval, from_dt, to_dt)
    if df.empty:
        return ToolResult.err(f"No data for {args['symbol']}")
    rows = df.tail(500)   # cap what we return to the LLM
    summary = {
        "bars": len(df), "returned": len(rows),
        "first": rows.index[0].isoformat(), "last": rows.index[-1].isoformat(),
        "close_first": float(rows["close"].iloc[0]),
        "close_last": float(rows["close"].iloc[-1]),
        "return_pct": round((rows["close"].iloc[-1] / rows["close"].iloc[0] - 1) * 100, 2),
        "high": float(df["high"].max()), "low": float(df["low"].min()),
    }
    tail = [{"ts": idx.isoformat(), "o": round(r.open, 2), "h": round(r.high, 2),
             "l": round(r.low, 2), "c": round(r.close, 2), "v": int(r.volume)}
            for idx, r in rows.tail(30).iterrows()]
    return ToolResult.ok(summary=summary, last_30_bars=tail)


@tool("compute_indicators",
      "Compute one or more technical indicators for a symbol. Returns latest value(s).",
      {"type": "object", "properties": {
          "symbol": {"type": "string"},
          "exchange": {"type": "string", "enum": ["NSE", "BSE"], "default": "NSE"},
          "days": {"type": "integer", "default": 180},
          "indicators": {"type": "array", "items": {"type": "object", "properties": {
              "name": {"type": "string",
                       "description": "sma|ema|rsi|macd|bollinger|atr|adx|supertrend|"
                                      "stochastic|vwap|obv|mfi|donchian|hvol|volume_spike|"
                                      "momentum|w52high|amihud|williams_r|cci"},
              "params": {"type": "object"},
          }, "required": ["name"]}},
      }, "required": ["symbol", "indicators"]})
def _compute_indicators(args, ctx):
    from backend.data.indicators import compute_indicator
    to_dt = _dt.datetime.now()
    from_dt = to_dt - _dt.timedelta(days=int(args.get("days", 180)))
    df = ctx.data.historical(args["symbol"], args.get("exchange", "NSE"),
                             "day", from_dt, to_dt)
    if df.empty:
        return ToolResult.err(f"No data for {args['symbol']}")
    out = {}
    for spec in args["indicators"]:
        try:
            res = compute_indicator(df, spec["name"], **(spec.get("params") or {}))
            last = res.iloc[-1].dropna().to_dict()
            out[spec["name"]] = {k: round(float(v), 4) for k, v in last.items()}
        except Exception as e:
            out[spec["name"]] = {"error": str(e)}
    return ToolResult.ok(as_of=df.index[-1].isoformat(),
                         close=float(df["close"].iloc[-1]), indicators=out)


@tool("scan_universe",
      "Rank a universe of symbols by a metric. Use for finding candidates.",
      {"type": "object", "properties": {
          "symbols": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 50},
          "metric": {"type": "string",
                     "enum": ["rsi", "roc_20d", "roc_60d", "distance_from_52w_high",
                              "atr_pct", "volume_spike"]},
          "top_n": {"type": "integer", "default": 10, "minimum": 1, "maximum": 30},
      }, "required": ["symbols", "metric"]})
def _scan_universe(args, ctx):
    from backend.data.indicators import (
        rsi, roc, atr, volume_spike, week52_high_proximity,
    )
    to_dt = _dt.datetime.now()
    from_dt = to_dt - _dt.timedelta(days=400)
    results = []
    metric = args["metric"]
    for sym in args["symbols"][:50]:
        try:
            df = ctx.data.historical(sym, "NSE", "day", from_dt, to_dt)
            if len(df) < 50:
                continue
            close = df["close"]
            if metric == "rsi":
                val = float(rsi(close, 14).iloc[-1])
            elif metric == "roc_20d":
                val = float(roc(close, 20).iloc[-1])
            elif metric == "roc_60d":
                val = float(roc(close, 60).iloc[-1])
            elif metric == "distance_from_52w_high":
                val = float((week52_high_proximity(close) - 1.0).iloc[-1] * 100)
            elif metric == "atr_pct":
                val = float(atr(df, 14).iloc[-1] / close.iloc[-1] * 100)
            elif metric == "volume_spike":
                val = float(volume_spike(df, 20).iloc[-1])
            else:
                continue
            results.append({"symbol": sym, "value": round(val, 3),
                            "close": round(float(close.iloc[-1]), 2)})
        except Exception as e:
            log.debug("scan skipped %s: %s", sym, e)
    reverse = metric != "distance_from_52w_high"   # closer to 52w-high = smaller |val|
    results.sort(key=lambda x: x["value"], reverse=reverse)
    return ToolResult.ok(metric=metric,
                         ranked=results[:int(args.get("top_n", 10))])


# ==========================================================================
# Strategy
# ==========================================================================

@tool("validate_strategy",
      "Parse and validate a StrategySpec JSON. Returns a description if valid.",
      {"type": "object", "properties": {
          "spec": {"type": "object", "description": "Full StrategySpec JSON"},
      }, "required": ["spec"]})
def _validate_strategy(args, ctx):
    from backend.strategies.spec import StrategySpec
    try:
        s = StrategySpec.model_validate(args["spec"])
        return ToolResult.ok(valid=True, description=s.describe(),
                             param_count=s.param_count())
    except Exception as e:
        return ToolResult.err(f"Invalid strategy: {e}", valid=False)


@tool("backtest_strategy",
      "Run a backtest for a StrategySpec on historical data. "
      "Returns metrics + trade summary; the full result is stored server-side.",
      {"type": "object", "properties": {
          "spec": {"type": "object"},
          "from_date": {"type": "string", "description": "YYYY-MM-DD"},
          "to_date": {"type": "string", "description": "YYYY-MM-DD"},
          "initial_capital": {"type": "number", "default": 1_000_000},
      }, "required": ["spec"]})
def _backtest(args, ctx):
    from backend.strategies.spec import StrategySpec
    try:
        spec = StrategySpec.model_validate(args["spec"])
    except Exception as e:
        return ToolResult.err(f"Invalid strategy: {e}")
    to_date = _dt.datetime.fromisoformat(args["to_date"]) if args.get("to_date") else _dt.datetime.now()
    from_date = (_dt.datetime.fromisoformat(args["from_date"]) if args.get("from_date")
                 else to_date - _dt.timedelta(days=365 * 2))
    initial_capital = float(args.get("initial_capital", 1_000_000))
    result = ctx.backtester.run(spec, from_date, to_date, initial_capital)
    ctx.last_backtest = result           # UI can fetch full result
    return ToolResult.ok(
        strategy=spec.name, metrics=result.metrics.as_dict(),
        warnings=result.warnings, num_trades=len(result.trades),
        num_symbols=len(result.universe),
        best_trade=max([t.pnl for t in result.trades], default=0.0),
        worst_trade=min([t.pnl for t in result.trades], default=0.0),
    )


@tool("save_strategy",
      "Save a strategy spec under a name for later use / autopilot activation.",
      {"type": "object", "properties": {
          "name": {"type": "string"}, "spec": {"type": "object"},
      }, "required": ["name", "spec"]},
      readonly=False)
def _save_strategy(args, ctx):
    from backend.strategies.spec import StrategySpec
    spec = StrategySpec.model_validate(args["spec"])
    ctx.store.save_strategy(args["name"], spec.model_dump_json())
    return ToolResult.ok(saved=args["name"])


@tool("list_strategies", "List saved strategies.",
      {"type": "object", "properties": {}})
def _list_strategies(args, ctx):
    return ToolResult.ok(strategies=ctx.store.list_strategies())


# ==========================================================================
# Book / accounts
# ==========================================================================

@tool("get_holdings", "Current long-term (delivery) holdings.",
      {"type": "object", "properties": {}})
def _get_holdings(args, ctx):
    hs = ctx.broker.holdings()
    return ToolResult.ok(count=len(hs), total_value=sum(h.current_value for h in hs),
                         total_pnl=sum(h.pnl for h in hs),
                         holdings=[{
                             "symbol": h.symbol, "qty": h.quantity,
                             "avg_price": h.average_price, "ltp": h.last_price,
                             "pnl": h.pnl, "value": h.current_value,
                         } for h in hs])


@tool("get_positions", "Current intraday positions.",
      {"type": "object", "properties": {}})
def _get_positions(args, ctx):
    ps = ctx.broker.positions()
    return ToolResult.ok(count=len(ps),
                         positions=[{
                             "symbol": p.symbol, "qty": p.quantity,
                             "avg_price": p.average_price, "ltp": p.last_price,
                             "pnl": p.pnl, "product": p.product,
                         } for p in ps])


@tool("get_margins", "Available cash and used margin.",
      {"type": "object", "properties": {}})
def _get_margins(args, ctx):
    m = ctx.broker.margins()
    return ToolResult.ok(available_cash=m.available_cash, used_margin=m.used_margin,
                         total_equity=m.total_equity, broker=ctx.broker.name,
                         is_paper=ctx.broker.is_paper)


@tool("get_recent_trades", "Recent trade journal (paper + live).",
      {"type": "object", "properties": {"limit": {"type": "integer", "default": 20}}})
def _recent_trades(args, ctx):
    return ToolResult.ok(trades=ctx.store.list_trades(limit=int(args.get("limit", 20))))


@tool("get_daily_stats", "Today's PnL, order count, streak.",
      {"type": "object", "properties": {}})
def _day_stats(args, ctx):
    return ToolResult.ok(**ctx.store.day_stats(ctx.broker.name))


# ==========================================================================
# Trading (goes through risk engine ALWAYS)
# ==========================================================================

@tool("propose_order",
      "Propose an order. In paper mode it will be sent immediately after risk "
      "checks. In live mode it is queued for UI confirmation UNLESS a valid, "
      "consent-signed mandate covers it and require_confirmation is false. "
      "The LLM never sees a raw broker; only the risk engine does.",
      {"type": "object", "properties": {
          "symbol": {"type": "string"},
          "exchange": {"type": "string", "enum": ["NSE", "BSE"], "default": "NSE"},
          "side": {"type": "string", "enum": ["BUY", "SELL"]},
          "quantity": {"type": "integer", "minimum": 1},
          "order_type": {"type": "string",
                         "enum": ["MARKET", "LIMIT", "SL", "SL-M"],
                         "default": "MARKET"},
          "product": {"type": "string", "enum": ["CNC", "MIS"], "default": "CNC"},
          "price": {"type": "number"},
          "trigger_price": {"type": "number"},
          "reason": {"type": "string", "description": "Trade rationale (journal)"},
      }, "required": ["symbol", "side", "quantity", "reason"]},
      readonly=False, dangerous=True)
def _propose_order(args, ctx):
    from backend.brokers.base import (
        Exchange, OrderRequest, OrderType, ProductType, TransactionType, Validity
    )
    req = OrderRequest(
        symbol=args["symbol"].upper(),
        exchange=Exchange(args.get("exchange", "NSE")),
        transaction_type=TransactionType(args["side"]),
        quantity=int(args["quantity"]),
        order_type=OrderType(args.get("order_type", "MARKET")),
        product=ProductType(args.get("product", "CNC")),
        price=args.get("price"), trigger_price=args.get("trigger_price"),
        validity=Validity.DAY, client_order_id=f"agent-{int(_dt.datetime.now().timestamp())}",
        reason=str(args.get("reason", "agent proposed"))[:400],
    )
    return ToolResult.ok(**ctx.submit_order(req, source="agent"))


@tool("cancel_pending_order", "Cancel a pending order by id.",
      {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
      readonly=False, dangerous=True)
def _cancel_order(args, ctx):
    try:
        oid = ctx.broker.cancel_order(args["order_id"])
        ctx.store.record_autopilot("cancel", {"order_id": oid, "source": "agent"})
        return ToolResult.ok(cancelled=oid)
    except Exception as e:
        return ToolResult.err(str(e))


# ==========================================================================
# News (yfinance-only; no third-party proxies)
# ==========================================================================

@tool("get_symbol_news",
      "Recent news headlines for a symbol via yfinance. No external proxy is used.",
      {"type": "object", "properties": {
          "symbol": {"type": "string"},
          "exchange": {"type": "string", "enum": ["NSE", "BSE"], "default": "NSE"},
          "limit": {"type": "integer", "default": 8, "maximum": 20},
      }, "required": ["symbol"]})
def _news(args, ctx):
    try:
        import yfinance as yf
    except ImportError:
        return ToolResult.err("yfinance not installed")
    from backend.data.market_data import _yf_symbol
    ticker = _yf_symbol(args["symbol"], args.get("exchange", "NSE"))
    try:
        news = yf.Ticker(ticker).news or []
    except Exception as e:
        return ToolResult.err(f"news fetch failed: {e}")
    from backend.agent.sanitize import scrub
    out = []
    for n in news[: int(args.get("limit", 8))]:
        title = n.get("title", "")
        publisher = n.get("publisher", "")
        title_clean, flags = scrub(title, max_len=300)
        out.append({
            "title": title_clean, "publisher": publisher,
            "link": n.get("link", ""),
            "published_at": n.get("providerPublishTime"),
            "sanitized": bool(flags),
        })
    return ToolResult.ok(count=len(out), headlines=out,
                         note="Titles were passed through a prompt-injection scrubber.")
