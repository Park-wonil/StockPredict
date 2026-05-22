"""
체크 #6: 단일 종목 비중 제한.

포트폴리오에서 단일 종목이 차지하는 비중을 제한한다.
집중 투자로 인한 종목 특이 리스크(idiosyncratic risk) 방지.
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class PositionLimitCheck(AbstractRiskCheck):
    name = "position_limit"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        if ctx.request.action == "SELL":
            return self._pass("매도 청산 — 포지션 한도 체크 제외")

        req = ctx.request
        p = ctx.portfolio
        cfg = self.config

        if p.total_value <= 0:
            return self._warn("포트폴리오 총액 정보 없음", {"total_value": p.total_value})

        # 현재 해당 종목 비중
        current_pct = p.position_pct(req.ticker)

        # 이번 주문 추가 시 예상 비중
        current_pos = p.positions.get(req.ticker)
        current_value = current_pos.market_value if current_pos else 0.0
        projected_value = current_value + req.order_value
        projected_pct = projected_value / p.total_value * 100

        details = {
            "ticker": req.ticker,
            "current_position_pct": round(current_pct, 2),
            "projected_position_pct": round(projected_pct, 2),
            "order_value": req.order_value,
            "total_portfolio_value": p.total_value,
            "limit_pct": cfg.max_single_position_pct,
        }

        if projected_pct > cfg.max_single_position_pct:
            # 허용 가능한 최대 수량 계산
            max_allowed_value = cfg.max_single_position_pct / 100 * p.total_value
            max_additional_value = max(max_allowed_value - current_value, 0)
            max_qty = int(max_additional_value / req.price)
            details["max_allowed_quantity"] = max_qty

            return self._block(
                f"단일 종목 한도 초과: [{req.ticker}] "
                f"현재 {current_pct:.1f}% → "
                f"추가 후 {projected_pct:.1f}% "
                f"(한도: {cfg.max_single_position_pct:.0f}%). "
                f"최대 허용 수량: {max_qty}주",
                details,
            )

        if projected_pct > cfg.max_single_position_warn_pct:
            return self._warn(
                f"종목 집중도 경고: [{req.ticker}] → {projected_pct:.1f}%",
                details,
            )

        return self._pass(
            f"종목 비중 정상: [{req.ticker}] → {projected_pct:.1f}%",
            details,
        )
