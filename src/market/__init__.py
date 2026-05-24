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
from pathlib import Path

_bot_market = Path(__file__).resolve().parents[2] / "trading_bot" / "src" / "market"
if _bot_market.exists():
    __path__.append(str(_bot_market))

from .fetcher import MarketDataFetcher, MarketDataBundle
from .models import MarketSummary, FinancialStatement, CompanyInfo, Market, DataQualityReport
try:
    from .analysis import build_market_analysis
    from .macro import build_macro
    from .news_digest import build_news_digest
    from .universe import get_trading_value_top_universe
except ImportError:
    build_market_analysis = None
    build_macro = None
    build_news_digest = None
    get_trading_value_top_universe = None

__all__ = [
    "MarketDataFetcher",
    "MarketDataBundle",
    "MarketSummary",
    "FinancialStatement",
    "CompanyInfo",
    "Market",
    "DataQualityReport",
    "build_market_analysis",
    "build_macro",
    "build_news_digest",
    "get_trading_value_top_universe",
]
