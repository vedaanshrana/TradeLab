"""Declarative strategy specification.

Strategies are DATA, not code. The LLM (or the user) emits a StrategySpec as
JSON; the rule engine evaluates it against indicator values. There is NO
eval/exec anywhere — a malicious or hallucinated "strategy" cannot execute
arbitrary code, unlike codegen-based approaches.

Example spec:
{
  "name": "SuperTrend + RSI pullback",
  "universe": ["RELIANCE", "TCS", "HDFCBANK"],
  "interval": "day",
  "product": "CNC",
  "entry": {"all": [
      {"indicator": "supertrend", "field": "direction", "params": {"period": 10, "multiplier": 3}, "op": ">", "value": 0},
      {"indicator": "rsi", "params": {"period": 14}, "op": "<", "value": 65},
      {"indicator": "rsi", "params": {"period": 14}, "op": "crosses_above", "value": 40}
  ]},
  "exit": {"any": [
      {"indicator": "supertrend", "field": "direction", "op": "<", "value": 0},
      {"indicator": "rsi", "op": ">", "value": 75}
  ]},
  "stop_loss_pct": 3.0,
  "take_profit_pct": 8.0,
  "trailing_stop_atr": 2.0,
  "max_positions": 5,
  "position_sizing": {"mode": "risk_pct", "risk_pct": 1.0, "atr_stop_mult": 2.0}
}
"""

from __future__ import annotations

from typing import Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator

Operator = Literal[
    ">", "<", ">=", "<=", "==",
    "crosses_above", "crosses_below",   # vs a constant or another indicator
]


class Condition(BaseModel):
    """One comparison: indicator[field] OP (value | other indicator)."""
    indicator: str
    field: Optional[str] = None          # column for multi-output indicators
    params: dict[str, float] = Field(default_factory=dict)
    op: Operator
    # compare against a constant...
    value: Optional[float] = None
    # ...or against another indicator (e.g. close crosses_above sma(50))
    other_indicator: Optional[str] = None
    other_field: Optional[str] = None
    other_params: dict[str, float] = Field(default_factory=dict)

    @field_validator("indicator")
    @classmethod
    def _known_indicator(cls, v: str) -> str:
        from backend.data.indicators import AVAILABLE_INDICATORS
        v = v.lower().strip()
        if v not in AVAILABLE_INDICATORS and v not in ("close", "open", "high", "low", "volume"):
            raise ValueError(f"Unknown indicator '{v}'")
        return v

    def describe(self) -> str:
        lhs = self.indicator + (f".{self.field}" if self.field else "")
        if self.other_indicator:
            rhs = self.other_indicator + (f".{self.other_field}" if self.other_field else "")
        else:
            rhs = str(self.value)
        return f"{lhs} {self.op} {rhs}"


class RuleGroup(BaseModel):
    """all = AND, any = OR. Groups may nest one level via sub-groups."""
    all: list[Union["RuleGroup", Condition]] = Field(default_factory=list)
    any: list[Union["RuleGroup", Condition]] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.all and not self.any


class PositionSizing(BaseModel):
    mode: Literal["fixed_value", "fixed_qty", "risk_pct", "equal_weight"] = "risk_pct"
    fixed_value: float = 50000.0          # rupees per position (fixed_value mode)
    fixed_qty: int = 1
    risk_pct: float = 1.0                 # % of equity risked per trade
    atr_stop_mult: float = 2.0            # stop distance in ATRs for risk_pct sizing
    max_position_value_pct: float = 20.0  # hard cap: one position <= 20% of equity


class StrategySpec(BaseModel):
    name: str = "Unnamed strategy"
    description: str = ""
    universe: list[str] = Field(default_factory=list)   # tradingsymbols (NSE)
    exchange: str = "NSE"
    interval: Literal["minute", "5minute", "15minute", "60minute", "day"] = "day"
    product: Literal["CNC", "MIS"] = "CNC"
    direction: Literal["long"] = "long"    # short selling deliberately unsupported v1
    entry: RuleGroup
    exit: RuleGroup = Field(default_factory=RuleGroup)
    stop_loss_pct: Optional[float] = None          # static % stop from entry
    take_profit_pct: Optional[float] = None
    trailing_stop_atr: Optional[float] = None      # trail by N * ATR(14)
    time_stop_bars: Optional[int] = None           # exit after N bars regardless
    max_positions: int = 5
    position_sizing: PositionSizing = Field(default_factory=PositionSizing)
    # metadata
    author: str = "user"
    created_by_llm: bool = False

    @field_validator("universe")
    @classmethod
    def _clean_universe(cls, v: list[str]) -> list[str]:
        cleaned = [s.strip().upper() for s in v if s.strip()]
        if not cleaned:
            raise ValueError("Strategy universe cannot be empty")
        if len(cleaned) > 50:
            raise ValueError("Universe capped at 50 symbols")
        return cleaned

    def param_count(self) -> int:
        """Rough tunable-parameter count for overfit warnings."""
        n = 0
        def count_group(g: RuleGroup) -> int:
            c = 0
            for item in list(g.all) + list(g.any):
                if isinstance(item, Condition):
                    c += 1 + len(item.params)
                else:
                    c += count_group(item)
            return c
        n += count_group(self.entry) + count_group(self.exit)
        for attr in (self.stop_loss_pct, self.take_profit_pct,
                     self.trailing_stop_atr, self.time_stop_bars):
            if attr is not None:
                n += 1
        return n

    def describe(self) -> str:
        def describe_group(g: RuleGroup, joiner_all: str = " AND ", joiner_any: str = " OR ") -> str:
            parts = []
            if g.all:
                parts.append(joiner_all.join(
                    it.describe() if isinstance(it, Condition) else f"({describe_group(it)})"
                    for it in g.all))
            if g.any:
                parts.append("(" + joiner_any.join(
                    it.describe() if isinstance(it, Condition) else f"({describe_group(it)})"
                    for it in g.any) + ")")
            return " AND ".join(p for p in parts if p)
        lines = [f"{self.name} [{self.interval}, {self.product}] on {', '.join(self.universe[:8])}"
                 + ("..." if len(self.universe) > 8 else "")]
        lines.append(f"  ENTRY when {describe_group(self.entry) or '(none)'}")
        if not self.exit.is_empty():
            lines.append(f"  EXIT when {describe_group(self.exit)}")
        stops = []
        if self.stop_loss_pct: stops.append(f"SL {self.stop_loss_pct}%")
        if self.take_profit_pct: stops.append(f"TP {self.take_profit_pct}%")
        if self.trailing_stop_atr: stops.append(f"trail {self.trailing_stop_atr}xATR")
        if self.time_stop_bars: stops.append(f"time-stop {self.time_stop_bars} bars")
        if stops:
            lines.append("  STOPS: " + ", ".join(stops))
        return "\n".join(lines)


RuleGroup.model_rebuild()
