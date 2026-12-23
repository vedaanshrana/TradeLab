"""Indian equity transaction-cost model.

Every rate is configurable; defaults reflect NSE equity via Zerodha as of
FY 2025-26. Rates are fractions (0.001 = 0.1%). The same model is used by the
backtester AND the live pre-trade estimator, so paper results and live
expectations match.

References (verify periodically — regulators revise these):
- STT (Securities Transaction Tax): delivery 0.1% buy AND sell;
  intraday 0.025% on SELL side only.
- Exchange transaction charges: NSE ~0.00297% of turnover, BSE ~0.00375%.
- SEBI turnover fee: Rs 10 / crore = 0.0001%.
- Stamp duty (BUY side only): delivery 0.015%, intraday 0.003%.
- GST: 18% on (brokerage + exchange charges + SEBI fee).
- DP charge: flat per scrip per day on delivery SELL (Zerodha ~Rs 15.93).
- Brokerage: Zerodha delivery Rs 0; intraday min(0.03%, Rs 20)/order.
             Groww: min(0.1%, Rs 20), floor Rs 5 (configurable).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class BrokeragePlan:
    """Per-order brokerage: min(pct * turnover, flat_cap), floored at flat_min."""
    delivery_pct: float = 0.0
    delivery_cap: float = 0.0        # 0 cap with 0 pct = free delivery (Zerodha)
    intraday_pct: float = 0.0003     # 0.03%
    intraday_cap: float = 20.0
    flat_min: float = 0.0

    def order_brokerage(self, turnover: float, intraday: bool) -> float:
        pct = self.intraday_pct if intraday else self.delivery_pct
        cap = self.intraday_cap if intraday else self.delivery_cap
        fee = turnover * pct
        if cap > 0:
            fee = min(fee, cap)
        return max(fee, self.flat_min)


ZERODHA_PLAN = BrokeragePlan()  # defaults above are Zerodha's
GROWW_PLAN = BrokeragePlan(
    delivery_pct=0.001, delivery_cap=20.0,
    intraday_pct=0.001, intraday_cap=20.0,
    flat_min=5.0,
)


@dataclass
class CostConfig:
    stt_delivery: float = 0.001          # both sides
    stt_intraday_sell: float = 0.00025   # sell side only
    exchange_txn_nse: float = 0.0000297
    exchange_txn_bse: float = 0.0000375
    sebi_fee: float = 0.000001           # Rs 10 / crore
    stamp_delivery_buy: float = 0.00015  # buy side only
    stamp_intraday_buy: float = 0.00003
    gst_rate: float = 0.18
    dp_charge_per_sell: float = 15.93    # per scrip per day, delivery sells
    slippage_pct: float = 0.0005         # 0.05% default market-impact assumption
    brokerage: BrokeragePlan = field(default_factory=lambda: ZERODHA_PLAN)


@dataclass
class CostBreakdown:
    brokerage: float = 0.0
    stt: float = 0.0
    exchange_txn: float = 0.0
    sebi: float = 0.0
    stamp: float = 0.0
    gst: float = 0.0
    dp: float = 0.0

    @property
    def total(self) -> float:
        return (self.brokerage + self.stt + self.exchange_txn +
                self.sebi + self.stamp + self.gst + self.dp)

    def as_dict(self) -> dict[str, float]:
        return {
            "brokerage": round(self.brokerage, 2),
            "stt": round(self.stt, 2),
            "exchange_txn": round(self.exchange_txn, 2),
            "sebi": round(self.sebi, 2),
            "stamp_duty": round(self.stamp, 2),
            "gst": round(self.gst, 2),
            "dp_charge": round(self.dp, 2),
            "total": round(self.total, 2),
        }


def transaction_cost(
    price: float,
    quantity: int,
    side: str,                 # "BUY" | "SELL"
    intraday: bool,
    exchange: str = "NSE",
    cfg: CostConfig | None = None,
) -> CostBreakdown:
    """All-in cost of one executed order (excluding slippage, which the
    backtest engine applies to the fill price itself)."""
    cfg = cfg or CostConfig()
    turnover = price * quantity
    is_buy = side.upper() == "BUY"
    c = CostBreakdown()

    c.brokerage = cfg.brokerage.order_brokerage(turnover, intraday)

    if intraday:
        if not is_buy:
            c.stt = turnover * cfg.stt_intraday_sell
        if is_buy:
            c.stamp = turnover * cfg.stamp_intraday_buy
    else:
        c.stt = turnover * cfg.stt_delivery
        if is_buy:
            c.stamp = turnover * cfg.stamp_delivery_buy
        elif cfg.dp_charge_per_sell > 0:
            c.dp = cfg.dp_charge_per_sell

    rate = cfg.exchange_txn_nse if exchange.upper() == "NSE" else cfg.exchange_txn_bse
    c.exchange_txn = turnover * rate
    c.sebi = turnover * cfg.sebi_fee
    c.gst = cfg.gst_rate * (c.brokerage + c.exchange_txn + c.sebi)
    return c


def round_trip_cost_pct(price: float, quantity: int, intraday: bool,
                        exchange: str = "NSE", cfg: CostConfig | None = None) -> float:
    """Total buy+sell cost as a fraction of position value — the hurdle a
    trade must clear before it makes a single rupee. Useful for the agent to
    sanity-check whether an edge survives costs."""
    turnover = price * quantity
    if turnover <= 0:
        return 0.0
    buy = transaction_cost(price, quantity, "BUY", intraday, exchange, cfg).total
    sell = transaction_cost(price, quantity, "SELL", intraday, exchange, cfg).total
    return (buy + sell) / turnover
