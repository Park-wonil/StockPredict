"""
KIS(한국투자증권) 실시간 API 프로바이더.

상태: STUB — KIS_APPKEY / KIS_APPSECRET / KIS_ACCOUNT_NO 설정 시 활성화.
KIS OpenAPI: https://apiportal.koreainvestment.com/

지원 예정:
  - 실시간 시세 (WebSocket)
  - 호가창 (orderbook)
  - 주문 실행 (buy/sell)
  - 잔고 조회
  - 체결 확인

주의:
  KIS_PAPER_TRADING=true (기본) 상태에서는 모의 투자만 허용.
  실전 투자 전 반드시 KIS_PAPER_TRADING=false 명시 필요.
"""
from __future__ import annotations

from typing import List

from src.core import config, get_logger
from src.market.exceptions import DataNotAvailable
from src.market.models import CompanyInfo, FinancialStatement, Market, MarketSummary
from .base import AbstractProvider

_log = get_logger("market.kis")


class KisProvider(AbstractProvider):
    name = "kis"

    supports_realtime = True
    requires_api_key = True

    def fetch_market_summary(self, ticker: str) -> MarketSummary:
        self._require_keys()
        raise DataNotAvailable(self.name, "KIS 실시간 시세 구현 예정")

    def fetch_financial_statements(
        self, ticker: str, years: int = 3
    ) -> List[FinancialStatement]:
        raise DataNotAvailable(self.name, "KIS는 재무제표를 제공하지 않음 (DART 사용)")

    def fetch_company_info(self, ticker: str) -> CompanyInfo:
        self._require_keys()
        raise DataNotAvailable(self.name, "KIS 기업 정보 구현 예정")

    def _require_keys(self) -> None:
        if not config.has_kis:
            raise DataNotAvailable(
                self.name,
                "KIS_APPKEY / KIS_APPSECRET / KIS_ACCOUNT_NO 미설정"
            )
        if not config.kis_paper_trading:
            _log.warning(
                "⚠️  실전 투자 모드 활성화 — KIS_PAPER_TRADING=false"
            )
