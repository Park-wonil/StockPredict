"""
체크 #5: 섹터 Exposure 제한.

단일 섹터 집중 투자 방지.
섹터 정보가 없으면 WARN (판단 보류).
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class SectorExposureCheck(AbstractRiskCheck):
    name = "sector_exposure"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        if ctx.request.action == "SELL":
            return self._pass("매도 청산 — 섹터 Exposure 체크 제외")

        req = ctx.request
        p = ctx.portfolio
        cfg = self.config

        sector = req.sector
        if not sector:
            return self._warn(
                "섹터 정보 없음 — Exposure 체크 불가. 판단 보류.",
                {"ticker": req.ticker},
            )

        # 현재 섹터 비중
        current_sector_pct = p.sector_exposure_pct(sector)

        # 이번 주문 추가 시 예상 섹터 비중
        new_position_value = req.order_value
        projected_sector_value = (
            current_sector_pct / 100 * p.total_value + new_position_value
        )
        projected_sector_pct = (
            projected_sector_value / max(p.total_value, 1) * 100
        )

        details = {
            "sector": sector,
            "current_sector_pct": round(current_sector_pct, 2),
            "projected_sector_pct": round(projected_sector_pct, 2),
            "limit_pct": cfg.max_sector_exposure_pct,
            "order_value": req.order_value,
        }

        if projected_sector_pct > cfg.max_sector_exposure_pct:
            return self._block(
                f"섹터 한도 초과: [{sector}] "
                f"현재 {current_sector_pct:.1f}% → "
                f"추가 후 {projected_sector_pct:.1f}% "
                f"(한도: {cfg.max_sector_exposure_pct:.0f}%)",
                details,
            )

        warn_threshold = cfg.max_sector_exposure_pct * 0.8
        if projected_sector_pct > warn_threshold:
            return self._warn(
                f"섹터 비중 경고: [{sector}] {projected_sector_pct:.1f}% "
                f"(한도 80%: {warn_threshold:.0f}%)",
                details,
            )

        return self._pass(
            f"섹터 비중 정상: [{sector}] → {projected_sector_pct:.1f}%",
            details,
        )
