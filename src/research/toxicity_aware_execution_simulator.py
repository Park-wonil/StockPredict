"""ToxicityAwareExecutionSimulator — 독성 시장 환경 체결 열화 시뮬레이션.

현재 BacktestEngine: 시장 상태 무관하게 동일한 슬리피지율 적용.

현실:
  - VI 발동 시: 스프레드 3~10배 확대, 체결 지연 또는 불가
  - 유동성 붕괴 시: 호가창 소멸, 대형 주문은 호가 몇 단계 돌파
  - 독성 흐름: 정보 불균형으로 시장 반대방향으로 즉시 역행
  - VOLATILITY_EXPANSION: ADV 기준 충격 계수 급등

독성도(toxicity) 지표:
  - 주문 전 스프레드 (broker_event_journal spread snapshots)
  - ADV 참여율
  - 당일 변동성 (high-low 범위 / close)

calibration:
  - spread_snapshots 테이블 (spread_bps by ticker/hour)
  - VI 발동 이력 (regime log)
"""
from __future__ import annotations

import math
import random
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

# regime별 슬리피지 배율 (1.0 = baseline)
_REGIME_SLIP_MULT: dict[str, float] = {
    "NORMAL": 1.0,
    "OPENING": 2.5,
    "MIDDAY_LOW_LIQ": 1.2,
    "CLOSING": 1.8,
    "VI_HEAVY": 6.0,           # VI 발동: 6배
    "VOLATILITY_EXPANSION": 3.5,
    "BULL": 0.9,
    "BEAR": 1.6,
    "SIDEWAYS": 1.0,
}

# regime별 체결 거부 확률
_REGIME_REJECT_PROB: dict[str, float] = {
    "NORMAL": 0.02,
    "OPENING": 0.15,
    "MIDDAY_LOW_LIQ": 0.05,
    "CLOSING": 0.08,
    "VI_HEAVY": 0.55,          # VI 발동: 55% 거부
    "VOLATILITY_EXPANSION": 0.30,
    "BULL": 0.01,
    "BEAR": 0.08,
    "SIDEWAYS": 0.03,
}

# 유동성 붕괴 임계값 (ADV 참여율)
_LIQUIDITY_COLLAPSE_THRESHOLD = 0.15  # 15% 초과 시 비선형 충격


@dataclass
class ToxicitySimResult:
    ticker: str
    side: str
    requested_qty: int
    filled_qty: int
    simulated_slippage_bps: float
    spread_cost_bps: float
    market_impact_bps: float
    regime: str
    rejected: bool
    toxicity_level: str   # LOW | MEDIUM | HIGH | EXTREME


class ToxicityAwareExecutionSimulator:
    """독성 시장 환경에서의 체결 열화 시뮬레이션. seed 기반 재현 가능.

    사용법:
        sim = ToxicityAwareExecutionSimulator(seed=42)
        sim.calibrate_spreads()  # spread_snapshots에서 baseline 로드
        result = sim.simulate(
            ticker="005930", side="BUY", qty=100,
            order_value_krw=7.5e6, adv_krw=3e10,
            regime="VI_HEAVY", daily_vol_pct=5.0
        )
    """

    def __init__(
        self,
        db_path: Path = _DB_PATH,
        *,
        seed: Optional[int] = None,
        baseline_slippage_bps: float = 25.0,
    ) -> None:
        self._db_path = db_path
        self._rng = random.Random(seed)
        self._baseline_slip = baseline_slippage_bps
        # ticker → baseline spread_bps
        self._baseline_spreads: dict[str, float] = {}

    def calibrate_spreads(self, window_days: int = 30) -> int:
        """spread_snapshots 테이블에서 ticker별 기준 스프레드 로드."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT ticker, AVG(spread_bps) "
                    "FROM spread_snapshots "
                    "WHERE snapped_at >= ? "
                    "GROUP BY ticker",
                    (cutoff,),
                ).fetchall()
        except Exception:
            return 0

        for ticker, avg_spread in rows:
            self._baseline_spreads[ticker] = float(avg_spread or 20.0)
        return len(rows)

    def simulate(
        self,
        ticker: str,
        side: str,
        qty: int,
        *,
        order_value_krw: float,
        adv_krw: float,
        regime: str = "NORMAL",
        daily_vol_pct: float = 2.0,  # 당일 (high-low)/close * 100
    ) -> ToxicitySimResult:
        """독성 환경 체결 시뮬레이션."""
        reject_prob = _REGIME_REJECT_PROB.get(regime, 0.02)
        slip_mult = _REGIME_SLIP_MULT.get(regime, 1.0)

        # 변동성 조정: 일중 변동성 높을수록 슬리피지 증가
        vol_adj = 1.0 + max(0.0, daily_vol_pct - 2.0) * 0.15

        # ADV 참여율 기반 유동성 충격
        participation = order_value_krw / max(adv_krw, 1.0)
        liq_impact = self._liquidity_impact(participation)

        # 스프레드 비용 (half-spread)
        baseline_spread = self._baseline_spreads.get(ticker, 20.0)
        spread_mult = self._spread_multiplier(regime)
        spread_bps = baseline_spread * spread_mult / 2.0  # half-spread 비용

        # 총 슬리피지
        raw_slip = self._baseline_slip * slip_mult * vol_adj + liq_impact
        # 정규분포 jitter 추가 (재현 가능)
        jitter = self._rng.gauss(0, raw_slip * 0.25)
        sim_slip_bps = max(0.0, raw_slip + jitter)

        # 독성 레벨
        toxicity = self._toxicity_level(sim_slip_bps, regime)

        # 체결 거부 여부
        rejected = self._rng.random() < reject_prob
        filled_qty = 0 if rejected else qty

        return ToxicitySimResult(
            ticker=ticker,
            side=side,
            requested_qty=qty,
            filled_qty=filled_qty,
            simulated_slippage_bps=round(sim_slip_bps, 2),
            spread_cost_bps=round(spread_bps, 2),
            market_impact_bps=round(liq_impact, 2),
            regime=regime,
            rejected=rejected,
            toxicity_level=toxicity,
        )

    def _liquidity_impact(self, participation: float) -> float:
        """Almgren-Chriss 단순화: 참여율의 제곱근에 비례."""
        if participation <= 0:
            return 0.0
        # 15% 미만: 선형 영역
        if participation < _LIQUIDITY_COLLAPSE_THRESHOLD:
            return participation * 50.0  # 1% 참여율당 0.5bps 충격
        # 붕괴 영역: 비선형 급등
        base = _LIQUIDITY_COLLAPSE_THRESHOLD * 50.0
        excess = participation - _LIQUIDITY_COLLAPSE_THRESHOLD
        return base + excess * 300.0 * math.sqrt(excess + 0.01)

    def _spread_multiplier(self, regime: str) -> float:
        m = {
            "VI_HEAVY": 8.0, "VOLATILITY_EXPANSION": 4.0,
            "OPENING": 3.0, "CLOSING": 2.5, "MIDDAY_LOW_LIQ": 1.3,
            "NORMAL": 1.0, "BULL": 0.9, "BEAR": 1.5, "SIDEWAYS": 1.0,
        }
        return m.get(regime, 1.0)

    def _toxicity_level(self, slip_bps: float, regime: str) -> str:
        if regime == "VI_HEAVY" or slip_bps > 100:
            return "EXTREME"
        if slip_bps > 50 or regime == "VOLATILITY_EXPANSION":
            return "HIGH"
        if slip_bps > 30:
            return "MEDIUM"
        return "LOW"

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn
