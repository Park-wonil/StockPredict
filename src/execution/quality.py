"""Pre-trade execution quality estimates.

This module scores whether a proposed order is easy to execute without moving
the market.  It is API-free and consumes already-known orderbook/liquidity
metadata when available.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ExecutionQuality:
    score: int
    grade: str
    expected_slippage_pct: float | None
    spread_pct: float | None
    depth_ratio: float | None
    order_value_ratio: float | None
    action: str
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "grade": self.grade,
            "expected_slippage_pct": self.expected_slippage_pct,
            "spread_pct": self.spread_pct,
            "depth_ratio": self.depth_ratio,
            "order_value_ratio": self.order_value_ratio,
            "action": self.action,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
        }


def estimate_execution_quality(
    *,
    current_price: float,
    quantity: int,
    avg_daily_volume_krw: float | None = None,
    orderbook: dict[str, Any] | None = None,
    volume_ratio: float | None = None,
) -> ExecutionQuality:
    price = _positive_float(current_price)
    qty = max(0, int(quantity or 0))
    reasons: list[str] = []
    warnings: list[str] = []
    if price is None or qty <= 0:
        return ExecutionQuality(
            score=0,
            grade="F",
            expected_slippage_pct=None,
            spread_pct=None,
            depth_ratio=None,
            order_value_ratio=None,
            action="BLOCK",
            warnings=["가격 또는 수량 비정상"],
        )

    order_value = price * qty
    spread_pct = _spread_pct(orderbook)
    depth_ratio = _depth_ratio(orderbook, qty)
    order_value_ratio = None
    adv = _positive_float(avg_daily_volume_krw)
    if adv:
        order_value_ratio = order_value / adv

    score = 72
    expected_slippage = 0.05

    if spread_pct is None:
        warnings.append("호가 스프레드 데이터 없음")
        score -= 6
    elif spread_pct <= 0.15:
        reasons.append(f"스프레드 {spread_pct:.2f}% 양호")
        score += 8
        expected_slippage += spread_pct * 0.25
    elif spread_pct <= 0.40:
        warnings.append(f"스프레드 {spread_pct:.2f}% 주의")
        score -= 8
        expected_slippage += spread_pct * 0.50
    else:
        warnings.append(f"스프레드 {spread_pct:.2f}% 과다")
        score -= 22
        expected_slippage += spread_pct * 0.75

    if depth_ratio is None:
        warnings.append("호가 잔량 데이터 없음")
        score -= 5
    elif depth_ratio >= 5:
        reasons.append(f"반대호가 잔량 {depth_ratio:.1f}배")
        score += 8
    elif depth_ratio >= 2:
        score += 2
    else:
        warnings.append(f"반대호가 잔량 부족 {depth_ratio:.1f}배")
        score -= 18
        expected_slippage += 0.20

    if order_value_ratio is None:
        warnings.append("평균 거래대금 데이터 없음")
        score -= 4
    elif order_value_ratio <= 0.003:
        reasons.append("주문금액이 평균 거래대금 대비 작음")
        score += 8
    elif order_value_ratio <= 0.01:
        score += 2
        expected_slippage += 0.05
    elif order_value_ratio <= 0.03:
        warnings.append("주문금액이 평균 거래대금 대비 큼")
        score -= 12
        expected_slippage += 0.15
    else:
        warnings.append("주문금액이 평균 거래대금 대비 과다")
        score -= 28
        expected_slippage += 0.35

    vr = _positive_float(volume_ratio)
    if vr is not None:
        if vr >= 2:
            reasons.append(f"거래량 {vr:.1f}배로 체결 환경 개선")
            score += 5
        elif vr < 0.8:
            warnings.append(f"거래량 {vr:.1f}배로 체결 환경 약함")
            score -= 8

    score = int(max(0, min(100, round(score))))
    grade = _grade(score)
    if score >= 70:
        action = "OK"
    elif score >= 50:
        action = "REDUCE_SIZE"
    else:
        action = "AVOID_MARKET_ORDER"

    return ExecutionQuality(
        score=score,
        grade=grade,
        expected_slippage_pct=round(expected_slippage, 4),
        spread_pct=spread_pct,
        depth_ratio=depth_ratio,
        order_value_ratio=round(order_value_ratio, 6) if order_value_ratio is not None else None,
        action=action,
        reasons=reasons,
        warnings=warnings,
    )


def _spread_pct(orderbook: dict[str, Any] | None) -> float | None:
    if not orderbook:
        return None
    explicit = _positive_float(orderbook.get("spread_pct"))
    if explicit is not None:
        return explicit
    best_ask = _positive_float(orderbook.get("best_ask"))
    best_bid = _positive_float(orderbook.get("best_bid"))
    spread = _positive_float(orderbook.get("spread"))
    if best_ask and best_bid:
        midpoint = (best_ask + best_bid) / 2
        if midpoint > 0:
            return (best_ask - best_bid) / midpoint * 100
    if best_ask and spread:
        return spread / best_ask * 100
    return None


def _depth_ratio(orderbook: dict[str, Any] | None, qty: int) -> float | None:
    if not orderbook or qty <= 0:
        return None
    explicit = _positive_float(orderbook.get("depth_ratio"))
    if explicit is not None:
        return explicit
    ask_sizes = orderbook.get("ask_sizes") or []
    try:
        ask_depth = sum(float(v) for v in ask_sizes)
    except (TypeError, ValueError):
        return None
    if ask_depth <= 0:
        return None
    return ask_depth / qty


def _grade(score: int) -> str:
    if score >= 85:
        return "A"
    if score >= 70:
        return "B"
    if score >= 55:
        return "C"
    if score >= 40:
        return "D"
    return "F"


def _positive_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        value = float(value)
        if value <= 0:
            return None
        return value
    except (TypeError, ValueError):
        return None
