"""
시장 데이터 타입 모델.
모든 데이터는 source(출처)와 fetched_at(수집 시각)을 포함한다.
"""
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import List, Optional


class Market(str, Enum):
    KOSPI = "KOSPI"
    KOSDAQ = "KOSDAQ"
    UNKNOWN = "UNKNOWN"


@dataclass
class PriceBar:
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int

    def validate(self) -> None:
        if self.high < self.low:
            raise ValueError(f"high({self.high}) < low({self.low})")
        if self.close <= 0 or self.open <= 0:
            raise ValueError(f"비정상 가격: open={self.open}, close={self.close}")
        if self.volume < 0:
            raise ValueError(f"음수 거래량: {self.volume}")


@dataclass
class MarketSummary:
    ticker: str
    as_of: date
    current_price: float
    market: Market

    high_52w: Optional[float] = None
    low_52w: Optional[float] = None
    volume_avg_20d: Optional[float] = None
    market_cap: Optional[float] = None

    per: Optional[float] = None
    pbr: Optional[float] = None
    eps: Optional[float] = None
    bps: Optional[float] = None
    div_yield: Optional[float] = None  # 배당수익률 (0~1)

    change_1d: Optional[float] = None   # % 수익률
    change_1m: Optional[float] = None
    change_3m: Optional[float] = None
    change_1y: Optional[float] = None

    price_history: List[PriceBar] = field(default_factory=list)

    source: str = ""
    fetched_at: datetime = field(default_factory=datetime.now)

    def validate(self) -> None:
        if self.current_price <= 0:
            raise ValueError(f"비정상 현재가: {self.current_price}")
        if (
            self.high_52w is not None
            and self.low_52w is not None
            and self.high_52w < self.low_52w
        ):
            raise ValueError("52주 최고 < 52주 최저")


@dataclass
class FinancialStatement:
    ticker: str
    period_type: str   # 'annual' | 'quarterly'
    period_end: date

    revenue: Optional[float] = None
    gross_profit: Optional[float] = None
    operating_income: Optional[float] = None
    net_income: Optional[float] = None

    total_assets: Optional[float] = None
    total_equity: Optional[float] = None
    total_debt: Optional[float] = None
    cash: Optional[float] = None
    current_assets: Optional[float] = None
    current_liabilities: Optional[float] = None

    operating_cashflow: Optional[float] = None
    capex: Optional[float] = None   # 음수로 저장

    source: str = ""
    fetched_at: datetime = field(default_factory=datetime.now)

    # ── 파생 지표 ──────────────────────────────────────────────────────────

    @property
    def fcf(self) -> Optional[float]:
        if self.operating_cashflow is not None and self.capex is not None:
            return self.operating_cashflow + self.capex
        return None

    @property
    def operating_margin(self) -> Optional[float]:
        if self.operating_income is not None and self.revenue:
            return self.operating_income / self.revenue * 100
        return None

    @property
    def net_margin(self) -> Optional[float]:
        if self.net_income is not None and self.revenue:
            return self.net_income / self.revenue * 100
        return None

    @property
    def gross_margin(self) -> Optional[float]:
        if self.gross_profit is not None and self.revenue:
            return self.gross_profit / self.revenue * 100
        return None

    @property
    def de_ratio(self) -> Optional[float]:
        if self.total_debt is not None and self.total_equity:
            return self.total_debt / self.total_equity
        return None

    @property
    def current_ratio(self) -> Optional[float]:
        if self.current_assets is not None and self.current_liabilities:
            return self.current_assets / self.current_liabilities
        return None


@dataclass
class CompanyInfo:
    ticker: str
    name: str
    market: Market

    sector: Optional[str] = None
    industry: Optional[str] = None
    description: Optional[str] = None
    employees: Optional[int] = None
    listing_date: Optional[date] = None

    source: str = ""
    fetched_at: datetime = field(default_factory=datetime.now)


@dataclass
class DataQualityReport:
    ticker: str
    as_of: datetime

    price_source: str
    price_coverage: float        # 0~1, 요청 필드 중 이용 가능 비율

    financials_source: str
    financials_coverage: float

    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def is_reliable(self) -> bool:
        return self.price_coverage >= 0.6 and not self.errors
