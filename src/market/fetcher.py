"""
통합 MarketDataFetcher.

우선순위:
  시세  : pykrx → yfinance
  재무  : yfinance → (dart, KIS API 키 추가 시)
  기업정보: pykrx → yfinance

실패 전략:
  - 각 프로바이더는 서킷 브레이커로 보호됨
  - 모든 프로바이더 실패 시 AllProvidersFailedError 발생
  - 부분 데이터라도 수집된 경우 DataQualityReport에 경고 기록

반환값:
  MarketDataBundle — 구조화된 데이터 + 하위 호환 dict(legacy_dict)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from src.core import get_logger
from src.market.exceptions import AllProvidersFailedError, DataError
from src.market.models import (
    CompanyInfo,
    DataQualityReport,
    FinancialStatement,
    Market,
    MarketSummary,
)
from src.market.providers.pykrx_provider import PykrxProvider
from src.market.providers.yfinance_provider import YfinanceProvider

_log = get_logger("market.fetcher")


@dataclass
class MarketDataBundle:
    """모든 수집 데이터를 담는 컨테이너."""

    ticker: str
    company: CompanyInfo
    summary: MarketSummary
    statements: List[FinancialStatement]
    quality: DataQualityReport

    # 기존 ai/analytics 모듈 하위 호환용 dict
    legacy_dict: dict = field(default_factory=dict)


class MarketDataFetcher:
    def __init__(self) -> None:
        self._pykrx = PykrxProvider()
        self._yfinance = YfinanceProvider()

    # ── Public API ─────────────────────────────────────────────────────────

    def fetch(self, ticker: str) -> MarketDataBundle:
        ticker = ticker.upper().strip()
        _log.info("데이터 수집 시작: %s", ticker)

        errors: list = []
        warnings: list = []

        # ── 1. 시세 수집: pykrx(OHLCV) + yfinance(펀더멘털) 병합 ──────────
        summary: Optional[MarketSummary] = None
        price_source = ""

        pykrx_summary: Optional[MarketSummary] = None
        yf_summary: Optional[MarketSummary] = None

        try:
            pykrx_summary = self._pykrx.fetch_market_summary(ticker)
            price_source = self._pykrx.name
            _log.info("pykrx 가격 수집 성공: %.0f원", pykrx_summary.current_price)
        except DataError as e:
            errors.append(e)
            _log.warning("pykrx 실패: %s", e)

        try:
            yf_summary = self._yfinance.fetch_market_summary(ticker)
            if not price_source:
                price_source = self._yfinance.name
        except DataError as e:
            errors.append(e)
            _log.warning("yfinance 실패: %s", e)

        if pykrx_summary is None and yf_summary is None:
            raise AllProvidersFailedError(ticker, "market_summary", errors)

        # pykrx 기본, yfinance로 누락 필드 보완
        summary = _merge_summaries(pykrx_summary, yf_summary, price_source)

        # ── 2. 기업 정보 (pykrx → yfinance) ──────────────────────────────
        company: Optional[CompanyInfo] = None
        for provider in (self._pykrx, self._yfinance):
            try:
                company = provider.fetch_company_info(ticker)
                # pykrx가 Market을 알고 있으면 summary에 반영
                if company.market != Market.UNKNOWN:
                    summary.market = company.market
                break
            except DataError as e:
                warnings.append(str(e))

        if company is None:
            company = CompanyInfo(ticker=ticker, name=ticker, market=summary.market, source="fallback")

        # ── 3. 재무제표 (yfinance, 나중에 DART 우선) ──────────────────────
        statements: List[FinancialStatement] = []
        fin_source = ""
        try:
            statements = self._yfinance.fetch_financial_statements(ticker, years=3)
            fin_source = "yfinance"
            _log.info("재무제표 수집 성공: %d건", len(statements))
        except DataError as e:
            warnings.append(f"재무제표 수집 실패: {e}")
            _log.warning("재무제표 수집 실패: %s", e)

        # ── 4. 품질 리포트 ─────────────────────────────────────────────────
        price_fields = ["current_price", "high_52w", "low_52w", "volume_avg_20d",
                        "market_cap", "per", "pbr", "change_1m", "change_3m", "change_1y"]
        filled = sum(1 for f in price_fields if getattr(summary, f, None) is not None)
        price_coverage = filled / len(price_fields)

        fin_fields = ["revenue", "operating_income", "net_income", "total_assets",
                      "total_equity", "total_debt", "cash"]
        if statements:
            s = statements[0]
            fin_filled = sum(1 for f in fin_fields if getattr(s, f, None) is not None)
            fin_coverage = fin_filled / len(fin_fields)
        else:
            fin_coverage = 0.0

        quality = DataQualityReport(
            ticker=ticker,
            as_of=datetime.now(),
            price_source=price_source,
            price_coverage=price_coverage,
            financials_source=fin_source,
            financials_coverage=fin_coverage,
            warnings=warnings,
            errors=[str(e) for e in errors if e not in warnings],
        )

        if not quality.is_reliable:
            _log.warning(
                "데이터 품질 경고 [%s]: 시세커버리지=%.0f%%, 오류=%d건",
                ticker, price_coverage * 100, len(quality.errors),
            )

        # ── 5. 하위 호환 dict 생성 ─────────────────────────────────────────
        legacy = _build_legacy_dict(ticker, company, summary, statements)

        return MarketDataBundle(
            ticker=ticker,
            company=company,
            summary=summary,
            statements=statements,
            quality=quality,
            legacy_dict=legacy,
        )


def _merge_summaries(
    primary: Optional[MarketSummary],
    secondary: Optional[MarketSummary],
    price_source: str,
) -> MarketSummary:
    """
    primary(pykrx)의 가격 데이터를 기반으로,
    누락된 펀더멘털 필드를 secondary(yfinance)에서 채운다.
    """
    if primary is None:
        return secondary  # type: ignore[return-value]
    if secondary is None:
        return primary

    def _fill(attr: str) -> None:
        if getattr(primary, attr) is None and getattr(secondary, attr) is not None:
            setattr(primary, attr, getattr(secondary, attr))

    # 펀더멘털 필드만 보완 (가격 우선순위는 pykrx)
    for f in ("per", "pbr", "eps", "bps", "div_yield", "market_cap"):
        _fill(f)

    # Market 정보가 UNKNOWN이면 보완
    if primary.market == Market.UNKNOWN and secondary.market != Market.UNKNOWN:
        primary.market = secondary.market

    # price_history가 없으면 secondary 사용
    if not primary.price_history and secondary.price_history:
        primary.price_history = secondary.price_history

    primary.source = price_source
    return primary


def _build_legacy_dict(
    ticker: str,
    company: CompanyInfo,
    summary: MarketSummary,
    statements: List[FinancialStatement],
) -> dict:
    """
    기존 analytics.metrics / ai.orchestrator 코드가 기대하는 dict 형식.
    새 코드는 직접 MarketDataBundle 필드를 사용할 것.
    """
    suffix_map = {Market.KOSPI: ".KS", Market.KOSDAQ: ".KQ", Market.UNKNOWN: ".KS"}
    suffix = suffix_map.get(summary.market, ".KS")

    info = {
        "longName": company.name,
        "shortName": company.name,
        "sector": company.sector or "N/A",
        "industry": company.industry or "N/A",
        "longBusinessSummary": company.description or "",
        "fullTimeEmployees": company.employees,
        "currency": "KRW",
        "currentPrice": summary.current_price,
        "regularMarketPrice": summary.current_price,
        "marketCap": summary.market_cap,
        "fiftyTwoWeekHigh": summary.high_52w,
        "fiftyTwoWeekLow": summary.low_52w,
        "trailingPE": summary.per,
        "forwardPE": None,
        "priceToBook": summary.pbr,
        "priceToSalesTrailing12Months": None,
        "enterpriseToEbitda": None,
        "dividendYield": summary.div_yield,
        "beta": None,
        "enterpriseValue": None,
    }

    # 재무 데이터 변환
    income_annual: dict = {}
    balance_annual: dict = {}
    cashflow_annual: dict = {}

    for stmt in statements:
        date_key = stmt.period_end.isoformat()
        income_annual[date_key] = _income_row(stmt)
        balance_annual[date_key] = _balance_row(stmt)
        cashflow_annual[date_key] = _cashflow_row(stmt)

    return {
        "ticker": ticker,
        "suffix": suffix,
        "full_ticker": f"{ticker}{suffix}",
        "info": info,
        "income_statement": {"annual": income_annual, "quarterly": {}},
        "balance_sheet": {"annual": balance_annual, "quarterly": {}},
        "cash_flow": {"annual": cashflow_annual, "quarterly": {}},
        "price_history": {
            "current": summary.current_price,
            "high_52w": summary.high_52w,
            "low_52w": summary.low_52w,
            "change_1m": summary.change_1m,
            "change_3m": summary.change_3m,
            "change_1y": summary.change_1y,
            "volume_avg_20d": summary.volume_avg_20d,
        },
    }


def _income_row(s: FinancialStatement) -> dict:
    return {k: v for k, v in {
        "Total Revenue": s.revenue,
        "Gross Profit": s.gross_profit,
        "Operating Income": s.operating_income,
        "Net Income": s.net_income,
    }.items() if v is not None}


def _balance_row(s: FinancialStatement) -> dict:
    return {k: v for k, v in {
        "Total Assets": s.total_assets,
        "Stockholders Equity": s.total_equity,
        "Total Debt": s.total_debt,
        "Cash And Cash Equivalents": s.cash,
        "Current Assets": s.current_assets,
        "Current Liabilities": s.current_liabilities,
    }.items() if v is not None}


def _cashflow_row(s: FinancialStatement) -> dict:
    return {k: v for k, v in {
        "Operating Cash Flow": s.operating_cashflow,
        "Capital Expenditure": s.capex,
    }.items() if v is not None}
