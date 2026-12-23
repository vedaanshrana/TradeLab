"""Technical indicator library.

All functions take/return pandas Series/DataFrames indexed like the input.
No lookahead: every value at index i uses data up to and including i only.
NaN is returned for warm-up periods rather than back-filled — the backtest
engine and rule evaluator treat NaN as "no signal".
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# --------------------------------------------------------------------------
# Moving averages
# --------------------------------------------------------------------------

def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(period, min_periods=period).mean()


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False, min_periods=period).mean()


def wma(series: pd.Series, period: int) -> pd.Series:
    weights = np.arange(1, period + 1, dtype=float)
    return series.rolling(period).apply(
        lambda x: float(np.dot(x, weights) / weights.sum()), raw=True
    )


def hma(series: pd.Series, period: int) -> pd.Series:
    """Hull moving average — fast + smooth trend line."""
    half = max(int(period / 2), 1)
    sqrt_p = max(int(np.sqrt(period)), 1)
    return wma(2 * wma(series, half) - wma(series, period), sqrt_p)


def vwap(df: pd.DataFrame) -> pd.Series:
    """Session VWAP. Expects columns: high, low, close, volume.
    Resets each calendar day (intraday use); on daily bars it's cumulative."""
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = tp * df["volume"]
    if isinstance(df.index, pd.DatetimeIndex):
        day = df.index.normalize()
        return pv.groupby(day).cumsum() / df["volume"].groupby(day).cumsum()
    return pv.cumsum() / df["volume"].cumsum()


# --------------------------------------------------------------------------
# Momentum
# --------------------------------------------------------------------------

def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's RSI."""
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    return out.where(avg_loss != 0.0, 100.0)


