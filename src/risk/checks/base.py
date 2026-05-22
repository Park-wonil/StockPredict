"""AbstractRiskCheck — 모든 리스크 체크의 공통 인터페이스."""
from __future__ import annotations

from abc import ABC, abstractmethod

from src.risk.config import RiskConfig
from src.risk.models import RiskCheckResult, RiskContext, Severity
from src.core import get_logger


class AbstractRiskCheck(ABC):
    """
    각 리스크 체크는 이 클래스를 상속한다.

    - evaluate() : 단일 책임 — 하나의 리스크만 검사
    - _pass / _warn / _block / _emergency : 결과 생성 헬퍼
    - 외부 시스템 직접 호출 금지 — ctx에 필요한 데이터를 받는다
    """

    name: str = "abstract_check"

    def __init__(self, config: RiskConfig) -> None:
        self.config = config
        self._log = get_logger(f"risk.{self.name}")

    @abstractmethod
    def evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        """
        리스크 평가 실행.
        예외가 발생하면 WARN으로 처리 (시스템 오류로 인한 매매 차단 방지).
        """
        ...

    def safe_evaluate(self, ctx: RiskContext) -> RiskCheckResult:
        """예외 안전 래퍼 — 엔진이 이 메서드를 호출한다."""
        try:
            return self.evaluate(ctx)
        except Exception as e:
            self._log.error("체크 실행 오류 [%s]: %s", self.name, e, exc_info=True)
            return self._warn(
                f"체크 오류로 결과 불확실: {e}",
                {"error": str(e)},
            )

    # ── 결과 생성 헬퍼 ────────────────────────────────────────────────────

    def _pass(self, reason: str = "통과", details: dict = None) -> RiskCheckResult:
        self._log.debug("[PASS] %s: %s", self.name, reason)
        return RiskCheckResult(self.name, "PASS", reason, details or {})

    def _warn(self, reason: str, details: dict = None) -> RiskCheckResult:
        self._log.warning("[WARN] %s: %s", self.name, reason)
        return RiskCheckResult(self.name, "WARN", reason, details or {})

    def _block(self, reason: str, details: dict = None) -> RiskCheckResult:
        self._log.error("[BLOCK] %s: %s", self.name, reason)
        return RiskCheckResult(self.name, "BLOCK", reason, details or {})

    def _emergency(self, reason: str, details: dict = None) -> RiskCheckResult:
        self._log.critical("[EMERGENCY] %s: %s", self.name, reason)
        return RiskCheckResult(self.name, "EMERGENCY", reason, details or {})

    def _no_data(self, field: str) -> RiskCheckResult:
        """데이터 부족 시 WARN (판단 보류)."""
        return self._warn(
            f"데이터 부족 — {field} 없음. 판단 보류.",
            {"missing_field": field},
        )
