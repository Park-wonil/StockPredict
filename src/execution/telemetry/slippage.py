"""슬리피지 계산 — 의도 가격 대비 실제 체결 가격 차이."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SlippageResult:
    slippage_krw: float
    slippage_bps: float
    side_sign: int          # BUY=+1, SELL=-1 (불리한 방향이 양수)
    intended_price: float
    fill_price: float
    fill_qty: int


def calculate_slippage(
    *,
    fill_price: float,
    fill_qty: int,
    side: str,
    intended_price: Optional[float] = None,
    market_price_at_order: Optional[float] = None,
) -> Optional[SlippageResult]:
    """
    슬리피지 계산.

    의도 가격 우선순위:
      1. intended_price (지정가 주문의 limit_price)
      2. market_price_at_order (시장가 주문의 주문 시점 mid price)
      3. None → 계산 불가

    BUY: fill_price > intended_price → 불리 (양수 slippage)
    SELL: fill_price < intended_price → 불리 (양수 slippage)
    """
    ref = intended_price or market_price_at_order
    if ref is None or ref <= 0 or fill_price <= 0 or fill_qty <= 0:
        return None

    side_sign = 1 if side.upper() == "BUY" else -1
    price_diff = (fill_price - ref) * side_sign
    slippage_krw = price_diff * fill_qty
    slippage_bps = (price_diff / ref) * 10_000

    return SlippageResult(
        slippage_krw=round(slippage_krw, 2),
        slippage_bps=round(slippage_bps, 4),
        side_sign=side_sign,
        intended_price=ref,
        fill_price=fill_price,
        fill_qty=fill_qty,
    )


def estimate_commission_krw(
    fill_value_krw: float,
    *,
    is_buy: bool,
    rate: float = 0.00015,  # KIS 기본 수수료율 0.015%
    tax_rate: float = 0.0018,  # 증권거래세 매도 0.18% (2024 기준)
) -> float:
    """KIS 수수료 + 증권거래세 추정."""
    commission = fill_value_krw * rate
    tax = 0.0 if is_buy else fill_value_krw * tax_rate
    return round(commission + tax, 2)