def macd(series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    macd_line = ema(series, fast) - ema(series, slow)
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    return pd.DataFrame({
        "macd": macd_line,
        "signal": signal_line,
        "histogram": macd_line - signal_line,
    })


def stochastic(df: pd.DataFrame, k_period: int = 14, d_period: int = 3, smooth_k: int = 3) -> pd.DataFrame:
    """Slow stochastic %K/%D. Expects high, low, close."""
    lowest = df["low"].rolling(k_period).min()
    highest = df["high"].rolling(k_period).max()
    raw_k = 100.0 * (df["close"] - lowest) / (highest - lowest).replace(0.0, np.nan)
    k = raw_k.rolling(smooth_k).mean()
    d = k.rolling(d_period).mean()
    return pd.DataFrame({"k": k, "d": d})


def roc(series: pd.Series, period: int = 10) -> pd.Series:
    """Rate of change, in percent."""
    return series.pct_change(period) * 100.0


def momentum_return(series: pd.Series, lookback: int, skip: int = 0) -> pd.Series:
    """Classic cross-sectional momentum: return over `lookback` bars ending
    `skip` bars ago (e.g. 12-1 momentum: lookback=252, skip=21 on dailies)."""
    shifted = series.shift(skip)
    return shifted / shifted.shift(lookback) - 1.0


def williams_r(df: pd.DataFrame, period: int = 14) -> pd.Series:
    highest = df["high"].rolling(period).max()
    lowest = df["low"].rolling(period).min()
    return -100.0 * (highest - df["close"]) / (highest - lowest).replace(0.0, np.nan)


def cci(df: pd.DataFrame, period: int = 20) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    ma = tp.rolling(period).mean()
    mad = tp.rolling(period).apply(lambda x: float(np.mean(np.abs(x - np.mean(x)))), raw=True)
    return (tp - ma) / (0.015 * mad.replace(0.0, np.nan))


# --------------------------------------------------------------------------
# Volatility
# --------------------------------------------------------------------------

def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    return pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder's ATR."""
    return true_range(df).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def bollinger(series: pd.Series, period: int = 20, num_std: float = 2.0) -> pd.DataFrame:
    mid = sma(series, period)
    std = series.rolling(period).std(ddof=0)
    upper = mid + num_std * std
    lower = mid - num_std * std
    width = (upper - lower) / mid.replace(0.0, np.nan)
    pct_b = (series - lower) / (upper - lower).replace(0.0, np.nan)
    return pd.DataFrame({"upper": upper, "mid": mid, "lower": lower,
                         "bandwidth": width, "pct_b": pct_b})


def keltner(df: pd.DataFrame, period: int = 20, atr_mult: float = 2.0) -> pd.DataFrame:
    mid = ema(df["close"], period)
    rng = atr(df, period) * atr_mult
    return pd.DataFrame({"upper": mid + rng, "mid": mid, "lower": mid - rng})


def historical_volatility(series: pd.Series, period: int = 21, annualize: int = 252) -> pd.Series:
    """Realized volatility of log returns, annualized, in percent."""
    log_ret = np.log(series / series.shift(1))
    return log_ret.rolling(period).std(ddof=0) * np.sqrt(annualize) * 100.0


# --------------------------------------------------------------------------
# Trend
# --------------------------------------------------------------------------

def adx(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Average Directional Index with +DI / -DI (Wilder)."""
    up_move = df["high"].diff()
    down_move = -df["low"].diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index)
    tr_smooth = true_range(df).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    plus_di = 100.0 * plus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / tr_smooth
    minus_di = 100.0 * minus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / tr_smooth
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    adx_line = dx.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    return pd.DataFrame({"adx": adx_line, "plus_di": plus_di, "minus_di": minus_di})


def supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> pd.DataFrame:
    """SuperTrend — popular intraday trend filter on Indian markets.
    Returns columns: supertrend (line), direction (+1 long / -1 short)."""
    hl2 = (df["high"] + df["low"]) / 2.0
    rng = atr(df, period) * multiplier
    upper_basic = hl2 + rng
    lower_basic = hl2 - rng

    n = len(df)
    close = df["close"].to_numpy(dtype=float)
    ub = upper_basic.to_numpy(dtype=float)
    lb = lower_basic.to_numpy(dtype=float)
    final_ub = np.full(n, np.nan)
    final_lb = np.full(n, np.nan)
    st = np.full(n, np.nan)
    direction = np.zeros(n)

    for i in range(n):
        if np.isnan(ub[i]) or np.isnan(lb[i]):
            continue
        if np.isnan(final_ub[i - 1]) if i > 0 else True:
            final_ub[i], final_lb[i] = ub[i], lb[i]
            st[i], direction[i] = ub[i], -1
            continue
        final_ub[i] = ub[i] if (ub[i] < final_ub[i - 1] or close[i - 1] > final_ub[i - 1]) else final_ub[i - 1]
        final_lb[i] = lb[i] if (lb[i] > final_lb[i - 1] or close[i - 1] < final_lb[i - 1]) else final_lb[i - 1]
        if st[i - 1] == final_ub[i - 1]:
            if close[i] <= final_ub[i]:
                st[i], direction[i] = final_ub[i], -1
            else:
                st[i], direction[i] = final_lb[i], 1
        else:
            if close[i] >= final_lb[i]:
                st[i], direction[i] = final_lb[i], 1
            else:
                st[i], direction[i] = final_ub[i], -1

    return pd.DataFrame({"supertrend": st, "direction": direction}, index=df.index)


def donchian(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    upper = df["high"].rolling(period).max()
    lower = df["low"].rolling(period).min()
    return pd.DataFrame({"upper": upper, "lower": lower, "mid": (upper + lower) / 2.0})


def week52_high_proximity(series: pd.Series, window: int = 252) -> pd.Series:
    """George-Hwang style: price / 52-week high. 1.0 = at the high."""
    return series / series.rolling(window, min_periods=window // 2).max()


# --------------------------------------------------------------------------
# Volume
# --------------------------------------------------------------------------

def obv(df: pd.DataFrame) -> pd.Series:
    sign = np.sign(df["close"].diff()).fillna(0.0)
    return (sign * df["volume"]).cumsum()


def mfi(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Money Flow Index."""
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    raw_flow = tp * df["volume"]
    direction = np.sign(tp.diff())
    pos = raw_flow.where(direction > 0, 0.0).rolling(period).sum()
    neg = raw_flow.where(direction < 0, 0.0).rolling(period).sum()
    ratio = pos / neg.replace(0.0, np.nan)
    return 100.0 - (100.0 / (1.0 + ratio))


def volume_spike(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """Volume vs its rolling average (2.0 = double normal volume)."""
    return df["volume"] / df["volume"].rolling(period).mean().replace(0.0, np.nan)


def amihud_illiquidity(df: pd.DataFrame, period: int = 21) -> pd.Series:
    """Amihud (2002): mean(|return| / rupee volume). Higher = less liquid."""
    ret = df["close"].pct_change().abs()
    rupee_vol = (df["close"] * df["volume"]).replace(0.0, np.nan)
    return (ret / rupee_vol).rolling(period).mean() * 1e9


# --------------------------------------------------------------------------
# Composite / registry
# --------------------------------------------------------------------------

def compute_indicator(df: pd.DataFrame, name: str, **params) -> pd.DataFrame:
    """Uniform entry point used by the rule engine, charts, and agent tools.

    Returns a DataFrame whose columns are the indicator outputs. Single-output
    indicators return one column named after the indicator.
    """
    name = name.lower().strip()
    close = df["close"]
    single = {
        "sma": lambda: sma(close, int(params.get("period", 20))),
        "ema": lambda: ema(close, int(params.get("period", 20))),
        "wma": lambda: wma(close, int(params.get("period", 20))),
        "hma": lambda: hma(close, int(params.get("period", 20))),
        "rsi": lambda: rsi(close, int(params.get("period", 14))),
        "atr": lambda: atr(df, int(params.get("period", 14))),
        "roc": lambda: roc(close, int(params.get("period", 10))),
        "cci": lambda: cci(df, int(params.get("period", 20))),
        "obv": lambda: obv(df),
        "mfi": lambda: mfi(df, int(params.get("period", 14))),
        "vwap": lambda: vwap(df),
        "williams_r": lambda: williams_r(df, int(params.get("period", 14))),
        "volume_spike": lambda: volume_spike(df, int(params.get("period", 20))),
        "hvol": lambda: historical_volatility(close, int(params.get("period", 21))),
        "w52high": lambda: week52_high_proximity(close, int(params.get("window", 252))),
        "amihud": lambda: amihud_illiquidity(df, int(params.get("period", 21))),
        "momentum": lambda: momentum_return(close, int(params.get("lookback", 126)),
                                            int(params.get("skip", 21))),
    }
    multi = {
        "macd": lambda: macd(close, int(params.get("fast", 12)), int(params.get("slow", 26)),
                             int(params.get("signal", 9))),
        "bollinger": lambda: bollinger(close, int(params.get("period", 20)),
                                       float(params.get("num_std", 2.0))),
        "keltner": lambda: keltner(df, int(params.get("period", 20)),
                                   float(params.get("atr_mult", 2.0))),
        "stochastic": lambda: stochastic(df, int(params.get("k_period", 14)),
                                         int(params.get("d_period", 3)),
                                         int(params.get("smooth_k", 3))),
        "adx": lambda: adx(df, int(params.get("period", 14))),
        "supertrend": lambda: supertrend(df, int(params.get("period", 10)),
                                         float(params.get("multiplier", 3.0))),
        "donchian": lambda: donchian(df, int(params.get("period", 20))),
    }
    if name in single:
        return single[name]().to_frame(name=name)
    if name in multi:
        return multi[name]()
    raise ValueError(f"Unknown indicator: {name}. Available: "
                     f"{sorted(list(single) + list(multi))}")


AVAILABLE_INDICATORS: dict[str, str] = {
    "sma": "Simple moving average (period)",
    "ema": "Exponential moving average (period)",
    "wma": "Weighted moving average (period)",
    "hma": "Hull moving average (period)",
    "vwap": "Session volume-weighted average price",
    "rsi": "Wilder RSI 0-100 (period=14)",
    "macd": "MACD line/signal/histogram (fast=12, slow=26, signal=9)",
    "stochastic": "Slow stochastic %K/%D (k_period=14, d_period=3)",
    "roc": "Rate of change % (period=10)",
    "momentum": "Lookback return with skip (lookback, skip)",
    "williams_r": "Williams %R (period=14)",
    "cci": "Commodity Channel Index (period=20)",
    "atr": "Average true range (period=14)",
    "bollinger": "Bollinger bands upper/mid/lower/bandwidth/pct_b (period=20, num_std=2)",
    "keltner": "Keltner channels (period=20, atr_mult=2)",
    "hvol": "Annualized realized volatility % (period=21)",
    "adx": "ADX with +DI/-DI (period=14)",
    "supertrend": "SuperTrend line + direction (period=10, multiplier=3)",
    "donchian": "Donchian channels (period=20)",
    "w52high": "Price / 52-week high (window=252)",
    "obv": "On-balance volume",
    "mfi": "Money Flow Index (period=14)",
    "volume_spike": "Volume vs 20-bar average",
    "amihud": "Amihud illiquidity (period=21)",
}
