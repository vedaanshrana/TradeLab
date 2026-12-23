"""Bar-by-bar backtest engine for StrategySpec.

Design principles:
- No look-ahead. Signals computed on bar t only trigger trades AT bar t+1's open.
- Realistic Indian costs via backtest/costs.py (STT/exchange/SEBI/stamp/GST/DP/brokerage).
- Same rule engine as live autopilot (backend/strategies/rules.py) — no divergence.
- Deterministic: no random draws; identical inputs -> identical output.
- Defensive: bad strategies produce bad metrics, never crashes.
- T+1 for delivery products (CNC): a bought share can be sold ONLY starting the
  next trading day. Intraday (MIS) can be sold same-day.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional

import pandas as pd

from backend.backtest.costs import CostConfig, ZERODHA_PLAN, transaction_cost
from backend.backtest.metrics import Metrics, compute_metrics, overfit_warnings
from backend.data.indicators import atr
from backend.strategies.rules import evaluate_signals
from backend.strategies.spec import StrategySpec

log = logging.getLogger(__name__)


@dataclass
class Trade:
    symbol: str
    entry_ts: datetime
    entry_price: float
    exit_ts: Optional[datetime] = None
    exit_price: Optional[float] = None
    quantity: int = 0
    pnl: float = 0.0
    pnl_pct: float = 0.0
    exit_reason: str = ""
    costs: float = 0.0
    holding_bars: int = 0


@dataclass
class BacktestResult:
    strategy_name: str
    from_ts: datetime
    to_ts: datetime
    initial_capital: float
    equity_curve: list[dict] = field(default_factory=list)     # [{ts, equity}]
    trades: list[Trade] = field(default_factory=list)
    metrics: Metrics = field(default_factory=Metrics)
    warnings: list[str] = field(default_factory=list)
    universe: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "strategy_name": self.strategy_name,
            "from_ts": self.from_ts.isoformat(),
            "to_ts": self.to_ts.isoformat(),
            "initial_capital": self.initial_capital,
            "universe": self.universe,
            "equity_curve": self.equity_curve,
            "trades": [asdict(t) | {
                "entry_ts": t.entry_ts.isoformat() if t.entry_ts else None,
                "exit_ts": t.exit_ts.isoformat() if t.exit_ts else None,
            } for t in self.trades],
            "metrics": self.metrics.as_dict(),
            "warnings": self.warnings,
        }


class BacktestEngine:
    def __init__(self, data_provider, cost_cfg: Optional[CostConfig] = None):
        self._data = data_provider
        self._cost = cost_cfg or CostConfig(brokerage=ZERODHA_PLAN)

    def run(self, spec: StrategySpec, from_dt: datetime, to_dt: datetime,
            initial_capital: float = 1_000_000.0) -> BacktestResult:
        result = BacktestResult(
            strategy_name=spec.name, from_ts=from_dt, to_ts=to_dt,
            initial_capital=initial_capital, universe=list(spec.universe),
        )
        panels = self._load_universe(spec, from_dt, to_dt)
        if not panels:
            result.warnings.append("No data loaded for any universe symbol.")
            return result

        signals = {sym: evaluate_signals(spec, df) for sym, df in panels.items()}
        atrs = {sym: atr(df, 14) for sym, df in panels.items()}

        # aligned timestamp axis (union of all symbols, sorted)
        all_ts = sorted(set().union(*(df.index for df in panels.values())))
        cash = float(initial_capital)
        positions: dict[str, dict] = {}   # symbol -> {qty, entry_price, entry_ts, entry_atr, entry_idx, product, high_since_entry}
        total_costs = 0.0
        total_traded_value = 0.0
        bars_in_market = 0
        intraday = spec.product == "MIS"
        equity_history: list[dict] = []

        pending_entries: list[tuple[str, dict]] = []      # queued for next bar's open
        pending_exits: list[tuple[str, str]] = []         # (symbol, reason)

        for ts_idx, ts in enumerate(all_ts):
            # -------- fill queued orders at THIS bar's open (no look-ahead) --
            for sym, req in pending_entries:
                bar = panels[sym].loc[ts] if ts in panels[sym].index else None
                if bar is None:
                    continue
                fill_price = float(bar["open"]) * (1 + self._cost.slippage_pct)
                qty = req["qty"]
                cost = transaction_cost(fill_price, qty, "BUY", intraday,
                                        spec.exchange, self._cost).total
                required = fill_price * qty + cost
                if required > cash:
                    continue           # under-margin — silently skip (real broker would reject)
                cash -= required
                total_costs += cost
                total_traded_value += fill_price * qty
                positions[sym] = {
                    "qty": qty, "entry_price": fill_price, "entry_ts": ts,
                    "entry_atr": float(atrs[sym].get(req["signal_ts"], 0.0) or 0.0),
                    "entry_idx": ts_idx, "high_since_entry": fill_price,
                }
            pending_entries.clear()

            for sym, reason in pending_exits:
                bar = panels[sym].loc[ts] if ts in panels[sym].index else None
                if bar is None or sym not in positions:
                    continue
                pos = positions[sym]
                fill_price = float(bar["open"]) * (1 - self._cost.slippage_pct)
                self._close(sym, pos, fill_price, ts, reason, spec, intraday,
                            result.trades, ts_idx)
                proceeds = fill_price * pos["qty"]
                exit_cost = transaction_cost(fill_price, pos["qty"], "SELL",
                                             intraday, spec.exchange, self._cost).total
                cash += proceeds - exit_cost
                total_costs += exit_cost
                total_traded_value += proceeds
                del positions[sym]
            pending_exits.clear()

            # ------ evaluate exit rules on CLOSED bar for open positions -----
            for sym in list(positions):
                if ts not in panels[sym].index:
                    continue
                pos = positions[sym]
                bar = panels[sym].loc[ts]
                px = float(bar["close"])
                pos["high_since_entry"] = max(pos["high_since_entry"], float(bar["high"]))
                # T+1: delivery positions cannot sell same-day
                if not intraday and pos["entry_ts"] == ts:
                    continue
                reason = self._check_exit(spec, sym, pos, bar, ts, signals)
                if reason and not intraday and spec.time_stop_bars:
                    pass
                if not reason and intraday and ts_idx > 0:
                    # force intraday square-off at last bar of the day (approximate: last bar overall)
                    if ts_idx == len(all_ts) - 1:
                        reason = "eod_squareoff"
                if reason:
                    pending_exits.append((sym, reason))

            # ---------- evaluate entries; queue for NEXT bar open -----------
            open_count = len(positions) + len(pending_entries)
            if open_count < spec.max_positions:
                for sym, sig_df in signals.items():
                    if sym in positions or any(s == sym for s, _ in pending_entries):
                        continue
                    if ts not in sig_df.index or not bool(sig_df.loc[ts, "entry"]):
                        continue
                    price_hint = float(panels[sym].loc[ts, "close"])
                    if price_hint < 20:      # min-price guard (penny stocks)
                        continue
                    qty = self._size(spec, cash + self._book_value(positions, panels, ts),
                                     price_hint, float(atrs[sym].get(ts, 0.0) or 0.0))
                    if qty <= 0:
                        continue
                    pending_entries.append((sym, {"qty": qty, "signal_ts": ts}))
                    if len(positions) + len(pending_entries) >= spec.max_positions:
                        break

            # -------- mark-to-market for equity curve -----------------------
            mtm = cash
            for sym, pos in positions.items():
                if ts in panels[sym].index:
                    mtm += float(panels[sym].loc[ts, "close"]) * pos["qty"]
                else:
                    mtm += pos["entry_price"] * pos["qty"]
            bars_in_market += 1 if positions else 0
            equity_history.append({"ts": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                                   "equity": round(mtm, 2)})

        # end-of-backtest: force-close remaining positions at last close
        if positions and all_ts:
            last_ts = all_ts[-1]
            for sym, pos in list(positions.items()):
                if last_ts in panels[sym].index:
                    px = float(panels[sym].loc[last_ts, "close"])
                    self._close(sym, pos, px, last_ts, "end_of_backtest", spec,
                                intraday, result.trades, len(all_ts) - 1)
                    exit_cost = transaction_cost(px, pos["qty"], "SELL", intraday,
                                                 spec.exchange, self._cost).total
                    cash += px * pos["qty"] - exit_cost
                    total_costs += exit_cost
                    total_traded_value += px * pos["qty"]

        equity = pd.Series([e["equity"] for e in equity_history],
                           index=pd.to_datetime([e["ts"] for e in equity_history]))
        pnls = [t.pnl for t in result.trades]
        result.metrics = compute_metrics(
            equity, pnls, total_costs=total_costs,
            total_traded_value=total_traded_value, bars_in_market=bars_in_market,
        )
        result.equity_curve = equity_history
        result.warnings.extend(overfit_warnings(result.metrics, spec.param_count()))
        return result

    # ==================================================================
    # internals
    # ==================================================================
    def _load_universe(self, spec: StrategySpec, from_dt, to_dt) -> dict[str, pd.DataFrame]:
        out: dict[str, pd.DataFrame] = {}
        for sym in spec.universe:
            try:
                df = self._data.historical(sym, spec.exchange, spec.interval, from_dt, to_dt)
                if len(df) >= 30:                # need warmup for indicators
                    out[sym] = df
                else:
                    log.info("Skipping %s — only %d bars", sym, len(df))
            except Exception as e:
                log.warning("Data load failed for %s: %s", sym, e)
        return out

    def _size(self, spec: StrategySpec, equity: float, price: float, current_atr: float) -> int:
        cfg = spec.position_sizing
        max_val = equity * (cfg.max_position_value_pct / 100.0)
        if cfg.mode == "fixed_qty":
            return max(0, cfg.fixed_qty)
        if cfg.mode == "fixed_value":
            return max(0, int(min(cfg.fixed_value, max_val) // price))
        if cfg.mode == "equal_weight":
            per = equity / max(spec.max_positions, 1)
            return max(0, int(min(per, max_val) // price))
        # risk_pct: risk = 1% of equity; stop_distance = 2 * ATR
        risk_rupees = equity * (cfg.risk_pct / 100.0)
        stop_dist = max(current_atr * cfg.atr_stop_mult, price * 0.005)  # 0.5% floor
        raw_qty = int(risk_rupees / stop_dist)
        capped_qty = int(max_val // price)
        return max(0, min(raw_qty, capped_qty))

    def _check_exit(self, spec: StrategySpec, sym: str, pos: dict, bar,
                    ts, signals: dict[str, pd.DataFrame]) -> str:
        close = float(bar["close"])
        entry = pos["entry_price"]
        if spec.stop_loss_pct and close <= entry * (1 - spec.stop_loss_pct / 100.0):
            return "stop_loss"
        if spec.take_profit_pct and close >= entry * (1 + spec.take_profit_pct / 100.0):
            return "take_profit"
        if spec.trailing_stop_atr and pos.get("entry_atr", 0) > 0:
            trail = pos["high_since_entry"] - pos["entry_atr"] * spec.trailing_stop_atr
            if close <= trail:
                return "trailing_stop"
        if spec.time_stop_bars and (signals[sym].index.get_loc(ts) - pos["entry_idx"]) >= spec.time_stop_bars:
            return "time_stop"
        if ts in signals[sym].index and bool(signals[sym].loc[ts, "exit"]):
            return "signal_exit"
        return ""

    def _close(self, sym: str, pos: dict, fill_price: float, ts, reason: str,
               spec: StrategySpec, intraday: bool, trades: list[Trade], ts_idx: int) -> None:
        qty = pos["qty"]
        entry = pos["entry_price"]
        gross = (fill_price - entry) * qty
        buy_cost = transaction_cost(entry, qty, "BUY", intraday, spec.exchange, self._cost).total
        sell_cost = transaction_cost(fill_price, qty, "SELL", intraday, spec.exchange, self._cost).total
        net = gross - buy_cost - sell_cost
        trades.append(Trade(
            symbol=sym, entry_ts=pos["entry_ts"], entry_price=entry,
            exit_ts=ts, exit_price=fill_price, quantity=qty,
            pnl=round(net, 2), pnl_pct=round(net / (entry * qty) * 100.0, 4),
            exit_reason=reason, costs=round(buy_cost + sell_cost, 2),
            holding_bars=ts_idx - pos["entry_idx"],
        ))

    @staticmethod
    def _book_value(positions: dict, panels: dict, ts) -> float:
        val = 0.0
        for sym, pos in positions.items():
            if ts in panels[sym].index:
                val += float(panels[sym].loc[ts, "close"]) * pos["qty"]
            else:
                val += pos["entry_price"] * pos["qty"]
        return val
