"""
체크 #10: Emergency Stop.

우선순위 최상위 — 이 체크가 EMERGENCY를 반환하면 다른 모든 체크를 건너뛴다.

트리거 조건:
  1. .EMERGENCY_STOP 파일 존재 (수동/외부 트리거)
  2. PortfolioState.is_emergency_stopped = True (프로그래밍적 트리거)
  3. 포트폴리오 드로우다운 > emergency_drawdown_pct (자동 트리거)
"""
from __future__ import annotations

from src.risk.models import RiskCheckResult, RiskContext
from .base import AbstractRiskCheck


class EmergencyStopCheck(AbstractRiskCheck):
    name = "emergency_stop"

    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        p = ctx.portfolio
        cfg = self.config

        # 1. 파일 기반 긴급 정지 (외부 트리거 — 가장 높은 우선순위)
        if cfg.emergency_stop_file.exists():
            return self._emergency(
                f"긴급 정지 파일 감지: {cfg.emergency_stop_file}",
                {"file": str(cfg.emergency_stop_file)},
            )

        # 2. 프로그래밍적 긴급 정지
        if p.is_emergency_stopped:
            return self._emergency(
                "포트폴리오 긴급 정지 상태",
                {"reason": "is_emergency_stopped=True"},
            )

        # 3. 드로우다운 자동 트리거
        if p.peak_value > 0:
            dd = p.drawdown_pct
            if dd >= cfg.emergency_drawdown_pct:
                return self._emergency(
                    f"드로우다운 {dd:.1f}% — 자동 긴급 정지 발동 (한도: {cfg.emergency_drawdown_pct}%)",
                    {"drawdown_pct": dd, "limit_pct": cfg.emergency_drawdown_pct,
                     "peak_value": p.peak_value, "current_value": p.total_value},
                )

        return self._pass("긴급 정지 없음")


def trigger_emergency_stop(config, reason: str = "수동 트리거") -> None:
    """긴급 정지 파일 생성 — 모든 매매 즉시 차단."""
    config.emergency_stop_file.write_text(
        f"EMERGENCY STOP\nReason: {reason}\n",
        encoding="utf-8",
    )


def clear_emergency_stop(config) -> bool:
    """긴급 정지 해제 (파일 삭제). 성공 여부 반환."""
    f = config.emergency_stop_file
    if f.exists():
        f.unlink()
        return True
    return False
