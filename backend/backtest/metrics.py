"""Backtest performance metrics.

All functions accept an equity curve (pd.Series indexed by timestamp, values =
portfolio value in rupees) and/or a trade list, and are defensive about edge
cases (empty series, zero variance, negative equity) — a bad strategy must
produce bad numbers, never a crash.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _periods_per_year(equity: pd.Series) -> float:
    """Infer annualization factor from the index spacing."""
    if len(equity) < 3 or not isinstance(equity.index, pd.DatetimeIndex):
        return TRADING_DAYS
    median_gap = equity.index.to_series().diff().dropna().median()
    seconds = max(median_gap.total_seconds(), 1.0)
    if seconds >= 6 * 3600:            # daily or coarser
        return TRADING_DAYS
    # intraday: NSE session is 6.25h = 22500s
    bars_per_day = max(22500.0 / seconds, 1.0)
    return bars_per_day * TRADING_DAYS


@dataclass
class Metrics:
    start_value: float = 0.0
    end_value: float = 0.0
    total_return_pct: float = 0.0
    cagr_pct: float = 0.0
    sharpe: float = 0.0
    sortino: float = 0.0
    calmar: float = 0.0
    max_drawdown_pct: float = 0.0
    max_drawdown_days: int = 0
    volatility_pct: float = 0.0
    num_trades: int = 0
    win_rate_pct: float = 0.0
    profit_factor: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    expectancy: float = 0.0
    total_costs: float = 0.0
    turnover_ratio: float = 0.0
    exposure_pct: float = 0.0
    best_trade: float = 0.0
    worst_trade: float = 0.0
    max_consecutive_losses: int = 0

    def as_dict(self) -> dict:
        return {k: (round(v, 4) if isinstance(v, float) else v)
                for k, v in asdict(self).items()}


def max_drawdown(equity: pd.Series) -> tuple[float, int]:
    """Returns (max drawdown as negative fraction, longest drawdown in days)."""
    if equity.empty:
        return 0.0, 0
    peak = equity.cummax()
    # guard: if peak hits <= 0 (blown-up account), clamp to avoid div-by-zero
    dd = (equity - peak) / peak.where(peak > 0, np.nan)
    mdd = float(dd.min()) if not dd.dropna().empty else 0.0

    dd_days = 0
    if isinstance(equity.index, pd.DatetimeIndex) and not dd.dropna().empty:
        underwater = dd < 0
        if underwater.any():
            groups = (~underwater).cumsum()[underwater]
            if len(groups) > 0:
                spans = equity.index.to_series()[underwater].groupby(groups).agg(["min", "max"])
                dd_days = int((spans["max"] - spans["min"]).max().days)
    return mdd, dd_days


def sharpe_ratio(returns: pd.Series, periods_per_year: float, risk_free_annual: float = 0.065) -> float:
    """Risk-free default 6.5% ~ Indian T-bill yield; configurable upstream."""
    if len(returns) < 2:
        return 0.0
    rf_per_period = (1 + risk_free_annual) ** (1 / periods_per_year) - 1
    excess = returns - rf_per_period
    std = float(excess.std(ddof=1))
    if std == 0 or math.isnan(std):
        return 0.0
    return float(excess.mean() / std * math.sqrt(periods_per_year))


def sortino_ratio(returns: pd.Series, periods_per_year: float, risk_free_annual: float = 0.065) -> float:
    if len(returns) < 2:
        return 0.0
    rf_per_period = (1 + risk_free_annual) ** (1 / periods_per_year) - 1
    excess = returns - rf_per_period
    downside = excess[excess < 0]
    if len(downside) == 0:
        return float("inf") if excess.mean() > 0 else 0.0
    dstd = float(np.sqrt((downside ** 2).mean()))
    if dstd == 0:
        return 0.0
    return float(excess.mean() / dstd * math.sqrt(periods_per_year))


def compute_metrics(
    equity: pd.Series,
    trade_pnls: list[float] | None = None,
    total_costs: float = 0.0,
    total_traded_value: float = 0.0,
    bars_in_market: int = 0,
    risk_free_annual: float = 0.065,
) -> Metrics:
    m = Metrics()
    if equity is None or len(equity) < 2:
        return m

    equity = equity.astype(float)
    m.start_value = float(equity.iloc[0])
    m.end_value = float(equity.iloc[-1])
    if m.start_value > 0:
        m.total_return_pct = (m.end_value / m.start_value - 1.0) * 100.0

    ppy = _periods_per_year(equity)
    returns = equity.pct_change().dropna()
    # negative-equity guard: pct_change past a <=0 point is meaningless
    returns = returns.replace([np.inf, -np.inf], np.nan).dropna()

    if isinstance(equity.index, pd.DatetimeIndex):
        years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1e-9)
    else:
        years = len(equity) / ppy
    if m.start_value > 0 and m.end_value > 0 and years > 0:
        m.cagr_pct = ((m.end_value / m.start_value) ** (1 / years) - 1.0) * 100.0

    m.sharpe = sharpe_ratio(returns, ppy, risk_free_annual)
    m.sortino = sortino_ratio(returns, ppy, risk_free_annual)
    if not math.isfinite(m.sortino):
        m.sortino = 99.0
    m.volatility_pct = float(returns.std(ddof=1) * math.sqrt(ppy) * 100.0) if len(returns) > 1 else 0.0

    mdd, dd_days = max_drawdown(equity)
    m.max_drawdown_pct = mdd * 100.0
    m.max_drawdown_days = dd_days
    m.calmar = (m.cagr_pct / abs(m.max_drawdown_pct)) if m.max_drawdown_pct < 0 else 0.0

    pnls = trade_pnls or []
    m.num_trades = len(pnls)
    if pnls:
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        m.win_rate_pct = len(wins) / len(pnls) * 100.0
        m.avg_win = float(np.mean(wins)) if wins else 0.0
        m.avg_loss = float(np.mean(losses)) if losses else 0.0
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        m.profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        m.expectancy = float(np.mean(pnls))
        m.best_trade = float(max(pnls))
        m.worst_trade = float(min(pnls))
        streak = worst = 0
        for p in pnls:
            streak = streak + 1 if p <= 0 else 0
            worst = max(worst, streak)
        m.max_consecutive_losses = worst

    m.total_costs = round(total_costs, 2)
    avg_equity = float(equity.mean())
    if avg_equity > 0 and total_traded_value > 0:
        m.turnover_ratio = total_traded_value / (avg_equity * max(years, 1e-9)) / 2.0
    if bars_in_market > 0:
        m.exposure_pct = bars_in_market / len(equity) * 100.0
    return m


def overfit_warnings(m: Metrics, param_count: int = 0) -> list[str]:
    """Heuristic red flags shown alongside every backtest result."""
    warns: list[str] = []
    if m.num_trades < 30:
        warns.append(f"Only {m.num_trades} trades — results are statistically weak; "
                     "extend the date range or universe.")
    if m.sharpe > 3.0:
        warns.append(f"Sharpe {m.sharpe:.1f} is suspiciously high — check for lookahead "
                     "bias, unrealistic fills, or overfitting.")
    if m.win_rate_pct > 80 and m.num_trades > 10:
        warns.append(f"Win rate {m.win_rate_pct:.0f}% is rarely sustainable — verify "
                     "exits aren't cutting winners into many tiny wins.")
    if param_count >= 5:
        warns.append(f"{param_count} tunable parameters — high overfit risk; validate "
                     "on a walk-forward split before trusting.")
    if m.turnover_ratio > 50:
        warns.append("Very high turnover — cost assumptions dominate this result; "
                     "verify the cost model matches your broker.")
    return warns
