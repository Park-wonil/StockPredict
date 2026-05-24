"""Portfolio-aware position sizing.

The strategy layer produces a candidate and a preliminary quantity.  This
module answers a separate question: how much of the portfolio should this idea
be allowed to consume after considering factor quality, concentration, cash,
and liquidity.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.risk.models import PortfolioState


@dataclass(frozen=True)
class SizingDecision:
    ticker: str
    requested_qty: int
    recommended_qty: int
    target_position_pct: float
    target_value_krw: float
    max_position_value_krw: float
    max_sector_value_krw: float | None
    max_liquidity_value_krw: float | None
    is_reduced: bool
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict[str, float | int | str | None] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "requested_qty": self.requested_qty,
            "recommended_qty": self.recommended_qty,
            "target_position_pct": self.target_position_pct,
            "target_value_krw": round(self.target_value_krw, 2),
            "max_position_value_krw": round(self.max_position_value_krw, 2),
            "max_sector_value_krw": (
                round(self.max_sector_value_krw, 2)
                if self.max_sector_value_krw is not None else None
            ),
            "max_liquidity_value_krw": (
                round(self.max_liquidity_value_krw, 2)
                if self.max_liquidity_value_krw is not None else None
            ),
            "is_reduced": self.is_reduced,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "metrics": dict(self.metrics),
        }


def size_candidate_position(
    candidate: dict[str, Any],
    portfolio: PortfolioState,
    *,
    current_price: float,
    requested_qty: int,
    max_single_position_pct: float = 5.0,
    max_sector_pct: float = 20.0,
    max_order_cash_pct: float = 20.0,
    max_order_volume_ratio: float = 0.03,
    min_order_qty: int = 1,
) -> SizingDecision:
    """Return a portfolio-aware quantity recommendation.

    The function is deterministic and API-free.  If data is missing, it falls
    back to the requested quantity and records warnings instead of blocking.
    """
    ticker = str(candidate.get("ticker") or "")
    price = _positive_float(current_price)
    requested_qty = max(0, int(requested_qty or 0))
    reasons: list[str] = []
    warnings: list[str] = []

    if requested_qty <= 0 or price is None:
        return SizingDecision(
            ticker=ticker,
            requested_qty=requested_qty,
            recommended_qty=0,
            target_position_pct=0.0,
            target_value_krw=0.0,
            max_position_value_krw=0.0,
            max_sector_value_krw=None,
            max_liquidity_value_krw=None,
            is_reduced=requested_qty > 0,
            warnings=["가격 또는 요청 수량이 비정상"],
        )

    total_value = max(float(portfolio.total_value or 0), 1.0)
    cash = max(float(portfolio.cash or 0), 0.0)
    current_position_value = portfolio.positions.get(ticker).market_value if ticker in portfolio.positions else 0.0

    factor_score = _candidate_factor_score(candidate)
    signal_score = _positive_float(candidate.get("screener_signal_score") or candidate.get("signal_score"))
    target_pct = _target_pct_from_quality(
        factor_score=factor_score,
        signal_score=signal_score,
        max_single_position_pct=max_single_position_pct,
    )

    max_position_value = max(total_value * max_single_position_pct / 100 - current_position_value, 0.0)
    target_value = max(total_value * target_pct / 100 - current_position_value, 0.0)
    cash_cap = cash * max_order_cash_pct / 100 if cash > 0 else requested_qty * price

    sector_cap = _sector_remaining_value(
        candidate.get("sector"),
        portfolio,
        max_sector_pct=max_sector_pct,
        total_value=total_value,
    )
    liquidity_cap = _liquidity_value_cap(
        candidate,
        max_order_volume_ratio=max_order_volume_ratio,
    )

    order_value_limit = min(
        requested_qty * price,
        max_position_value if max_position_value > 0 else requested_qty * price,
        target_value if target_value > 0 else requested_qty * price,
        cash_cap if cash_cap > 0 else requested_qty * price,
        sector_cap if sector_cap is not None else requested_qty * price,
        liquidity_cap if liquidity_cap is not None else requested_qty * price,
    )
    recommended_qty = int(order_value_limit // price)
    if recommended_qty <= 0 and requested_qty >= min_order_qty and order_value_limit >= price * 0.5:
        recommended_qty = min_order_qty
    recommended_qty = max(0, min(requested_qty, recommended_qty))

    if factor_score is None:
        warnings.append("팩터 점수 없음 - 기존 수량 중심으로 보수 계산")
    else:
        reasons.append(f"팩터 점수 {factor_score:.0f}점 기반 목표비중 {target_pct:.1f}%")
    if signal_score is not None:
        reasons.append(f"신호 점수 {signal_score:.0f}점 반영")
    if sector_cap is not None and sector_cap < requested_qty * price:
        warnings.append("섹터 한도 때문에 수량 축소")
    if liquidity_cap is not None and liquidity_cap < requested_qty * price:
        warnings.append("유동성 한도 때문에 수량 축소")
    if max_position_value < requested_qty * price:
        warnings.append("단일 종목 한도 때문에 수량 축소")
    if cash_cap < requested_qty * price:
        warnings.append("현금 사용 한도 때문에 수량 축소")
    if recommended_qty < requested_qty:
        reasons.append(f"포트폴리오 사이징 {requested_qty}주 -> {recommended_qty}주")

    return SizingDecision(
        ticker=ticker,
        requested_qty=requested_qty,
        recommended_qty=recommended_qty,
        target_position_pct=round(target_pct, 3),
        target_value_krw=target_value,
        max_position_value_krw=max_position_value,
        max_sector_value_krw=sector_cap,
        max_liquidity_value_krw=liquidity_cap,
        is_reduced=recommended_qty < requested_qty,
        reasons=reasons,
        warnings=warnings,
        metrics={
            "factor_score": factor_score,
            "signal_score": signal_score,
            "cash_cap_krw": round(cash_cap, 2),
            "current_position_value_krw": round(current_position_value, 2),
            "requested_value_krw": round(requested_qty * price, 2),
            "recommended_value_krw": round(recommended_qty * price, 2),
        },
    )


def _target_pct_from_quality(
    *,
    factor_score: float | None,
    signal_score: float | None,
    max_single_position_pct: float,
) -> float:
    if factor_score is None:
        target = max_single_position_pct * 0.45
    elif factor_score >= 80:
        target = max_single_position_pct * 0.95
    elif factor_score >= 65:
        target = max_single_position_pct * 0.75
    elif factor_score >= 50:
        target = max_single_position_pct * 0.55
    elif factor_score >= 35:
        target = max_single_position_pct * 0.35
    else:
        target = max_single_position_pct * 0.20

    if signal_score is not None:
        if signal_score >= 70:
            target *= 1.10
        elif signal_score < 35:
            target *= 0.75
    return max(0.1, min(max_single_position_pct, target))


def _sector_remaining_value(
    sector: Any,
    portfolio: PortfolioState,
    *,
    max_sector_pct: float,
    total_value: float,
) -> float | None:
    sector = str(sector or "").strip()
    if not sector:
        return None
    current = sum(
        p.market_value for p in portfolio.positions.values()
        if str(p.sector or "").strip() == sector
    )
    return max(total_value * max_sector_pct / 100 - current, 0.0)


def _liquidity_value_cap(
    candidate: dict[str, Any],
    *,
    max_order_volume_ratio: float,
) -> float | None:
    for key in ("avg_daily_volume_krw", "trading_value", "avg_trading_value_20d"):
        value = _positive_float(candidate.get(key))
        if value:
            return value * max_order_volume_ratio
    avg_volume = _positive_float(candidate.get("avg_volume_20d"))
    price = _positive_float(candidate.get("current") or candidate.get("open"))
    if avg_volume and price:
        return avg_volume * price * max_order_volume_ratio
    return None


def _candidate_factor_score(candidate: dict[str, Any]) -> float | None:
    direct = _positive_float(candidate.get("factor_score"))
    if direct is not None:
        return max(0.0, min(100.0, direct))
    factor = candidate.get("factor")
    if isinstance(factor, dict):
        nested = _positive_float(factor.get("total_score"))
        if nested is not None:
            return max(0.0, min(100.0, nested))
    return None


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
