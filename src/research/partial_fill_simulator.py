"""PartialFillSimulator — 백테스트에서 부분체결 현실 반영.

현재 BacktestEngine 가정:
  - 시가(open)에 100% 즉시 체결

현실:
  - ADV 참여율이 높을수록 부분체결 확률 증가
  - 체결까지 수 초~수 분 지연 (latency)
  - 타임아웃 시 미체결분 취소 (30s)
  - CANCEL-before-FILL race

이 모듈은 확률론적 부분체결을 시뮬레이션해
백테스트 fill 수량을 현실에 근접하게 보정한다.

calibration 출처:
  fills 테이블의 실측 (fill_qty / requested_qty) 비율 분포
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

# 기본 파라미터 (실측 데이터 없을 때 fallback)
_DEFAULT_FULL_FILL_PROB = 0.72    # 72%는 즉시 완전 체결
_DEFAULT_PARTIAL_RATES = [0.5, 0.75, 0.9]  # 부분체결 비율 후보
_ADV_PARTICIPATION_LIMIT = 0.25   # 25% 초과 시 partial 확률 급증
_TIMEOUT_SEC = 30.0               # 체결 타임아웃

# regime별 체결률 조정
_REGIME_FILL_RATE: dict[str, float] = {
    "NORMAL": 1.0,
    "OPENING": 0.85,
    "MIDDAY_LOW_LIQ": 0.90,
    "CLOSING": 0.92,
    "VI_HEAVY": 0.40,
    "VOLATILITY_EXPANSION": 0.55,
    "BULL": 1.0,
    "BEAR": 0.88,
    "SIDEWAYS": 0.95,
}


@dataclass
class PartialFillResult:
    requested_qty: int
    filled_qty: int
    fill_rate: float         # filled / requested
    cancelled_qty: int
    timed_out: bool
    simulated_latency_sec: float
    regime: str


class PartialFillSimulator:
    """확률론적 부분체결 시뮬레이터. 결과는 결정론적으로 재현 가능 (seed 지원).

    사용법:
        sim = PartialFillSimulator()
        sim.calibrate()           # fills 테이블에서 보정
        result = sim.simulate(qty=100, adv_krw=5e9, order_value=1e6, regime="NORMAL")
        actual_qty = result.filled_qty
    """

    def __init__(
        self,
        db_path: Path = _DB_PATH,
        *,
        seed: Optional[int] = None,
        timeout_sec: float = _TIMEOUT_SEC,
    ) -> None:
        self._db_path = db_path
        self._rng = random.Random(seed)
        self._timeout = timeout_sec
        # 실측 보정값
        self._full_fill_prob = _DEFAULT_FULL_FILL_PROB
        self._mean_partial_rate = 0.78
        self._calibrated = False

    def calibrate(self, window_days: int = 30) -> int:
        """fills 테이블에서 체결률(fill_qty/requested_qty) 분포 calibrate.

        order_events 테이블이 없으면 기본값 유지.
        Returns: 사용한 샘플 수.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        try:
            with self._connect() as conn:
                # fills와 order_events를 join해 fill_qty / requested_qty 계산
                rows = conn.execute(
                    """
                    SELECT f.fill_qty, oe.requested_qty
                    FROM fills f
                    JOIN order_events oe ON oe.order_id = f.order_id
                        AND oe.event_type = 'CREATED'
                    WHERE f.filled_at >= ? AND f.is_dry_run = 0
                      AND oe.requested_qty > 0
                    """,
                    (cutoff,),
                ).fetchall()
        except Exception:
            return 0

        if not rows:
            return 0

        rates = [min(fq / rq, 1.0) for fq, rq in rows if rq > 0]
        if not rates:
            return 0

        full_fills = sum(1 for r in rates if r >= 0.999)
        self._full_fill_prob = full_fills / len(rates)
        partial_rates = [r for r in rates if r < 0.999]
        self._mean_partial_rate = (
            sum(partial_rates) / len(partial_rates) if partial_rates else 0.78
        )
        self._calibrated = True
        return len(rates)

    def simulate(
        self,
        qty: int,
        *,
        adv_krw: Optional[float] = None,
        order_value_krw: Optional[float] = None,
        regime: str = "NORMAL",
        side: str = "BUY",
    ) -> PartialFillResult:
        """부분체결 시뮬레이션. rng 상태에 따라 결정론적.

        Args:
            qty: 주문 수량
            adv_krw: 당일 ADV (거래대금, 원). None이면 시장충격 무시.
            order_value_krw: 주문 금액. ADV 참여율 계산용.
            regime: 현재 레짐
        """
        regime_factor = _REGIME_FILL_RATE.get(regime, 1.0)
        # ADV 참여율 기반 full fill 확률 조정
        adv_adjust = 1.0
        if adv_krw and order_value_krw and adv_krw > 0:
            participation = order_value_krw / adv_krw
            if participation > _ADV_PARTICIPATION_LIMIT:
                # 25% 초과: full fill 확률 50% 감소
                adv_adjust = max(0.3, 1.0 - (participation - _ADV_PARTICIPATION_LIMIT) * 2)

        effective_full_prob = min(1.0, self._full_fill_prob * regime_factor * adv_adjust)
        dice = self._rng.random()

        if dice < effective_full_prob:
            # 완전 체결
            latency = self._rng.gauss(1.2, 0.5)
            return PartialFillResult(
                requested_qty=qty,
                filled_qty=qty,
                fill_rate=1.0,
                cancelled_qty=0,
                timed_out=False,
                simulated_latency_sec=max(0.1, latency),
                regime=regime,
            )

        # 부분 체결
        partial_rate = self._rng.gauss(self._mean_partial_rate, 0.12)
        partial_rate = max(0.1, min(0.99, partial_rate))
        partial_rate *= regime_factor
        filled_qty = max(1, int(qty * partial_rate))
        cancelled_qty = qty - filled_qty

        # 타임아웃 여부 (미체결분이 있으면 30s 후 취소)
        timed_out = cancelled_qty > 0
        latency = self._timeout if timed_out else self._rng.gauss(5.0, 2.0)

        return PartialFillResult(
            requested_qty=qty,
            filled_qty=filled_qty,
            fill_rate=round(partial_rate, 4),
            cancelled_qty=cancelled_qty,
            timed_out=timed_out,
            simulated_latency_sec=max(0.1, latency),
            regime=regime,
        )

    def simulate_cancel_fill_race(self, qty: int, regime: str = "NORMAL") -> PartialFillResult:
        """CANCEL-before-FILL race 시나리오 (VI_HEAVY 등 극단 상황 스트레스용)."""
        # 20% 확률로 cancel이 fill보다 먼저 도착
        if self._rng.random() < 0.20:
            return PartialFillResult(
                requested_qty=qty, filled_qty=0, fill_rate=0.0,
                cancelled_qty=qty, timed_out=False,
                simulated_latency_sec=0.5, regime=regime,
            )
        return self.simulate(qty, regime=regime)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn

    def stats(self) -> dict:
        return {
            "calibrated": self._calibrated,
            "full_fill_prob": round(self._full_fill_prob, 4),
            "mean_partial_rate": round(self._mean_partial_rate, 4),
            "timeout_sec": self._timeout,
        }
