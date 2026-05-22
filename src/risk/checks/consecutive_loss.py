"""
체크 #2: 연속 손실 차단.

연속 N회 손실 후 강제 쿨다운.
"손실 복구"를 위한 무분별한 추가 매수를 방지한다.
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class ConsecutiveLossCheck(AbstractRiskCheck):
    name = "consecutive_loss"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        if ctx.request.action == "SELL":
            return self._pass("매도 청산 — 연속 손실 체크 제외")

        p = ctx.portfolio
        cfg = self.config
        n = p.consecutive_losses

        if n >= cfg.max_consecutive_losses:
            return self._block(
                f"연속 손실 {n}회 — 매수 차단 "
                f"(한도: {cfg.max_consecutive_losses}회). "
                "전략 점검 후 수동 해제 필요.",
                {
                    "consecutive_losses": n,
                    "limit": cfg.max_consecutive_losses,
                },
            )

        if n == cfg.max_consecutive_losses - 1:
            return self._warn(
                f"연속 손실 {n}회 — 다음 손실 시 매수 차단 경고",
                {"consecutive_losses": n, "limit": cfg.max_consecutive_losses},
            )

        return self._pass(
            f"연속 손실 {n}회 (한도: {cfg.max_consecutive_losses}회)",
            {"consecutive_losses": n},
        )
