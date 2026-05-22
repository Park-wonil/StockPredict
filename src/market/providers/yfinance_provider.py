"""
yfinance 기반 데이터 프로바이더 (Secondary fallback).

역할:
  - pykrx 실패 시 가격 데이터 대체
  - 재무제표 데이터 (Primary — pykrx는 재무 미지원)
  - 글로벌 맥락 데이터 (베타, EV/EBITDA 등)
"""
from __future__ import annotations

from datetime import date
from typing import List

import pandas as pd
import yfinance as yf

from src.core import config, get_logger
from src.market.cache import cache
from src.market.exceptions import DataFetchError
from src.market.models import (
    CompanyInfo,
    FinancialStatement,
    Market,
    MarketSummary,
    PriceBar,
)
from .base import AbstractProvider

_log = get_logger("market.yfinance")
_SUFFIXES = [".KS", ".KQ", ""]


class YfinanceProvider(AbstractProvider):
    name = "yfinance"

    supports_realtime = False
    requires_api_key = False

    # ── AbstractProvider 구현 ──────────────────────────────────────────────

    def fetch_market_summary(self, ticker: str) -> MarketSummary:
        self._guard(ticker)
        cache_key = f"yf_{ticker}_summary_{date.today().isoformat()}"
        cached = cache.get(cache_key, config.cache_ttl_price_seconds)
        if cached:
            return self._dict_to_summary(ticker, cached)

        try:
            yf_ticker, suffix = self._resolve(ticker)
            summary = self._build_summary(ticker, yf_ticker, suffix)
            cache.set(cache_key, self._summary_to_dict(summary))
            self._record_success()
            return summary
        except Exception as e:
            self._record_failure(e)
            raise DataFetchError(self.name, ticker, str(e)) from e

    def fetch_financial_statements(
        self, ticker: str, years: int = 3
    ) -> List[FinancialStatement]:
        self._guard(ticker)
        cache_key = f"yf_{ticker}_financials_{date.today().isoformat()}"
        cached = cache.get(cache_key, config.cache_ttl_fundamentals_seconds)
        if cached:
            return [self._dict_to_stmt(d) for d in cached]

        try:
            yf_ticker, _ = self._resolve(ticker)
            stmts = self._build_statements(ticker, yf_ticker, years)
            cache.set(cache_key, [self._stmt_to_dict(s) for s in stmts])
            self._record_success()
            return stmts
        except Exception as e:
            self._record_failure(e)
            raise DataFetchError(self.name, ticker, str(e)) from e

    def fetch_company_info(self, ticker: str) -> CompanyInfo:
        self._guard(ticker)
        cache_key = f"yf_{ticker}_info_{date.today().isoformat()}"
        cached = cache.get(cache_key, config.cache_ttl_company_seconds)
        if cached:
            return CompanyInfo(
                ticker=ticker,
                name=cached.get("name", ticker),
                market=Market(cached.get("market", "UNKNOWN")),
                sector=cached.get("sector"),
                industry=cached.get("industry"),
                description=cached.get("description"),
                employees=cached.get("employees"),
                source=self.name,
            )

        try:
            yf_ticker, suffix = self._resolve(ticker)
            info = yf_ticker.info or {}
            company = CompanyInfo(
                ticker=ticker,
                name=info.get("longName") or info.get("shortName") or ticker,
                market=self._market_from_suffix(suffix, info),
                sector=info.get("sector"),
                industry=info.get("industry"),
                description=(info.get("longBusinessSummary") or "")[:600] or None,
                employees=info.get("fullTimeEmployees"),
                source=self.name,
            )
            cache.set(cache_key, {
                "name": company.name,
                "market": company.market.value,
                "sector": company.sector,
                "industry": company.industry,
                "description": company.description,
                "employees": company.employees,
            })
            self._record_success()
            return company
        except Exception as e:
            self._record_failure(e)
            raise DataFetchError(self.name, ticker, str(e)) from e

    # ── 내부 구현 ──────────────────────────────────────────────────────────

    def _resolve(self, ticker: str):
        """유효한 yfinance ticker와 suffix를 탐색."""
        for suffix in _SUFFIXES:
            candidate = f"{ticker}{suffix}"
            try:
                t = yf.Ticker(candidate)
                info = t.info or {}
                if info.get("regularMarketPrice") or info.get("currentPrice") or info.get("previousClose"):
                    return t, suffix
            except Exception:
                continue
        t = yf.Ticker(f"{ticker}.KS")
        return t, ".KS"

    @staticmethod
    def _market_from_suffix(suffix: str, info: dict) -> Market:
        exchange = info.get("exchange", "")
        if suffix == ".KS" or exchange in ("KSE", "XKRX"):
            return Market.KOSPI
        if suffix == ".KQ" or exchange in ("KOQ", "XKOS"):
            return Market.KOSDAQ
        return Market.UNKNOWN

    def _build_summary(self, ticker: str, yf_ticker, suffix: str) -> MarketSummary:
        info = yf_ticker.info or {}
        hist = yf_ticker.history(period="2y")

        if hist.empty:
            raise ValueError(f"가격 이력 없음: {ticker}")

        closes = hist["Close"]
        volumes = hist["Volume"]

        bars = [
            PriceBar(
                date=idx.date() if hasattr(idx, "date") else idx,
                open=float(row.get("Open", 0)),
                high=float(row.get("High", 0)),
                low=float(row.get("Low", 0)),
                close=float(row["Close"]),
                volume=int(row.get("Volume", 0)),
            )
            for idx, row in hist.tail(504).iterrows()
        ]

        def pct(n):
            if len(closes) > n:
                return float((closes.iloc[-1] / closes.iloc[-n] - 1) * 100)
            return None

        current = (
            info.get("currentPrice")
            or info.get("regularMarketPrice")
            or float(closes.iloc[-1])
        )

        return MarketSummary(
            ticker=ticker,
            as_of=date.today(),
            current_price=float(current),
            market=self._market_from_suffix(suffix, info),
            high_52w=info.get("fiftyTwoWeekHigh") or float(closes.tail(252).max()),
            low_52w=info.get("fiftyTwoWeekLow") or float(closes.tail(252).min()),
            volume_avg_20d=float(volumes.tail(20).mean()),
            market_cap=info.get("marketCap"),
            per=info.get("trailingPE") or info.get("forwardPE"),
            pbr=info.get("priceToBook"),
            div_yield=info.get("dividendYield"),
            change_1d=pct(2),
            change_1m=pct(21),
            change_3m=pct(63),
            change_1y=pct(252),
            price_history=bars,
            source=self.name,
        )

    def _build_statements(
        self, ticker: str, yf_ticker, years: int
    ) -> List[FinancialStatement]:
        stmts: List[FinancialStatement] = []

        try:
            fin = yf_ticker.financials
            bs = yf_ticker.balance_sheet
            cf = yf_ticker.cashflow

            def _first(d: dict, *keys):
                for k in keys:
                    if k in d and d[k] is not None:
                        try:
                            return float(d[k])
                        except (TypeError, ValueError):
                            pass
                return None

            if fin is not None and not fin.empty:
                for col in list(fin.columns)[:years]:
                    p_fin = fin[col].to_dict()
                    p_bs  = bs[col].to_dict() if (bs is not None and col in bs.columns) else {}
                    p_cf  = cf[col].to_dict() if (cf is not None and col in cf.columns) else {}

                    period_end = col.date() if hasattr(col, "date") else date.today()

                    stmt = FinancialStatement(
                        ticker=ticker,
                        period_type="annual",
                        period_end=period_end,
                        revenue=_first(p_fin, "Total Revenue", "Revenue"),
                        gross_profit=_first(p_fin, "Gross Profit"),
                        operating_income=_first(
                            p_fin, "Operating Income", "EBIT", "Operating Income Or Loss"
                        ),
                        net_income=_first(p_fin, "Net Income"),
                        total_assets=_first(p_bs, "Total Assets"),
                        total_equity=_first(
                            p_bs, "Stockholders Equity", "Total Stockholder Equity"
                        ),
                        total_debt=_first(p_bs, "Total Debt", "Long Term Debt"),
                        cash=_first(
                            p_bs,
                            "Cash And Cash Equivalents",
                            "Cash",
                            "Cash And Short Term Investments",
                        ),
                        current_assets=_first(p_bs, "Current Assets"),
                        current_liabilities=_first(p_bs, "Current Liabilities"),
                        operating_cashflow=_first(
                            p_cf, "Operating Cash Flow", "Total Cash From Operating Activities"
                        ),
                        capex=_first(p_cf, "Capital Expenditure", "Capital Expenditures"),
                        source=self.name,
                    )
                    stmts.append(stmt)
        except Exception as e:
            _log.warning("재무제표 파싱 실패 [%s]: %s", ticker, e)

        return stmts

    # ── 직렬화 ─────────────────────────────────────────────────────────────

    def _summary_to_dict(self, s: MarketSummary) -> dict:
        return {
            "ticker": s.ticker,
            "as_of": s.as_of.isoformat(),
            "current_price": s.current_price,
            "market": s.market.value,
            "high_52w": s.high_52w,
            "low_52w": s.low_52w,
            "volume_avg_20d": s.volume_avg_20d,
            "market_cap": s.market_cap,
            "per": s.per,
            "pbr": s.pbr,
            "div_yield": s.div_yield,
            "change_1d": s.change_1d,
            "change_1m": s.change_1m,
            "change_3m": s.change_3m,
            "change_1y": s.change_1y,
            "source": s.source,
        }

    def _dict_to_summary(self, ticker: str, d: dict) -> MarketSummary:
        return MarketSummary(
            ticker=d.get("ticker", ticker),
            as_of=date.fromisoformat(d["as_of"]),
            current_price=d["current_price"],
            market=Market(d.get("market", "UNKNOWN")),
            high_52w=d.get("high_52w"),
            low_52w=d.get("low_52w"),
            volume_avg_20d=d.get("volume_avg_20d"),
            market_cap=d.get("market_cap"),
            per=d.get("per"),
            pbr=d.get("pbr"),
            div_yield=d.get("div_yield"),
            change_1d=d.get("change_1d"),
            change_1m=d.get("change_1m"),
            change_3m=d.get("change_3m"),
            change_1y=d.get("change_1y"),
            source=d.get("source", self.name),
        )

    def _stmt_to_dict(self, s: FinancialStatement) -> dict:
        return {
            "ticker": s.ticker,
            "period_type": s.period_type,
            "period_end": s.period_end.isoformat(),
            "revenue": s.revenue,
            "gross_profit": s.gross_profit,
            "operating_income": s.operating_income,
            "net_income": s.net_income,
            "total_assets": s.total_assets,
            "total_equity": s.total_equity,
            "total_debt": s.total_debt,
            "cash": s.cash,
            "current_assets": s.current_assets,
            "current_liabilities": s.current_liabilities,
            "operating_cashflow": s.operating_cashflow,
            "capex": s.capex,
            "source": s.source,
        }

    def _dict_to_stmt(self, d: dict) -> FinancialStatement:
        return FinancialStatement(
            ticker=d["ticker"],
            period_type=d["period_type"],
            period_end=date.fromisoformat(d["period_end"]),
            revenue=d.get("revenue"),
            gross_profit=d.get("gross_profit"),
            operating_income=d.get("operating_income"),
            net_income=d.get("net_income"),
            total_assets=d.get("total_assets"),
            total_equity=d.get("total_equity"),
            total_debt=d.get("total_debt"),
            cash=d.get("cash"),
            current_assets=d.get("current_assets"),
            current_liabilities=d.get("current_liabilities"),
            operating_cashflow=d.get("operating_cashflow"),
            capex=d.get("capex"),
            source=d.get("source", self.name),
        )
