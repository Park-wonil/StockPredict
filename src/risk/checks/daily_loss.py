"""
체크 #1: 일일 최대손실 제한.

당일 손익이 한도를 초과하면 신규 매수를 차단한다.
매도(청산)는 항상 허용 — 손실 차단이 추가 손실을 막아서는 안 된다.
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class DailyLossCheck(AbstractRiskCheck):
    name = "daily_loss"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        # 매도(청산)는 항상 통과
        if ctx.request.action == "SELL":
            return self._pass("매도 청산 — 일일 손실 체크 제외")

        p = ctx.portfolio
        cfg = self.config
        loss_pct = abs(min(p.today_pnl_pct, 0))  # 손실만 취함

        if loss_pct >= cfg.max_daily_loss_pct:
            return self._block(
                f"일일 최대손실 한도 초과: {p.today_pnl_pct:.2f}% "
                f"(한도: -{cfg.max_daily_loss_pct:.1f}%)",
                {
                    "today_pnl_pct": p.today_pnl_pct,
                    "today_pnl_krw": p.today_pnl_krw,
                    "limit_pct": cfg.max_daily_loss_pct,
                },
            )

        # 한도의 80% 이상 → 경고
        warn_threshold = cfg.max_daily_loss_pct * 0.8
        if loss_pct >= warn_threshold:
            return self._warn(
                f"일일 손실 경고: {p.today_pnl_pct:.2f}% "
                f"(한도 80%: -{warn_threshold:.1f}%)",
                {
                    "today_pnl_pct": p.today_pnl_pct,
                    "limit_pct": cfg.max_daily_loss_pct,
                    "usage_pct": loss_pct / cfg.max_daily_loss_pct * 100,
                },
            )

        return self._pass(
            f"일일 손익: {p.today_pnl_pct:+.2f}% (한도: -{cfg.max_daily_loss_pct:.1f}%)",
            {"today_pnl_pct": p.today_pnl_pct},
        )
