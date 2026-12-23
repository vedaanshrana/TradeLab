"""Trading mandate — a signed, human-approved contract that limits autopilot.

The autopilot cannot place a single live order without a valid, unexpired
mandate. Mandate creation REQUIRES an explicit `consent_ack === true` from the
UI (typed confirmation), a mandate ordinal (1st/2nd/... to detect stale UI),
and a lifetime in days. All mandate events append to a tamper-evident journal
(SHA-256 hash chain) so tampering with the DB alone doesn't erase history.

Threat model: the LLM is untrusted. Even if the model is jailbroken, prompt-
injected, or hallucinating, it can produce ORDERS but not MANDATES — the
mandate is a UI-only artifact.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import secrets
from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Mandate:
    id: str
    strategy_name: str
    capital_allocated: float           # max rupees the autopilot may deploy
    max_positions: int
    max_daily_orders: int
    max_daily_loss: float              # absolute loss halt
    max_order_value: float             # per-order cap
    universe: list[str]                # tradingsymbols the strategy is allowed to trade
    broker: str                        # "zerodha" | "groww" — locked at mandate time
    product: str                       # "CNC" | "MIS"
    live: bool                         # False = paper only
    require_confirmation: bool         # True = every order needs 1-click UI approval
    starts_at: _dt.datetime
    expires_at: _dt.datetime
    created_at: _dt.datetime = field(default_factory=_dt.datetime.utcnow)
    revoked_at: Optional[_dt.datetime] = None
    revoked_reason: str = ""
    ordinal: int = 1
    consent_signature: str = ""        # hash of the user's typed acknowledgement

    def active(self, now: Optional[_dt.datetime] = None) -> bool:
        now = now or _dt.datetime.utcnow()
        return (self.revoked_at is None
                and self.starts_at <= now < self.expires_at)

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("created_at", "starts_at", "expires_at", "revoked_at"):
            if d.get(k):
                d[k] = d[k].isoformat() if isinstance(d[k], _dt.datetime) else d[k]
        return d


def create_mandate(
    strategy_name: str,
    capital_allocated: float,
    max_positions: int,
    max_daily_orders: int,
    max_daily_loss: float,
    max_order_value: float,
    universe: list[str],
    broker: str,
    product: str,
    live: bool,
    require_confirmation: bool,
    lifetime_days: int,
    ordinal: int,
    consent_ack: bool,
    consent_text: str,
) -> Mandate:
    """Every guard in one function; refuses to build a mandate if any check fails."""
    if not consent_ack:
        raise ValueError("Mandate requires explicit consent acknowledgement.")
    if not consent_text or "I ACKNOWLEDGE" not in consent_text.upper():
        raise ValueError(
            "Consent text must include the phrase 'I acknowledge' (case-insensitive).")
    if lifetime_days < 1 or lifetime_days > 30:
        raise ValueError("Mandate lifetime must be 1-30 days.")
    if capital_allocated <= 0 or max_order_value <= 0:
        raise ValueError("Capital and per-order cap must be positive.")
    if max_order_value > capital_allocated:
        raise ValueError("Per-order cap cannot exceed allocated capital.")
    if max_positions < 1 or max_positions > 20:
        raise ValueError("max_positions must be 1-20.")
    if max_daily_orders < 1 or max_daily_orders > 200:
        raise ValueError("max_daily_orders must be 1-200.")
    if max_daily_loss <= 0 or max_daily_loss > capital_allocated:
        raise ValueError("max_daily_loss must be positive and <= capital.")
    if broker not in ("paper", "zerodha", "groww"):
        raise ValueError(f"Unknown broker '{broker}'.")
    if product not in ("CNC", "MIS"):
        raise ValueError("product must be CNC or MIS.")
    if not universe:
        raise ValueError("Universe cannot be empty.")
    if len(universe) > 50:
        raise ValueError("Universe capped at 50 symbols.")
    if ordinal < 1:
        raise ValueError("Ordinal must be >= 1.")

    now = _dt.datetime.utcnow()
    sig = hashlib.sha256(
        f"{consent_text}|{strategy_name}|{capital_allocated}|{now.isoformat()}".encode()
    ).hexdigest()
    return Mandate(
        id="m_" + secrets.token_hex(12),
        strategy_name=strategy_name,
        capital_allocated=float(capital_allocated),
        max_positions=int(max_positions),
        max_daily_orders=int(max_daily_orders),
        max_daily_loss=float(max_daily_loss),
        max_order_value=float(max_order_value),
        universe=[s.strip().upper() for s in universe],
        broker=broker, product=product, live=bool(live),
        require_confirmation=bool(require_confirmation),
        starts_at=now,
        expires_at=now + _dt.timedelta(days=lifetime_days),
        ordinal=int(ordinal),
        consent_signature=sig,
    )


def hash_link(prev_hash: str, event: dict) -> str:
    """Chain hash for the tamper-evident audit journal."""
    payload = (prev_hash or "") + json.dumps(event, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()
