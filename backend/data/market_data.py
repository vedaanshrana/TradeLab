"""Unified market-data router.

Order of preference:
    1. Active broker's own API (Zerodha/Groww) — accurate real-time
    2. yfinance — free, no key, covers NSE (.NS) + BSE (.BO) daily/intraday
    3. In-memory synthetic quote (paper mode fallback if both fail)

Every OHLCV frame passes an OHLC sanity check (high >= low >= 0, bracketing)
before returning. NaN rows and dirty bars are dropped, matching the upstream
project's approach but implemented locally.
"""

from __future__ import annotations

import datetime as _dt
import logging
import threading
from pathlib import Path
from typing import Optional

import pandas as pd

from backend.brokers.base import BrokerAdapter, BrokerError, Exchange, Quote

log = logging.getLogger(__name__)

# yfinance interval mapping — yf uses different strings than kiteconnect
_YF_INTERVAL = {
    "minute": "1m", "5minute": "5m", "15minute": "15m",
    "60minute": "60m", "day": "1d",
}
_YF_MAX_LOOKBACK = {          # yf enforces per-interval history caps
    "1m": _dt.timedelta(days=7),
    "5m": _dt.timedelta(days=60),
    "15m": _dt.timedelta(days=60),
    "60m": _dt.timedelta(days=730),
    "1d": _dt.timedelta(days=365 * 30),
}


def _yf_symbol(symbol: str, exchange: str) -> str:
    if "." in symbol:
        return symbol.upper()          # already suffixed
    suffix = ".NS" if exchange.upper() == "NSE" else ".BO"
    return f"{symbol.upper()}{suffix}"


def _sanitize_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    """Drop dirty bars: NaN, non-positive, or high<low bracket violations."""
    required = {"open", "high", "low", "close", "volume"}
    if not required.issubset(df.columns):
        return df.iloc[0:0]
    df = df.dropna(subset=["open", "high", "low", "close"])
    df = df[(df["open"] > 0) & (df["close"] > 0) & (df["low"] > 0) & (df["high"] > 0)]
    df = df[df["high"] >= df["low"]]
    df = df[(df["high"] >= df["open"]) & (df["high"] >= df["close"])]
    df = df[(df["low"] <= df["open"]) & (df["low"] <= df["close"])]
    df["volume"] = df["volume"].fillna(0).astype(int)
    return df


