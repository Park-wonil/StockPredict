"""
pykrx 기반 KRX 공식 데이터 프로바이더 (Primary).

특성:
  - API 키 불필요 (KRX 공식 데이터)
  - 한국 주식 시세/펀더멘털에 가장 신뢰도 높음
  - 실시간 아님 (전일 기준)
  - 쿼리 속도 느림 → 캐시 필수
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import List, Optional

import pandas as pd

from src.core import config, get_logger
from src.market.cache import cache
from src.market.exceptions import DataFetchError, DataNotAvailable
from src.market.models import (
    CompanyInfo,
    FinancialStatement,
    Market,
    MarketSummary,
    PriceBar,
)
from .base import AbstractProvider

_log = get_logger("market.pykrx")

_KOSPI_CACHE: Optional[set] = None
_KOSDAQ_CACHE: Optional[set] = None


def _load_pykrx():
    try:
        from pykrx import stock
        return stock
    except ImportError as e:
        raise DataNotAvailable("pykrx", f"pykrx 미설치: {e}")


def _detect_market(ticker: str, stock) -> Market:
    global _KOSPI_CACHE, _KOSDAQ_CACHE

    cache_key = f"market_lists_{date.today().isoformat()}"
    cached = cache.get(cache_key, config.cache_ttl_company_seconds)
    if cached:
        kospi = set(cached.get("kospi", []))
        kosdaq = set(cached.get("kosdaq", []))
    else:
        try:
            today_str = date.today().strftime("%Y%m%d")
            kospi = set(stock.get_market_ticker_list(today_str, market="KOSPI"))
            kosdaq = set(stock.get_market_ticker_list(today_str, market="KOSDAQ"))
            cache.set(cache_key, {"kospi": list(kospi), "kosdaq": list(kosdaq)})
        except Exception:
            return Market.UNKNOWN

    if ticker in kospi:
        return Market.KOSPI
    if ticker in kosdaq:
        return Market.KOSDAQ
    return Market.UNKNOWN


def _last_trading_day() -> str:
    """장 마감 기준 최근 거래일 (주말 건너뜀)."""
    d = date.today()
    if d.weekday() == 5:
        d -= timedelta(days=1)
    elif d.weekday() == 6:
        d -= timedelta(days=2)
    return d.strftime("%Y%m%d")


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """pykrx 컬럼명(한글/영문 혼재)을 영문으로 정규화."""
    rename_map = {
        "시가": "open", "고가": "high", "저가": "low",
        "종가": "close", "거래량": "volume", "거래대금": "value",
        "Open": "open", "High": "high", "Low": "low",
        "Close": "close", "Volume": "volume",
    }
    return df.rename(columns={k: v for k, v in rename_map.items() if k in df.columns})


class PykrxProvider(AbstractProvider):
    name = "pykrx"

    supports_realtime = False
    requires_api_key = False

    # ── AbstractProvider 구현 ──────────────────────────────────────────────

    def fetch_market_summary(self, ticker: str) -> MarketSummary:
        self._guard(ticker)

        cache_key = f"{ticker}_summary_{date.today().isoformat()}"
        cached = cache.get(cache_key, config.cache_ttl_price_seconds)
        if cached:
            return self._dict_to_summary(ticker, cached)

        try:
            summary = self._build_summary(ticker)
            cache.set(cache_key, self._summary_to_dict(summary))
            self._record_success()
            return summary
        except Exception as e:
            self._record_failure(e)
            raise DataFetchError(self.name, ticker, str(e)) from e

    def fetch_financial_statements(
        self, ticker: str, years: int = 3
    ) -> List[FinancialStatement]:
        # pykrx는 재무제표 데이터를 제공하지 않음 → 빈 리스트 반환 (yfinance fallback 사용)
        return []

    def fetch_company_info(self, ticker: str) -> CompanyInfo:
        self._guard(ticker)

        cache_key = f"{ticker}_info_{date.today().isoformat()}"
        cached = cache.get(cache_key, config.cache_ttl_company_seconds)
        if cached:
            return CompanyInfo(
                ticker=ticker,
                name=cached.get("name", ticker),
                market=Market(cached.get("market", "UNKNOWN")),
                source=self.name,
            )

        try:
            stock = _load_pykrx()
            name = stock.get_market_ticker_name(ticker)
            market = _detect_market(ticker, stock)
            info = CompanyInfo(ticker=ticker, name=name or ticker, market=market, source=self.name)
            cache.set(cache_key, {"name": info.name, "market": info.market.value})
            self._record_success()
            return info
        except Exception as e:
            self._record_failure(e)
            raise DataFetchError(self.name, ticker, str(e)) from e

    # ── 내부 구현 ──────────────────────────────────────────────────────────

    def _build_summary(self, ticker: str) -> MarketSummary:
        stock = _load_pykrx()

        today_str = _last_trading_day()
        start_2y = (date.today() - timedelta(days=730)).strftime("%Y%m%d")
        start_1m = (date.today() - timedelta(days=30)).strftime("%Y%m%d")

        df_ohlcv = stock.get_market_ohlcv_by_date(start_2y, today_str, ticker)
        if df_ohlcv is None or df_ohlcv.empty:
            raise ValueError(f"OHLCV 데이터 없음: {ticker}")

        df_ohlcv = _normalize_ohlcv(df_ohlcv)

        closes = df_ohlcv["close"]
        volumes = df_ohlcv["volume"]
        current = float(closes.iloc[-1])

        hist_252 = closes.tail(252)
        hist_63  = closes.tail(63)
        hist_21  = closes.tail(21)

        bars = [
            PriceBar(
                date=idx.date() if hasattr(idx, "date") else idx,
                open=float(row["open"]) if "open" in df_ohlcv.columns else 0.0,
                high=float(row["high"]) if "high" in df_ohlcv.columns else 0.0,
                low=float(row["low"]) if "low" in df_ohlcv.columns else 0.0,
                close=float(row["close"]),
                volume=int(row["volume"]),
            )
            for idx, row in df_ohlcv.tail(504).iterrows()
        ]

        def pct(series, n) -> Optional[float]:
            if len(series) > n:
                return float((series.iloc[-1] / series.iloc[-n] - 1) * 100)
            return None

        # 펀더멘털 (PER/PBR/DIV)
        per = pbr = eps = bps = div_yield = None
        try:
            df_fund = stock.get_market_fundamental_by_date(
                start_1m, today_str, ticker
            )
            if df_fund is not None and not df_fund.empty:
                last = df_fund.iloc[-1]
                per = _safe_float(last.get("PER"))
                pbr = _safe_float(last.get("PBR"))
                eps = _safe_float(last.get("EPS"))
                bps = _safe_float(last.get("BPS"))
                div = _safe_float(last.get("DIV"))
                div_yield = div / 100 if div else None
        except Exception as e:
            _log.debug("펀더멘털 수집 실패 [%s]: %s", ticker, e)

        # 시가총액
        market_cap = None
        try:
            df_cap = stock.get_market_cap_by_date(
                today_str, today_str, ticker
            )
            if df_cap is not None and not df_cap.empty:
                col = "시가총액" if "시가총액" in df_cap.columns else df_cap.columns[0]
                market_cap = _safe_float(df_cap.iloc[-1][col])
        except Exception as e:
            _log.debug("시가총액 수집 실패 [%s]: %s", ticker, e)

        market = _detect_market(ticker, stock)

        summary = MarketSummary(
            ticker=ticker,
            as_of=date.today(),
            current_price=current,
            market=market,
            high_52w=float(hist_252.max()) if not hist_252.empty else None,
            low_52w=float(hist_252.min()) if not hist_252.empty else None,
            volume_avg_20d=float(volumes.tail(20).mean()) if not volumes.empty else None,
            market_cap=market_cap,
            per=per,
            pbr=pbr,
            eps=eps,
            bps=bps,
            div_yield=div_yield,
            change_1d=pct(closes, 2),
            change_1m=pct(closes, 21),
            change_3m=pct(closes, 63),
            change_1y=pct(closes, 252),
            price_history=bars,
            source=self.name,
        )
        summary.validate()
        return summary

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
            "eps": s.eps,
            "bps": s.bps,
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
            eps=d.get("eps"),
            bps=d.get("bps"),
            div_yield=d.get("div_yield"),
            change_1d=d.get("change_1d"),
            change_1m=d.get("change_1m"),
            change_3m=d.get("change_3m"),
            change_1y=d.get("change_1y"),
            source=d.get("source", self.name),
        )


def _safe_float(v) -> Optional[float]:
    try:
        f = float(v)
        return None if (f != f or f == 0.0) else f  # NaN / zero guard
    except (TypeError, ValueError):
        return None
