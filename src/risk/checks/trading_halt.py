"""
체크 #9: 거래정지 / VI(Volatility Interruption) 감지.

KIS 실시간 API 미연동 상태에서는 가격 급등락으로 VI를 추정한다.
  - KIS API 연동 시: 실제 VI/거래정지 상태 조회로 교체
  - 현재: 전일 대비 급등락(threshold 초과) → VI 의심 경고

한국 시장 VI 규정:
  - 개별 종목: 10% 이상 급등락 시 2분간 단일가 매매
  - 지수 기준 CB(서킷 브레이커): -8%, -15%, -20%
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class TradingHaltCheck(AbstractRiskCheck):
    name = "trading_halt"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        prev_close = ctx.prev_close
        current_price = ctx.request.price
        cfg = self.config

        if ctx.vi_status:
            details = {
                "ticker": ctx.request.ticker,
                "source": "KIS inquire-vi-status",
                "vi_status": ctx.vi_status,
            }
            if ctx.vi_status.get("is_vi"):
                return self._block(
                    f"VI 현황 감지: [{ctx.request.ticker}] KIS VI 목록에 포함",
                    details,
                )

        if prev_close is None or prev_close <= 0:
            return self._no_data("prev_close (VI 판단 불가)")

        change_pct = (current_price - prev_close) / prev_close * 100
        abs_change = abs(change_pct)

        details = {
            "ticker": ctx.request.ticker,
            "prev_close": prev_close,
            "current_price": current_price,
            "change_pct": round(change_pct, 2),
            "vi_block_threshold": cfg.vi_price_change_block_pct,
            "vi_warn_threshold": cfg.vi_price_change_warn_pct,
            "note": "KIS VI 조회 결과가 없거나 비어 있어 가격 급등락으로 VI 추정",
        }

        if abs_change >= cfg.vi_price_change_block_pct:
            return self._block(
                f"VI/거래정지 의심: 전일 대비 {change_pct:+.1f}% "
                f"(차단 기준: ±{cfg.vi_price_change_block_pct:.0f}%). "
                "KIS API 연동 후 실제 VI 상태 확인 권장.",
                details,
            )

        if abs_change >= cfg.vi_price_change_warn_pct:
            return self._warn(
                f"급등락 경고: 전일 대비 {change_pct:+.1f}% "
                f"(경고 기준: ±{cfg.vi_price_change_warn_pct:.0f}%). "
                "VI 발동 가능성 있음.",
                details,
            )

        return self._pass(
            f"정상 등락: {change_pct:+.1f}%",
            details,
        )