class MarketData:
    """Public interface for prices/candles used by brokers, backtests,
    the agent, and the autopilot. Thread-safe, memoizes short-term quotes."""

    def __init__(self, broker: Optional[BrokerAdapter], cache_dir: Path,
                 cache_enabled: bool = True, yfinance_enabled: bool = True):
        self._broker = broker
        self._cache_dir = cache_dir
        self._cache_enabled = cache_enabled
        self._yf_enabled = yfinance_enabled
        self._quote_cache: dict[tuple[str, str], tuple[float, Quote]] = {}
        self._lock = threading.Lock()
        self._quote_ttl = 3.0            # seconds — avoid hammering broker on rapid polls

    def set_broker(self, broker: Optional[BrokerAdapter]) -> None:
        with self._lock:
            self._broker = broker
            self._quote_cache.clear()

    # -------------------------------------------------------------- quotes
    def quote(self, symbol: str, exchange: str = "NSE") -> Quote:
        key = (symbol.upper(), exchange.upper())
        now = _dt.datetime.now().timestamp()
        with self._lock:
            cached = self._quote_cache.get(key)
            if cached and now - cached[0] < self._quote_ttl:
                return cached[1]

        q: Optional[Quote] = None
        if self._broker is not None and not self._broker.is_paper:
            try:
                q = self._broker.quote(symbol, Exchange(exchange.upper()))
            except Exception as e:
                log.debug("broker quote failed for %s: %s — falling back", symbol, e)

        if q is None and self._yf_enabled:
            q = self._yfinance_quote(symbol, exchange)

        if q is None:
            raise BrokerError(f"No quote available for {symbol} ({exchange})")

        with self._lock:
            self._quote_cache[key] = (now, q)
        return q

    def _yfinance_quote(self, symbol: str, exchange: str) -> Optional[Quote]:
        ticker = _yf_symbol(symbol, exchange)
        try:
            import yfinance as yf
            info = yf.Ticker(ticker).fast_info
            last = float(info.get("last_price", 0.0) or info.get("lastPrice", 0.0))
            if last <= 0:
                hist = yf.Ticker(ticker).history(period="1d", auto_adjust=False)
                if hist.empty:
                    return None
                last = float(hist["Close"].iloc[-1])
                info = {"open": float(hist["Open"].iloc[-1]),
                        "dayHigh": float(hist["High"].iloc[-1]),
                        "dayLow": float(hist["Low"].iloc[-1]),
                        "previousClose": float(hist["Close"].iloc[-1])}
            return Quote(
                symbol=symbol, exchange=exchange, last_price=last,
                open=info.get("open"), high=info.get("dayHigh"),
                low=info.get("dayLow"), close=info.get("previousClose"),
                timestamp=_dt.datetime.now(),
            )
        except ImportError:
            pass
        except Exception as e:
            log.debug("yfinance quote failed for %s: %s", ticker, e)

        return self._yahoo_chart_quote(symbol, exchange, ticker)

    def _yahoo_chart_quote(self, symbol: str, exchange: str, ticker: str) -> Optional[Quote]:
        """Lightweight Yahoo Finance v8 chart API fallback (no yfinance/curl-cffi needed)."""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json",
        }
        try:
            import requests
            for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
                r = requests.get(
                    f"https://{host}/v8/finance/chart/{ticker}",
                    params={"interval": "1d", "range": "2d"},
                    headers=headers,
                    timeout=10,
                )
                if not r.ok:
                    continue
                result = (r.json().get("chart") or {}).get("result") or []
                if not result:
                    continue
                meta = result[0].get("meta") or {}
                last = float(meta.get("regularMarketPrice") or 0.0)
                if last <= 0:
                    continue
                quote_data = ((result[0].get("indicators") or {}).get("quote") or [{}])[0]
                opens = [v for v in (quote_data.get("open") or []) if v is not None]
                highs = [v for v in (quote_data.get("high") or []) if v is not None]
                lows = [v for v in (quote_data.get("low") or []) if v is not None]
                return Quote(
                    symbol=symbol, exchange=exchange, last_price=last,
                    open=float(opens[-1]) if opens else None,
                    high=float(highs[-1]) if highs else None,
                    low=float(lows[-1]) if lows else None,
                    close=float(meta.get("chartPreviousClose") or meta.get("previousClose") or last),
                    timestamp=_dt.datetime.now(),
                )
            return None
        except Exception as e:
            log.debug("yahoo chart quote failed for %s: %s", ticker, e)
            return None

    # ---------------------------------------------------------- historical
    def historical(self, symbol: str, exchange: str, interval: str,
                   from_dt: _dt.datetime, to_dt: _dt.datetime) -> pd.DataFrame:
        """Returns DataFrame indexed by timestamp with open/high/low/close/volume."""
        df = self._load_cache(symbol, exchange, interval, from_dt, to_dt)
        if df is not None:
            return df

        rows: Optional[pd.DataFrame] = None
        if self._broker is not None and not self._broker.is_paper:
            try:
                candles = self._broker.historical(symbol, Exchange(exchange.upper()),
                                                  interval, from_dt, to_dt)
                if candles:
                    rows = pd.DataFrame([{
                        "ts": c.ts, "open": c.open, "high": c.high, "low": c.low,
                        "close": c.close, "volume": c.volume,
                    } for c in candles]).set_index("ts")
            except Exception as e:
                log.info("broker historical failed for %s: %s", symbol, e)

        if rows is None and self._yf_enabled:
            rows = self._yfinance_history(symbol, exchange, interval, from_dt, to_dt)

        if rows is None or rows.empty:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

        rows.index = pd.to_datetime(rows.index)
        rows = rows.sort_index()
        rows = _sanitize_ohlc(rows)
        self._save_cache(symbol, exchange, interval, rows)
        return rows

    def _yfinance_history(self, symbol: str, exchange: str, interval: str,
                          from_dt: _dt.datetime, to_dt: _dt.datetime) -> Optional[pd.DataFrame]:
        yf_int = _YF_INTERVAL.get(interval, "1d")
        cap = _YF_MAX_LOOKBACK.get(yf_int)
        if cap:
            floor = _dt.datetime.now() - cap
            from_dt = max(from_dt, floor)
        ticker = _yf_symbol(symbol, exchange)
        try:
            import yfinance as yf
            hist = yf.download(ticker, start=from_dt, end=to_dt, interval=yf_int,
                               auto_adjust=False, progress=False, threads=False)
            if not hist.empty:
                if isinstance(hist.columns, pd.MultiIndex):
                    hist.columns = [c[0] for c in hist.columns]
                hist = hist.rename(columns={"Open": "open", "High": "high", "Low": "low",
                                            "Close": "close", "Volume": "volume"})
                return hist[["open", "high", "low", "close", "volume"]]
        except ImportError:
            pass
        except Exception as e:
            log.info("yfinance history failed for %s: %s", ticker, e)

        return self._yahoo_chart_history(ticker, yf_int, from_dt, to_dt)

    def _yahoo_chart_history(self, ticker: str, yf_int: str,
                             from_dt: _dt.datetime, to_dt: _dt.datetime) -> Optional[pd.DataFrame]:
        """Lightweight Yahoo Finance v8 chart API fallback for OHLCV history."""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json",
        }
        try:
            import requests
            for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
                r = requests.get(
                    f"https://{host}/v8/finance/chart/{ticker}",
                    params={
                        "interval": yf_int,
                        "period1": int(from_dt.timestamp()),
                        "period2": int(to_dt.timestamp()),
                    },
                    headers=headers,
                    timeout=15,
                )
                if not r.ok:
                    continue
                result = (r.json().get("chart") or {}).get("result") or []
                if not result:
                    continue
                ts = result[0].get("timestamp") or []
                quote = ((result[0].get("indicators") or {}).get("quote") or [{}])[0]
                if not ts or not quote:
                    continue
                return pd.DataFrame({
                    "open": quote.get("open"),
                    "high": quote.get("high"),
                    "low": quote.get("low"),
                    "close": quote.get("close"),
                    "volume": quote.get("volume"),
                }, index=pd.to_datetime(ts, unit="s"))
            return None
        except Exception as e:
            log.info("yahoo chart history failed for %s: %s", ticker, e)
            return None

    # -------------------------------------------------------------- cache
    def _cache_path(self, symbol: str, exchange: str, interval: str) -> Path:
        safe = "".join(c if c.isalnum() else "_" for c in symbol.upper())
        return self._cache_dir / f"{exchange.upper()}_{safe}_{interval}.csv"

    def _load_cache(self, symbol, exchange, interval, from_dt, to_dt) -> Optional[pd.DataFrame]:
        if not self._cache_enabled:
            return None
        p = self._cache_path(symbol, exchange, interval)
        if not p.exists():
            return None
        # never trust cache to include today's forming bar
        cutoff = _dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        if to_dt > cutoff:
            return None
        try:
            df = pd.read_csv(p, index_col=0, parse_dates=True)
            df = df.loc[(df.index >= pd.Timestamp(from_dt)) & (df.index <= pd.Timestamp(to_dt))]
            return df if not df.empty else None
        except Exception:
            return None

    def _save_cache(self, symbol, exchange, interval, df: pd.DataFrame) -> None:
        if not self._cache_enabled or df.empty:
            return
        # only cache settled (fully-elapsed) days — never today
        cutoff = pd.Timestamp(_dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0))
        settled = df.loc[df.index < cutoff]
        if settled.empty:
            return
        p = self._cache_path(symbol, exchange, interval)
        try:
            if p.exists():
                existing = pd.read_csv(p, index_col=0, parse_dates=True)
                settled = pd.concat([existing, settled]).drop_duplicates().sort_index()
            settled.to_csv(p)
        except Exception as e:
            log.debug("cache write failed: %s", e)
