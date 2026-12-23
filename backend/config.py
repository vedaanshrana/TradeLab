"""Central configuration — every env var the app reads, in one schema.

Loaded from `.env` (never committed). No other module may call
os.getenv directly; import `settings` from here instead. That guarantees the
settings page, docs, and runtime can never drift apart.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_DIR = Path(__file__).resolve().parent.parent
# Vercel serverless functions have a read-only filesystem except /tmp
DATA_DIR = Path("/tmp/tradelab_data") if os.environ.get("VERCEL") else (APP_DIR / "data")
ENV_FILE = APP_DIR / ".env"


def _default_auth_token() -> str:
    if os.environ.get("VERCEL"):
        # Deterministic across serverless Lambda instances in the same deployment
        seed = os.environ.get("VERCEL_DEPLOYMENT_ID") or os.environ.get("VERCEL_URL") or "tradelab-demo"
        return f"tl_{seed}"
    return secrets.token_urlsafe(24)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE), env_file_encoding="utf-8", extra="ignore"
    )

    # ------------------------------------------------------------------ server
    host: str = "127.0.0.1"           # local-first default; set 0.0.0.0 in cloud containers
    port: int = 8642
    allowed_hosts: str = ""           # optional comma-separated Host headers for cloud deploy
    public_handshake: bool = bool(os.environ.get("VERCEL"))    # auto-enabled on Vercel portfolio demo
    # Random per-install token locally; deterministic on Vercel if API_AUTH_TOKEN is unset.
    api_auth_token: str = Field(default_factory=_default_auth_token)

    # --------------------------------------------------------------------- llm
    # provider: anthropic | openai | openrouter | deepseek | groq | gemini | ollama
    llm_provider: str = "groq"
    llm_model: str = "openai/gpt-oss-120b"
    llm_api_key: str = ""
    llm_base_url: str = ""            # override for openai-compatible gateways
    llm_temperature: float = 0.2
    llm_max_tokens: int = 2048
    llm_timeout_seconds: int = 180
    llm_max_iterations: int = 24      # tool-use loop hard cap per user turn
    # Rate-limit guardrails (defaults tuned for Groq free tier: 30 RPM / 8000 TPM)
    llm_rpm_limit: int = 30
    llm_tpm_limit: int = 8000
    llm_max_retries: int = 3
    llm_retry_base_seconds: float = 2.0

    # ------------------------------------------------------------------ broker
    # active broker: paper | zerodha | groww
    broker: Literal["paper", "zerodha", "groww"] = "paper"

    zerodha_api_key: str = ""
    zerodha_api_secret: str = ""
    # access token is NOT configured here — it is obtained daily via the login
    # flow and stored in data/tokens/zerodha.json (0600), never in .env.

    groww_api_key: str = ""
    groww_api_secret: str = ""        # used with TOTP flow (pyotp)
    groww_totp_secret: str = ""       # or leave blank and paste daily token
    groww_access_token: str = ""      # alternative: direct daily token

    # -------------------------------------------------------------------- data
    data_cache_enabled: bool = True
    data_cache_dir: Path = DATA_DIR / "cache"
    # yfinance is the free fallback for anything the broker feed can't serve
    yfinance_enabled: bool = True

    # -------------------------------------------------------------------- risk
    # These are HARD limits enforced by the risk engine, independent of the
    # LLM, the UI, and the autopilot. Change them only deliberately.
    risk_max_order_value: float = 100_000.0       # rupees per single order
    risk_max_daily_loss: float = 10_000.0         # halt when day PnL breaches
    risk_max_daily_orders: int = 25
    risk_max_positions: int = 10
    risk_max_position_value_pct: float = 20.0     # of mandate capital
    risk_max_consecutive_losses: int = 4          # circuit breaker
    risk_max_drawdown_halt_pct: float = 8.0       # halt autopilot at -8% from peak
    risk_banned_symbols: str = ""                 # comma-separated, e.g. penny stocks
    risk_min_price: float = 20.0                  # avoid illiquid penny stocks
    risk_require_live_confirmation: bool = True   # every LIVE order needs UI approval
    risk_free_rate_annual: float = 0.065

    # --------------------------------------------------------------- autopilot
    autopilot_enabled_on_boot: bool = False       # always start OFF
    autopilot_interval_seconds: int = 300         # strategy scan cadence
    autopilot_use_llm_review: bool = True         # LLM sanity-reviews each signal

    # ------------------------------------------------------------------- paper
    paper_initial_capital: float = 1_000_000.0
    paper_slippage_pct: float = 0.0005

    # -------------------------------------------------------------------- misc
    timezone: str = "Asia/Kolkata"
    log_level: str = "INFO"

    @property
    def banned_symbols_set(self) -> set[str]:
        return {s.strip().upper() for s in self.risk_banned_symbols.split(",") if s.strip()}


settings = Settings()

# Ensure data dirs exist at import time (idempotent).
for _d in (DATA_DIR, DATA_DIR / "cache", DATA_DIR / "tokens", DATA_DIR / "logs"):
    _d.mkdir(parents=True, exist_ok=True)


def redacted_settings() -> dict:
    """Settings snapshot for the UI — secrets masked, never echoed back."""
    def mask(v: str) -> str:
        if not v:
            return ""
        return v[:3] + "•••" + v[-2:] if len(v) > 6 else "•••"

    s = settings
    return {
        "server": {"host": s.host, "port": s.port},
        "llm": {
            "provider": s.llm_provider, "model": s.llm_model,
            "api_key": mask(s.llm_api_key), "base_url": s.llm_base_url,
            "temperature": s.llm_temperature,
        },
        "broker": {
            "active": s.broker,
            "zerodha_api_key": mask(s.zerodha_api_key),
            "zerodha_api_secret": mask(s.zerodha_api_secret),
            "groww_api_key": mask(s.groww_api_key),
            "groww_totp_secret": mask(s.groww_totp_secret),
        },
        "risk": {
            "max_order_value": s.risk_max_order_value,
            "max_daily_loss": s.risk_max_daily_loss,
            "max_daily_orders": s.risk_max_daily_orders,
            "max_positions": s.risk_max_positions,
            "max_position_value_pct": s.risk_max_position_value_pct,
            "max_consecutive_losses": s.risk_max_consecutive_losses,
            "max_drawdown_halt_pct": s.risk_max_drawdown_halt_pct,
            "min_price": s.risk_min_price,
            "banned_symbols": sorted(s.banned_symbols_set),
            "require_live_confirmation": s.risk_require_live_confirmation,
        },
        "autopilot": {
            "interval_seconds": s.autopilot_interval_seconds,
            "use_llm_review": s.autopilot_use_llm_review,
        },
        "paper": {"initial_capital": s.paper_initial_capital},
    }
