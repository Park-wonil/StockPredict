"""
AbstractProvider + 서킷 브레이커.

서킷 브레이커 상태:
  CLOSED   : 정상 (요청 허용)
  OPEN     : 차단 (연속 실패 임계값 초과)
  HALF_OPEN: 복구 탐색 (단일 요청 허용, 성공 시 CLOSED)
"""
import time
from abc import ABC, abstractmethod
from typing import List, Optional

from src.market.exceptions import ProviderUnavailable
from src.core import get_logger

_FAILURE_THRESHOLD = 3        # 연속 실패 허용 횟수
_RECOVERY_TIMEOUT  = 600      # 서킷 오픈 후 복구 시도까지 대기 (초)


class AbstractProvider(ABC):
    name: str = "abstract"

    def __init__(self) -> None:
        self._failure_count: int = 0
        self._last_failure_ts: float = 0.0
        self._log = get_logger(f"market.provider.{self.name}")

    # ── 서킷 브레이커 ──────────────────────────────────────────────────────

    @property
    def _is_open(self) -> bool:
        """서킷이 OPEN(차단) 상태인지 반환."""
        if self._failure_count < _FAILURE_THRESHOLD:
            return False
        elapsed = time.time() - self._last_failure_ts
        if elapsed >= _RECOVERY_TIMEOUT:
            self._log.info("서킷 HALF_OPEN: 복구 탐색 시작")
            self._failure_count = _FAILURE_THRESHOLD - 1  # 한 번 더 허용
            return False
        return True

    def _record_success(self) -> None:
        self._failure_count = 0

    def _record_failure(self, error: Exception) -> None:
        self._failure_count += 1
        self._last_failure_ts = time.time()
        self._log.warning(
            "프로바이더 실패 #%d: %s", self._failure_count, error
        )
        if self._failure_count >= _FAILURE_THRESHOLD:
            self._log.error(
                "서킷 OPEN: %s — %d초 후 재시도",
                self.name, _RECOVERY_TIMEOUT,
            )

    def _guard(self, ticker: str) -> None:
        if self._is_open:
            from datetime import datetime, timedelta
            retry = datetime.fromtimestamp(
                self._last_failure_ts + _RECOVERY_TIMEOUT
            ).strftime("%H:%M:%S")
            raise ProviderUnavailable(self.name, retry)

    # ── 인터페이스 (서브클래스 구현) ──────────────────────────────────────

    @abstractmethod
    def fetch_market_summary(self, ticker: str) -> "MarketSummary":  # noqa: F821
        ...

    @abstractmethod
    def fetch_financial_statements(
        self, ticker: str, years: int = 3
    ) -> List["FinancialStatement"]:  # noqa: F821
        ...

    @abstractmethod
    def fetch_company_info(self, ticker: str) -> "CompanyInfo":  # noqa: F821
        ...

    @property
    @abstractmethod
    def supports_realtime(self) -> bool:
        """실시간(장중) 데이터 지원 여부."""
        ...

    @property
    @abstractmethod
    def requires_api_key(self) -> bool:
        ...
