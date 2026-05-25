"""ExecutionRegimeClassifier — 시간대 + 실시간 시장 상태 기반 레짐 분류.

레짐:
  OPENING          09:00-09:10  동시호가 후 개장 직후
  NORMAL           09:10-11:30, 13:30-15:20  정상 장중
  MIDDAY_LOW_LIQ   11:30-13:30  점심시간 유동성 저하
  CLOSING          15:20-15:30  종가 경쟁매매
  VI_HEAVY         VI 발동 탐지 시
  VOLATILITY_EXPANSION  스프레드 급확대 (정상의 2.5배 이상)
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from src.execution.reliability.validation import validate_regime

_log = logging.getLogger("execution.policy.regime")
_KST = timezone(timedelta(hours=9))

# time-based regime schedule (KST)
_SCHEDULE: list[tuple[tuple[int, int], tuple[int, int], str]] = [
    ((9, 0),  (9, 10),  "OPENING"),
    ((9, 10), (11, 30), "NORMAL"),
    ((11, 30),(13, 30), "MIDDAY_LOW_LIQ"),
    ((13, 30),(15, 20), "NORMAL"),
    ((15, 20),(15, 30), "CLOSING"),
]

# 스프레드 급확대 배율 기준
_SPREAD_EXPANSION_MULT = 2.5

# 레짐별 슬리피지 기대값 (실측 calibration)
REGIME_EXPECTED_SLIPPAGE_BPS: dict[str, float] = {
    "OPENING": 52.6,
    "CLOSING": 46.2,
    "MIDDAY_LOW_LIQ": 24.9,
    "NORMAL": 20.7,
    "VI_HEAVY": 130.0,
    "VOLATILITY_EXPANSION": 80.0,
}

# 레짐별 거래 가능 여부
REGIME_TRADEABLE: dict[str, bool] = {
    "OPENING": False,
    "CLOSING": True,
    "MIDDAY_LOW_LIQ": True,
    "NORMAL": True,
    "VI_HEAVY": False,
    "VOLATILITY_EXPANSION": False,
}


class RegimeClassifier:
    """Thread-safe 레짐 분류기. 최근 spread 이력으로 volatility expansion 탐지."""

    def __init__(self, db_path: Path, baseline_window_days: int = 5) -> None:
        self._db = db_path
        self._window_days = baseline_window_days
        self._lock = threading.Lock()
        self._spread_baseline: dict[str, float] = {}   # ticker → median spread bps
        self._vi_active: dict[str, float] = {}          # ticker → vi_cleared_at monotonic
        self._last_regime: Optional[str] = None
        self._last_refresh_ts = 0.0
        self._refresh_interval = 900.0  # 15분마다 baseline 갱신

    def classify(
        self,
        *,
        ticker: Optional[str] = None,
        current_spread_bps: Optional[float] = None,
        vi_active: bool = False,
    ) -> str:
        now_kst = datetime.now(_KST)
        self._maybe_refresh_baseline()

        # VI override (모든 시간대 최우선)
        if vi_active:
            self._mark_vi(ticker)
            return validate_regime("VI_HEAVY")

        # VI 잔여 효과 (VI 종료 후 2분 유지)
        if ticker and self._is_vi_lingering(ticker):
            return validate_regime("VI_HEAVY")

        # Volatility expansion (spread 급확대)
        if current_spread_bps is not None and ticker:
            baseline = self._spread_baseline.get(ticker, 30.0)
            if current_spread_bps > baseline * _SPREAD_EXPANSION_MULT:
                _log.warning(
                    "[REGIME] VOLATILITY_EXPANSION %s spread=%.1fbps baseline=%.1fbps",
                    ticker, current_spread_bps, baseline,
                )
                return validate_regime("VOLATILITY_EXPANSION")

        # 시간대 기반
        return validate_regime(self._time_regime(now_kst))

    def mark_vi_cleared(self, ticker: str) -> None:
        with self._lock:
            self._vi_active[ticker] = time.monotonic() + 120.0  # 2분 유지

    def _mark_vi(self, ticker: Optional[str]) -> None:
        if ticker:
            self.mark_vi_cleared(ticker)

    def _is_vi_lingering(self, ticker: str) -> bool:
        with self._lock:
            cleared_at = self._vi_active.get(ticker)
        return cleared_at is not None and time.monotonic() < cleared_at

    @staticmethod
    def _time_regime(dt_kst: datetime) -> str:
        hm = (dt_kst.hour, dt_kst.minute)
        for (sh, sm), (eh, em), regime in _SCHEDULE:
            if (sh, sm) <= hm < (eh, em):
                return regime
        return "NORMAL"  # 장외 시간

    def _maybe_refresh_baseline(self) -> None:
        if time.monotonic() - self._last_refresh_ts < self._refresh_interval:
            return
        try:
            self._reload_baseline()
        except Exception as e:
            _log.debug("[REGIME] baseline reload failed: %s", e)
        self._last_refresh_ts = time.monotonic()

    def _reload_baseline(self) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self._window_days)).isoformat()
        with self._db_conn() as conn:
            rows = conn.execute(
                """
                SELECT ticker, AVG(spread_bps) as med_spread
                FROM spread_snapshots
                WHERE snapshot_at > ? AND spread_bps IS NOT NULL
                GROUP BY ticker
                """,
                (cutoff,),
            ).fetchall()
        with self._lock:
            for ticker, med in rows:
                if med and med > 0:
                    self._spread_baseline[ticker] = float(med)
        _log.debug("[REGIME] baseline refreshed: %d tickers", len(rows))

    @contextmanager
    def _db_conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
