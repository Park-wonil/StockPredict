"""전략 엔진 데이터 모델."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Literal, Optional

RegimeType = Literal["BULL", "BEAR", "SIDEWAYS", "UNKNOWN"]
SignalType = Literal["BUY", "SELL", "HOLD", "NO_SIGNAL"]


@dataclass
class MarketRegime:
    regime: RegimeType
    kospi_change_20d: Optional[float]    # 20일 수익률 %
    kospi_above_ma60: Optional[bool]     # 60MA 위 여부
    ma20_above_ma60: Optional[bool]      # 골든크로스 여부
    detected_at: datetime = field(default_factory=datetime.now)
    note: str = ""

    @property
    def is_tradeable(self) -> bool:
        """BEAR 장에서는 신규 매수를 제한."""
        return self.regime != "BEAR"

    @property
    def position_size_multiplier(self) -> float:
        """레짐별 포지션 크기 조정 배수."""
        return {"BULL": 1.0, "SIDEWAYS": 0.7, "BEAR": 0.3, "UNKNOWN": 0.5}[self.regime]


@dataclass
class StrategySignal:
    ticker: str
    signal: SignalType
    strategy_name: str
    confidence: float        # 0~100
    entry_price: float
    take_profit_price: float
    stop_loss_price: float
    regime: RegimeType
    indicators: dict         # {"rsi": 28.5, "gap_pct": -2.3, ...}
    generated_at: datetime = field(default_factory=datetime.now)
    notes: List[str] = field(default_factory=list)

    @property
    def risk_reward_ratio(self) -> Optional[float]:
        reward = self.take_profit_price - self.entry_price
        risk = self.entry_price - self.stop_loss_price
        if risk <= 0:
            return None
        return round(reward / risk, 2)
