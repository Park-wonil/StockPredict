"""
체크 #8: 유동성 부족 종목 차단.

주문 규모가 평균 거래량 대비 과도하면 시장 충격(market impact) 발생.
유동성 부족 → 슬리피지 급증 → 예상 체결가와 실제 체결가 괴리.

한국 중소형주 특성: 특정 시간대에 거래량 0인 구간도 존재.
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class LiquidityCheck(AbstractRiskCheck):
    name = "liquidity"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        req = ctx.request
        cfg = self.config

        avg_vol = ctx.avg_daily_volume
        avg_vol_krw = ctx.avg_daily_volume_krw

        # 평균 거래량 데이터 없음
        if avg_vol is None and avg_vol_krw is None:
            return self._no_data("avg_daily_volume")

        details: dict = {
            "ticker": req.ticker,
            "order_quantity": req.quantity,
            "order_value_krw": req.order_value,
        }

        # ── 절대 거래량 기준 (주) ──────────────────────────────────────────
        if avg_vol is not None:
            details["avg_daily_volume"] = avg_vol

            if avg_vol < cfg.min_avg_daily_volume:
                return self._block(
                    f"유동성 부족: 20일 평균 거래량 {avg_vol:,.0f}주 "
                    f"(최소 기준: {cfg.min_avg_daily_volume:,}주)",
                    details,
                )

            volume_ratio = req.quantity / avg_vol
            details["order_volume_ratio"] = round(volume_ratio, 4)

            if volume_ratio > cfg.max_order_volume_ratio:
                return self._block(
                    f"주문량 과다: 평균 거래량의 {volume_ratio*100:.1f}% "
                    f"(차단 기준: {cfg.max_order_volume_ratio*100:.0f}%). "
                    f"시장 충격 발생 가능.",
                    details,
                )

            if volume_ratio > cfg.warn_order_volume_ratio:
                return self._warn(
                    f"주문량 경고: 평균 거래량의 {volume_ratio*100:.1f}% "
                    f"(경고 기준: {cfg.warn_order_volume_ratio*100:.0f}%). "
                    f"슬리피지 증가 가능.",
                    details,
                )

        # ── 거래대금 기준 (KRW) ────────────────────────────────────────────
        if avg_vol_krw is not None and avg_vol_krw > 0:
            value_ratio = req.order_value / avg_vol_krw
            details["order_value_ratio"] = round(value_ratio, 4)
            details["avg_daily_volume_krw"] = avg_vol_krw

            if value_ratio > cfg.max_order_volume_ratio:
                return self._block(
                    f"거래대금 대비 주문 과다: 일 거래대금의 {value_ratio*100:.1f}%",
                    details,
                )

        return self._pass(
            f"유동성 정상: 거래량비 {details.get('order_volume_ratio', 0)*100:.2f}%",
            details,
        )
