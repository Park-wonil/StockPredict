"""
리스크 엔진 데이터 모델.

설계 원칙:
  - TradeRequest : 매수/매도 요청 (AI 신호 포함)
  - PortfolioState: 현재 포트폴리오 상태 (외부에서 주입)
  - RiskContext   : 체크 실행에 필요한 모든 컨텍스트
  - RiskCheckResult: 개별 체크 결과
  - RiskAssessment : 최종 종합 결과 (엔진 출력)
  - RiskMetrics   : 정량적 리스크 지표
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Literal, Optional

# ── 기본 타입 ─────────────────────────────────────────────────────────────────

Verdict    = Literal["APPROVED", "WARNED", "BLOCKED", "EMERGENCY_STOP"]
Severity   = Literal["PASS", "WARN", "BLOCK", "EMERGENCY"]
Action     = Literal["BUY", "SELL"]


# ── 포지션 ────────────────────────────────────────────────────────────────────

@dataclass
class Position:
    ticker: str
    quantity: int
    avg_price: float
    current_price: float
    sector: Optional[str] = None

    @property
    def market_value(self) -> float:
        return self.quantity * self.current_price

    @property
    def cost_basis(self) -> float:
        return self.quantity * self.avg_price

    @property
    def unrealized_pnl(self) -> float:
        return self.market_value - self.cost_basis

    @property
    def unrealized_pnl_pct(self) -> float:
        if self.cost_basis == 0:
            return 0.0
        return self.unrealized_pnl / self.cost_basis * 100


# ── 포트폴리오 상태 (외부 주입) ───────────────────────────────────────────────

@dataclass
class PortfolioState:
    """
    포트폴리오 현재 상태.
    실제 운용에서는 execution/portfolio 모듈이 이 객체를 관리한다.
    """
    total_value: float                      # 총 평가액 (KRW)
    cash: float                             # 현금 (KRW)
    positions: Dict[str, Position] = field(default_factory=dict)

    today_pnl_krw: float = 0.0             # 당일 실현+미실현 손익
    today_pnl_pct: float = 0.0             # 당일 손익률 (%)

    consecutive_losses: int = 0            # 연속 손실 거래 횟수
    total_trades_today: int = 0            # 당일 거래 횟수

    peak_value: float = 0.0               # 전략 시작 이후 최고점
    is_emergency_stopped: bool = False     # 긴급 정지 여부

    @property
    def drawdown_pct(self) -> float:
        if self.peak_value <= 0:
            return 0.0
        return (self.peak_value - self.total_value) / self.peak_value * 100

    @property
    def invested_value(self) -> float:
        return sum(p.market_value for p in self.positions.values())

    @property
    def invested_pct(self) -> float:
        if self.total_value == 0:
            return 0.0
        return self.invested_value / self.total_value * 100

    def sector_exposure_pct(self, sector: str) -> float:
        """특정 섹터의 포트폴리오 비중."""
        if self.total_value == 0 or not sector:
            return 0.0
        sector_value = sum(
            p.market_value for p in self.positions.values()
            if p.sector == sector
        )
        return sector_value / self.total_value * 100

    def position_pct(self, ticker: str) -> float:
        """특정 종목의 현재 포트폴리오 비중."""
        pos = self.positions.get(ticker)
        if pos is None or self.total_value == 0:
            return 0.0
        return pos.market_value / self.total_value * 100


# ── 매매 요청 ─────────────────────────────────────────────────────────────────

@dataclass
class TradeRequest:
    """
    리스크 엔진에 제출되는 매매 요청.
    AI 신호는 참고 정보일 뿐 — 리스크 엔진이 최종 승인권을 가진다.
    """
    ticker: str
    action: Action
    quantity: int             # 주문 수량 (주)
    price: float              # 예상 체결가 (현재가 기준)
    sector: Optional[str] = None

    # AI 신호 (참고용)
    ai_signal: Optional[str] = None        # BUY / SELL / HOLD
    ai_confidence: Optional[float] = None  # 0-100
    ai_risk_score: Optional[float] = None  # 0-10

    requested_at: datetime = field(default_factory=datetime.now)

    @property
    def order_value(self) -> float:
        return self.quantity * self.price

    @property
    def order_value_krw_str(self) -> str:
        v = self.order_value
        if v >= 1e8:
            return f"{v/1e8:.1f}억원"
        return f"{v:,.0f}원"


# ── 리스크 컨텍스트 (체크에 전달) ────────────────────────────────────────────

@dataclass
class RiskContext:
    """
    개별 리스크 체크가 필요로 하는 모든 정보.
    의존성 주입 패턴 — 체크는 외부 시스템을 직접 호출하지 않는다.
    """
    request: TradeRequest
    portfolio: PortfolioState
    timestamp: datetime = field(default_factory=datetime.now)

    # 시장 데이터 (옵셔널 — 없으면 해당 체크 WARN 처리)
    price_history: Optional[list] = None   # List[float] close prices
    avg_daily_volume: Optional[float] = None  # 20일 평균 거래량 (주)
    avg_daily_volume_krw: Optional[float] = None  # 20일 평균 거래대금
    current_volume: Optional[float] = None  # 오늘 거래량
    prev_close: Optional[float] = None     # 전일 종가
    index_change_pct: Optional[float] = None  # KOSPI 당일 등락률
    vi_status: Optional[dict] = None       # KIS VI 현황 조회 결과
    professional_factors: Optional[dict] = None  # 수급/호가/이벤트/상대강도 등 전문 투자 변수


# ── 체크 결과 ─────────────────────────────────────────────────────────────────

@dataclass
class RiskCheckResult:
    check_name: str
    severity: Severity            # PASS / WARN / BLOCK / EMERGENCY
    reason: str                   # 한 줄 요약
    details: Dict = field(default_factory=dict)  # 상세 수치

    @property
    def passed(self) -> bool:
        return self.severity == "PASS"

    @property
    def is_blocking(self) -> bool:
        return self.severity in ("BLOCK", "EMERGENCY")


# ── 리스크 지표 ───────────────────────────────────────────────────────────────

@dataclass
class RiskMetrics:
    """정량적 리스크 지표 — 모든 매매 전 계산."""
    volatility_20d: Optional[float] = None    # 20일 연율화 변동성 (%)
    var_95_pct: Optional[float] = None        # 1일 95% VaR (포지션 대비 %)
    var_95_krw: Optional[float] = None        # 1일 95% VaR (KRW)
    expected_shortfall_pct: Optional[float] = None  # CVaR 95% (%)
    expected_drawdown_pct: Optional[float] = None   # 예상 최대 손실 (%)
    liquidity_ratio: Optional[float] = None   # 주문량 / 20일 평균 거래량
    slippage_est_pct: Optional[float] = None  # 예상 슬리피지 (%)
    risk_reward_ratio: Optional[float] = None # 리스크/리워드 비율
    price_change_1d: Optional[float] = None   # 당일 등락률 (%)


# ── 최종 평가 결과 (엔진 출력) ────────────────────────────────────────────────

@dataclass
class RiskAssessment:
    """
    리스크 엔진의 최종 출력.
    is_allowed=False이면 어떤 이유로도 거래를 실행하지 않는다.
    """
    ticker: str
    action: Action
    evaluated_at: datetime = field(default_factory=datetime.now)

    # ── 최종 판정 ──────────────────────────────────────────────────────────
    is_allowed: bool = False
    final_verdict: Verdict = "BLOCKED"

    # ── 포지션 크기 조정 ──────────────────────────────────────────────────
    requested_quantity: int = 0
    max_allowed_quantity: int = 0    # 리스크 한도 내 최대 허용 수량
    recommended_quantity: int = 0   # 권장 수량 (경고 시 보수적 축소)

    # ── 체크 결과 ─────────────────────────────────────────────────────────
    checks: List[RiskCheckResult] = field(default_factory=list)
    blocking_checks: List[str] = field(default_factory=list)
    warning_checks: List[str] = field(default_factory=list)

    # ── 정량 지표 ─────────────────────────────────────────────────────────
    metrics: Optional[RiskMetrics] = None

    def summary(self) -> str:
        status = "✅ 승인" if self.is_allowed else "🚫 차단"
        qty = f"{self.recommended_quantity}주" if self.is_allowed else "0주"
        blocks = f" | 차단: {', '.join(self.blocking_checks)}" if self.blocking_checks else ""
        warns  = f" | 경고: {', '.join(self.warning_checks)}" if self.warning_checks else ""
        return f"[{self.ticker}] {status} ({self.final_verdict}) → {qty}{blocks}{warns}"
