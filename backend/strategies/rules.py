"""Rule engine: evaluates a StrategySpec against OHLCV data.

Used identically by the backtester and the live autopilot — one code path, so
backtested behavior is exactly what goes live. Returns boolean signal Series.
No eval/exec: conditions are data interpreted by this module.
"""

from __future__ import annotations

import pandas as pd

from backend.data.indicators import compute_indicator
from backend.strategies.spec import Condition, RuleGroup, StrategySpec

_PRICE_FIELDS = {"close", "open", "high", "low", "volume"}


class _IndicatorCache:
    """Compute each (indicator, params) once per evaluation."""

    def __init__(self, df: pd.DataFrame):
        self.df = df
        self._cache: dict[str, pd.DataFrame] = {}

    def series(self, indicator: str, field: str | None, params: dict) -> pd.Series:
        indicator = indicator.lower()
        if indicator in _PRICE_FIELDS:
            return self.df[indicator]
        key = indicator + "|" + "|".join(f"{k}={params[k]}" for k in sorted(params))
        if key not in self._cache:
            self._cache[key] = compute_indicator(self.df, indicator, **params)
        out = self._cache[key]
        if field and field in out.columns:
            return out[field]
        if len(out.columns) == 1:
            return out.iloc[:, 0]
        # multi-output indicator without a field: sensible defaults
        defaults = {"macd": "macd", "bollinger": "mid", "keltner": "mid",
                    "stochastic": "k", "adx": "adx", "supertrend": "direction",
                    "donchian": "mid"}
        col = defaults.get(indicator, out.columns[0])
        return out[col]


def _eval_condition(cond: Condition, cache: _IndicatorCache) -> pd.Series:
    lhs = cache.series(cond.indicator, cond.field, cond.params)
    if cond.other_indicator:
        rhs = cache.series(cond.other_indicator, cond.other_field, cond.other_params)
    else:
        rhs = pd.Series(cond.value, index=lhs.index, dtype=float)

    if cond.op == ">":
        out = lhs > rhs
    elif cond.op == "<":
        out = lhs < rhs
    elif cond.op == ">=":
        out = lhs >= rhs
    elif cond.op == "<=":
        out = lhs <= rhs
    elif cond.op == "==":
        out = lhs == rhs
    elif cond.op == "crosses_above":
        out = (lhs > rhs) & (lhs.shift(1) <= rhs.shift(1))
    elif cond.op == "crosses_below":
        out = (lhs < rhs) & (lhs.shift(1) >= rhs.shift(1))
    else:  # pragma: no cover — pydantic Literal blocks this
        raise ValueError(f"Unknown operator {cond.op}")

    # NaN warm-up bars can never signal
    valid = lhs.notna() & rhs.notna()
    return out & valid


def _eval_group(group: RuleGroup, cache: _IndicatorCache) -> pd.Series:
    idx = cache.df.index
    result = pd.Series(True, index=idx)
    if group.is_empty():
        return pd.Series(False, index=idx)

    if group.all:
        for item in group.all:
            part = (_eval_condition(item, cache) if isinstance(item, Condition)
                    else _eval_group(item, cache))
            result &= part

    if group.any:
        any_result = pd.Series(False, index=idx)
        for item in group.any:
            part = (_eval_condition(item, cache) if isinstance(item, Condition)
                    else _eval_group(item, cache))
            any_result |= part
        result &= any_result

    return result


def evaluate_signals(spec: StrategySpec, df: pd.DataFrame) -> pd.DataFrame:
    """Evaluate entry/exit rules for one symbol's OHLCV frame.

    df: columns open/high/low/close/volume, DatetimeIndex ascending.
    Returns DataFrame with boolean columns: entry, exit.
    """
    if df.empty or len(df) < 2:
        return pd.DataFrame({"entry": pd.Series(dtype=bool), "exit": pd.Series(dtype=bool)})
    df = df.sort_index()
    cache = _IndicatorCache(df)
    entry = _eval_group(spec.entry, cache)
    exit_ = _eval_group(spec.exit, cache) if not spec.exit.is_empty() else pd.Series(False, index=df.index)
    return pd.DataFrame({"entry": entry.fillna(False), "exit": exit_.fillna(False)})


def latest_signal(spec: StrategySpec, df: pd.DataFrame) -> dict:
    """For live autopilot: the signal on the most recent CLOSED bar.

    The caller must pass bars where the last row is a completed candle
    (the data layer drops the forming bar) — otherwise signals repaint.
    """
    signals = evaluate_signals(spec, df)
    if signals.empty:
        return {"entry": False, "exit": False, "bar_time": None}
    last = signals.iloc[-1]
    return {
        "entry": bool(last["entry"]),
        "exit": bool(last["exit"]),
        "bar_time": signals.index[-1].isoformat() if hasattr(signals.index[-1], "isoformat") else str(signals.index[-1]),
    }
