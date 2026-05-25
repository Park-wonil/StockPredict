"""EventTimingReplayEngine — 브로커 이벤트 타이밍 재현.

백테스트는 시가(open)에 즉시 체결을 가정한다.
실측 broker_event_journal에는 실제 polled_at 타임스탬프가 기록되어 있다.

이 엔진은:
1. journal에서 inter-event delay 분포를 측정
2. 백테스트 각 거래에 실측 latency jitter를 주입
3. "체결 가격이 주문 후 T초 후의 가격"으로 보정
4. 재연결 지연(reconnect delay) 시뮬레이션

결과적으로:
  - "주문 → 체결" 사이에 가격이 얼마나 움직이는지 반영
  - 고주파 체결 vs 저주파 폴링 환경의 슬리피지 차이 분석 가능

사용법:
    engine = EventTimingReplayEngine()
    engine.calibrate()  # journal에서 timing 분포 로드
    delay = engine.sample_fill_latency_sec(regime="NORMAL")
    price_drift_bps = engine.estimate_price_drift(delay, daily_vol_pct=2.0)
"""
from __future__ import annotations

import math
import random
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

# 기본 latency 파라미터 (실측 데이터 없을 때 fallback)
_DEFAULT_LATENCY_MEAN_SEC = 1.8   # 폴링 주기 1.5s + 처리 0.3s
_DEFAULT_LATENCY_STD_SEC = 0.6
_RECONNECT_DELAY_SEC = 5.0        # 재연결 지연 (폴링 실패 후)

# 분당 변동성 → 1초당 가격 드리프트 추정
# VWAP 기준 KRX 일중 변동성: 일봉 변동성의 sqrt(390분) 분할
_TRADING_MINUTES = 390.0


@dataclass
class TimingCalibration:
    mean_sec: float
    std_sec: float
    p50_sec: float
    p90_sec: float
    p95_sec: float
    sample_count: int
    calibrated_at: str
    regime: str = "ALL"


@dataclass
class TimingReplayResult:
    simulated_delay_sec: float
    price_drift_bps: float   # 지연 동안의 예상 가격 드리프트
    regime: str


class EventTimingReplayEngine:
    """broker_event_journal 기반 체결 타이밍 재현 엔진. seed 기반 재현 가능."""

    def __init__(
        self,
        db_path: Path = _DB_PATH,
        *,
        seed: Optional[int] = None,
    ) -> None:
        self._db_path = db_path
        self._rng = random.Random(seed)
        self._calibrations: dict[str, TimingCalibration] = {}
        self._default_cal = TimingCalibration(
            mean_sec=_DEFAULT_LATENCY_MEAN_SEC,
            std_sec=_DEFAULT_LATENCY_STD_SEC,
            p50_sec=1.5,
            p90_sec=3.0,
            p95_sec=4.0,
            sample_count=0,
            calibrated_at="",
        )

    def calibrate(self, window_days: int = 30) -> int:
        """broker_event_journal의 inter-event delay를 측정해 calibration 저장."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT journaled_at FROM broker_event_journal "
                    "WHERE journaled_at >= ? ORDER BY seq_id",
                    (cutoff,),
                ).fetchall()
        except Exception:
            return 0

        if len(rows) < 2:
            return 0

        timestamps = [datetime.fromisoformat(r[0].replace("Z", "+00:00")) for r in rows]
        delays = [
            (timestamps[i] - timestamps[i-1]).total_seconds()
            for i in range(1, len(timestamps))
            if 0.0 < (timestamps[i] - timestamps[i-1]).total_seconds() < 60.0
        ]
        if not delays:
            return 0

        delays_sorted = sorted(delays)
        cal = TimingCalibration(
            mean_sec=statistics.mean(delays),
            std_sec=statistics.stdev(delays) if len(delays) > 1 else 0.5,
            p50_sec=self._pct(delays_sorted, 50),
            p90_sec=self._pct(delays_sorted, 90),
            p95_sec=self._pct(delays_sorted, 95),
            sample_count=len(delays),
            calibrated_at=datetime.now(timezone.utc).isoformat(),
        )
        self._calibrations["ALL"] = cal
        return len(delays)

    def sample_fill_latency_sec(self, regime: str = "NORMAL") -> float:
        """체결 지연 시뮬레이션 (초). 결정론적 (rng seed 기반)."""
        cal = self._calibrations.get(regime) or self._calibrations.get("ALL") or self._default_cal
        regime_mult = self._regime_latency_mult(regime)
        raw = self._rng.gauss(cal.mean_sec * regime_mult, cal.std_sec * regime_mult)
        return max(0.1, raw)

    def sample_reconnect_delay_sec(self) -> float:
        """재연결 지연 시뮬레이션 (폴링 실패 + 복구)."""
        return _RECONNECT_DELAY_SEC + self._rng.gauss(0, 1.0)

    def estimate_price_drift(
        self,
        delay_sec: float,
        *,
        daily_vol_pct: float = 2.0,
        side: str = "BUY",
    ) -> float:
        """체결 지연 동안 예상 가격 드리프트 (bps).

        가정: 일중 가격 변동 = Brownian motion, vol = daily_vol / sqrt(390분)
        """
        if delay_sec <= 0:
            return 0.0
        delay_min = delay_sec / 60.0
        intraday_vol_per_min = (daily_vol_pct / 100.0) / math.sqrt(_TRADING_MINUTES)
        drift_pct = intraday_vol_per_min * math.sqrt(delay_min)
        # BUY는 가격 상승이 불리, SELL은 하락이 불리
        drift_bps = drift_pct * 10_000.0
        return round(drift_bps, 2)

    def replay_with_timing(
        self,
        ticker: str,
        side: str,
        *,
        regime: str = "NORMAL",
        daily_vol_pct: float = 2.0,
    ) -> TimingReplayResult:
        """체결 지연 + 가격 드리프트 복합 시뮬레이션."""
        delay = self.sample_fill_latency_sec(regime)
        drift = self.estimate_price_drift(delay, daily_vol_pct=daily_vol_pct, side=side)
        return TimingReplayResult(
            simulated_delay_sec=round(delay, 3),
            price_drift_bps=drift,
            regime=regime,
        )

    @staticmethod
    def _regime_latency_mult(regime: str) -> float:
        m = {
            "VI_HEAVY": 3.0, "VOLATILITY_EXPANSION": 2.0,
            "OPENING": 1.5, "CLOSING": 1.3,
            "MIDDAY_LOW_LIQ": 1.2, "NORMAL": 1.0,
            "BULL": 0.95, "BEAR": 1.1, "SIDEWAYS": 1.0,
        }
        return m.get(regime, 1.0)

    @staticmethod
    def _pct(sorted_vals: list[float], p: int) -> float:
        if not sorted_vals:
            return 0.0
        k = (len(sorted_vals) - 1) * p / 100
        lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
        return sorted_vals[lo] + (k - lo) * (sorted_vals[hi] - sorted_vals[lo])

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn

    def stats(self) -> dict:
        cal = self._calibrations.get("ALL", self._default_cal)
        return {
            "calibrated": bool(self._calibrations),
            "mean_latency_sec": round(cal.mean_sec, 3),
            "p95_latency_sec": round(cal.p95_sec, 3),
            "sample_count": cal.sample_count,
        }
