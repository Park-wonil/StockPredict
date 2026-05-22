"""
DART(금융감독원 전자공시시스템) 재무제표 프로바이더.

등록: https://opendart.fss.or.kr/ (무료, 10,000 req/day)
.env에 DART_API_KEY=... 추가 후 활성화.

지원:
  - 연간/분기 재무제표 (손익계산서, 재무상태표, 현금흐름표)
  - 기업 개요 (corp_code, 업종, 주소)
"""
from __future__ import annotations

import time
from datetime import date
from typing import Dict, List, Optional

import requests

from src.core import config, get_logger
from src.market.exceptions import DataFetchError, DataNotAvailable
from src.market.models import CompanyInfo, FinancialStatement, Market, MarketSummary
from .base import AbstractProvider

_log = get_logger("market.dart")

_BASE = "https://opendart.fss.or.kr/api"
_TIMEOUT = 15
_MIN_INTERVAL = 0.12  # 초당 약 8회 한도

# 분기 report code: 연간=11014, 반기=11012, 1Q=11011, 3Q=11013
_ANNUAL_REPRT = "11014"
_ACNT_TYPES = ["IS", "BS", "CF"]  # 손익, 재무상태, 현금흐름


class DartProvider(AbstractProvider):
    name = "dart"
    supports_realtime = False
    requires_api_key = True

    def __init__(self) -> None:
        super().__init__()
        self._corp_code_cache: Dict[str, str] = {}
        self._last_req = 0.0

    # ── Public interface ───────────────────────────────────────────────────────

    def fetch_market_summary(self, ticker: str) -> MarketSummary:
        raise DataNotAvailable(self.name, "DART는 실시간 시세를 제공하지 않습니다")

    def fetch_financial_statements(
        self, ticker: str, years: int = 3
    ) -> List[FinancialStatement]:
        self._require_key()
        self._guard(ticker)

        corp_code = self._get_corp_code(ticker)
        statements: List[FinancialStatement] = []

        current_year = date.today().year
        for yr in range(current_year - 1, current_year - 1 - years, -1):
            try:
                stmt = self._fetch_year(ticker, corp_code, yr)
                if stmt:
                    statements.append(stmt)
            except Exception as e:
                _log.warning("[%s] %d년 재무제표 조회 실패: %s", ticker, yr, e)
                self._record_failure(e)

        if statements:
            self._record_success()
        return statements

    def fetch_company_info(self, ticker: str) -> CompanyInfo:
        self._require_key()
        self._guard(ticker)

        try:
            data = self._get(
                "company.json",
                {"stock_code": ticker},
            )
            return CompanyInfo(
                ticker=ticker,
                name=data.get("corp_name", ticker),
                market=self._detect_market(data.get("stock_mkt", "")),
                sector=data.get("induty_code", ""),
                industry=data.get("induty_code", ""),
                description=data.get("adres", ""),
                employees=None,
            )
        except Exception as e:
            _log.warning("[%s] DART 기업 정보 조회 실패: %s", ticker, e)
            raise DataFetchError(self.name, str(e)) from e

    # ── Internal ───────────────────────────────────────────────────────────────

    def _require_key(self) -> None:
        if not config.has_dart:
            raise DataNotAvailable(
                self.name,
                "DART_API_KEY 미설정. https://opendart.fss.or.kr/ 에서 무료 등록 후 "
                ".env에 DART_API_KEY=... 추가",
            )

    def _get_corp_code(self, ticker: str) -> str:
        if ticker in self._corp_code_cache:
            return self._corp_code_cache[ticker]
        data = self._get("company.json", {"stock_code": ticker})
        corp_code = data.get("corp_code", "")
        if not corp_code:
            raise DataNotAvailable(self.name, f"{ticker} corp_code 없음")
        self._corp_code_cache[ticker] = corp_code
        return corp_code

    def _fetch_year(
        self, ticker: str, corp_code: str, year: int
    ) -> Optional[FinancialStatement]:
        rows: Dict[str, Dict] = {}
        for acnt_type in _ACNT_TYPES:
            try:
                items = self._get_statements(corp_code, year, acnt_type)
                rows[acnt_type] = {r["account_nm"]: r for r in items}
            except Exception as e:
                _log.debug("[%s] %s %d 조회 실패: %s", ticker, acnt_type, year, e)

        if not rows:
            return None

        def amount(acnt_type: str, *names: str) -> Optional[float]:
            table = rows.get(acnt_type, {})
            for name in names:
                if name in table:
                    raw = table[name].get("thstrm_amount", "").replace(",", "").strip()
                    try:
                        return float(raw) if raw else None
                    except ValueError:
                        pass
            return None

        return FinancialStatement(
            ticker=ticker,
            period_type="annual",
            period_end=date(year, 12, 31),
            revenue=amount("IS", "매출액", "수익(매출액)"),
            gross_profit=amount("IS", "매출총이익"),
            operating_income=amount("IS", "영업이익"),
            net_income=amount("IS", "당기순이익"),
            total_assets=amount("BS", "자산총계"),
            total_equity=amount("BS", "자본총계"),
            total_debt=amount("BS", "부채총계"),
            cash=amount("BS", "현금및현금성자산"),
            current_assets=amount("BS", "유동자산"),
            current_liabilities=amount("BS", "유동부채"),
            operating_cashflow=amount("CF", "영업활동 현금흐름", "영업활동으로 인한 현금흐름"),
            capex=amount("CF", "유형자산의 취득", "유형자산 취득"),
            source="dart",
        )

    def _get_statements(
        self, corp_code: str, year: int, acnt_type: str
    ) -> List[Dict]:
        data = self._get(
            "fnlttSinglAcnt.json",
            {
                "corp_code": corp_code,
                "bsns_year": str(year),
                "reprt_code": _ANNUAL_REPRT,
                "fs_div": acnt_type,
            },
        )
        return data.get("list", [])

    def _get(self, endpoint: str, params: Dict) -> Dict:
        elapsed = time.monotonic() - self._last_req
        if elapsed < _MIN_INTERVAL:
            time.sleep(_MIN_INTERVAL - elapsed)

        url = f"{_BASE}/{endpoint}"
        params = {**params, "crtfc_key": config.dart_api_key}
        resp = requests.get(url, params=params, timeout=_TIMEOUT)
        self._last_req = time.monotonic()
        resp.raise_for_status()

        data = resp.json()
        status = data.get("status", "")
        if status not in ("000", "013"):  # 000=정상, 013=데이터없음
            msg = data.get("message", f"DART 오류 [{status}]")
            raise DataFetchError(self.name, msg)
        return data

    def _detect_market(self, mkt_str: str) -> Market:
        s = mkt_str.upper()
        if "KOSPI" in s or "유가" in s:
            return Market.KOSPI
        if "KOSDAQ" in s or "코스닥" in s:
            return Market.KOSDAQ
        return Market.UNKNOWN
