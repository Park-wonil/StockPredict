"""
체크 #4: 시장 붕괴 감지.

KOSPI 급락 + 포트폴리오 드로우다운 종합 평가.
시장 붕괴 시 개별 종목 분석은 의미 없다 — 전체 매수 차단.
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class MarketCrashCheck(AbstractRiskCheck):
    name = "market_crash"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        if ctx.request.action == "SELL":
            return self._pass("매도 청산 — 시장 붕괴 체크 제외")

        p = ctx.portfolio
        cfg = self.config
        index_chg = ctx.index_change_pct
        dd = p.drawdown_pct

        details: dict = {
            "index_change_pct": index_chg,
            "portfolio_drawdown_pct": round(dd, 2),
        }

        # 포트폴리오 드로우다운 체크
        if dd >= cfg.portfolio_drawdown_block_pct:
            return self._block(
                f"포트폴리오 드로우다운 {dd:.1f}% — 매수 차단 "
                f"(한도: {cfg.portfolio_drawdown_block_pct:.0f}%)",
                details,
            )

        # KOSPI 급락 체크
        if index_chg is None:
            # 데이터 없으면 포트폴리오 드로우다운만 평가
            if dd >= cfg.portfolio_drawdown_warn_pct:
                return self._warn(
                    f"포트폴리오 드로우다운 경고: {dd:.1f}% "
                    f"(KOSPI 데이터 없음)",
                    details,
                )
            return self._pass("시장 붕괴 신호 없음 (KOSPI 데이터 미제공)", details)

        # KOSPI + 드로우다운 복합 평가
        if index_chg <= -cfg.market_crash_block_pct:
            return self._block(
                f"시장 붕괴 차단: KOSPI {index_chg:.1f}% "
                f"(차단 기준: -{cfg.market_crash_block_pct:.1f}%)",
                details,
            )

        crash_warn = (
            index_chg <= -cfg.market_crash_warn_pct or
            dd >= cfg.portfolio_drawdown_warn_pct
        )
        if crash_warn:
            reasons = []
            if index_chg <= -cfg.market_crash_warn_pct:
                reasons.append(f"KOSPI {index_chg:.1f}%")
            if dd >= cfg.portfolio_drawdown_warn_pct:
                reasons.append(f"포트폴리오 드로우다운 {dd:.1f}%")
            return self._warn(
                f"시장 하락 경고: {' / '.join(reasons)}",
                details,
            )

        return self._pass(
            f"시장 정상: KOSPI {index_chg:+.1f}% | DD {dd:.1f}%",
            details,
        )
