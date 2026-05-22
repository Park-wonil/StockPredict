"""
market/ — 시장 데이터 레이어
  fetcher.py          : 통합 MarketDataFetcher (진입점)
  models.py           : 타입 모델 (MarketSummary, FinancialStatement, ...)
  cache.py            : TTL 기반 파일 캐시
  exceptions.py       : 데이터 레이어 예외 계층
  providers/          : 데이터 소스 프로바이더
    pykrx_provider.py : KRX 공식 (Primary)
    yfinance_provider : Secondary fallback
    dart_provider.py  : DART 재무제표 (DART_API_KEY 필요)
    kis_provider.py   : KIS 실시간 API (KIS_APPKEY 필요)
"""
from .fetcher import MarketDataFetcher, MarketDataBundle
from .models import MarketSummary, FinancialStatement, CompanyInfo, Market, DataQualityReport

__all__ = [
    "MarketDataFetcher",
    "MarketDataBundle",
    "MarketSummary",
    "FinancialStatement",
    "CompanyInfo",
    "Market",
    "DataQualityReport",
]
