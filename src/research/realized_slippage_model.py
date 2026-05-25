"""RealizedSlippageModel — fills 테이블에서 실측 슬리피지를 calibrate.

fills.slippage_bps는 ExecutionTelemetryService._record_fill()이 기록하는
실측 값이다. 이 모델은 ticker/regime/side별 분포를 추출하고
백테스트에 주입할 보정 커브(p50/p90/p95)를 제공한다.

DB 의존:
  - fills 테이블 (slippage_bps, ticker, side, filled_at)
  - slippage_calibration 테이블 (migration 007에서 생성)

사용법:
    model = RealizedSlippageModel()
    model.calibrate(window_days=30)
    slip_bps = model.sample_slippage("005930", side="BUY", percentile=50)
"""
from __future__ import annotations

import math
import sqlite3
import statistics
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

_DEFAULT_WINDOW = 30       # 최근 N일 기준 calibration
_MIN_SAMPLES = 5           # 최소 샘플 수 (미만이면 global fallback)

# 실측 데이터 없을 때 regime별 fallback (policy/regime.py REGIME_EXPECTED_SLIPPAGE_BPS)
_FALLBACK_BPS: dict[str, float] = {
    "OPENING": 52.6,
    "CLOSING": 46.2,
    "MIDDAY_LOW_LIQ": 24.9,
    "NORMAL": 20.7,
    "VI_HEAVY": 130.0,
    "VOLATILITY_EXPANSION": 80.0,
    "BULL": 18.0,
    "BEAR": 35.0,
    "SIDEWAYS": 22.0,
    "UNKNOWN": 25.0,
}
_GLOBAL_FALLBACK_BPS = 25.0


@dataclass
class SlippageCurve:
    ticker: str
    side: str
    regime: str
    p50: float
    p90: float
    p95: float
    sample_count: int
    calibrated_at: str
    window_days: int


class RealizedSlippageModel:
    """ticker·side·regime별 슬리피지 분포 calibration. Thread-safe.

    calibrate()는 fills 테이블을 읽고 결과를 slippage_calibration 테이블에 저장.
    sample_slippage()는 인메모리 캐시(+DB fallback)에서 값을 반환.
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        # (ticker, side, regime) → SlippageCurve
        self._cache: dict[tuple[str, str, str], SlippageCurve] = {}
        self._calibrated_at: Optional[str] = None

    def init(self) -> None:
        """DB 테이블 생성 (멱등). migration 007 대안으로 호출 가능."""
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS slippage_calibration (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker       TEXT    NOT NULL,
                    side         TEXT    NOT NULL,
                    regime       TEXT    NOT NULL DEFAULT 'ALL',
                    window_days  INTEGER NOT NULL,
                    p50_bps      REAL    NOT NULL,
                    p90_bps      REAL    NOT NULL,
                    p95_bps      REAL    NOT NULL,
                    sample_count INTEGER NOT NULL,
                    calibrated_at TEXT   NOT NULL,
                    UNIQUE (ticker, side, regime, window_days)
                );
                CREATE INDEX IF NOT EXISTS idx_sc_ticker
                    ON slippage_calibration(ticker, side, regime);
            """)

    def calibrate(self, window_days: int = _DEFAULT_WINDOW) -> int:
        """fills 테이블에서 실측 슬리피지 calibrate + DB 저장.

        Returns: 저장된 커브 수.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        rows = self._load_fills(cutoff)
        if not rows:
            return 0

        # ticker·side별 slippage_bps 목록 수집
        buckets: dict[tuple[str, str], list[float]] = {}
        for ticker, side, slip_bps in rows:
            if slip_bps is None:
                continue
            key = (ticker, side)
            buckets.setdefault(key, []).append(float(slip_bps))

        now_iso = datetime.now(timezone.utc).isoformat()
        saved = 0
        with self._lock:
            for (ticker, side), slips in buckets.items():
                if len(slips) < _MIN_SAMPLES:
                    continue
                curve = self._compute_curve(ticker, side, "ALL", slips, window_days, now_iso)
                self._cache[(ticker, side, "ALL")] = curve
                self._save_curve(curve)
                saved += 1
            self._calibrated_at = now_iso

        return saved

    def calibrate_with_regime(
        self,
        regime_map: dict[str, str],   # date_str → regime
        window_days: int = _DEFAULT_WINDOW,
    ) -> int:
        """날짜별 regime을 함께 반영한 세밀 calibration."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        rows_full = self._load_fills_with_date(cutoff)
        if not rows_full:
            return 0

        buckets: dict[tuple[str, str, str], list[float]] = {}
        for ticker, side, slip_bps, filled_at in rows_full:
            if slip_bps is None:
                continue
            date_str = filled_at[:10]
            regime = regime_map.get(date_str, "UNKNOWN")
            key = (ticker, side, regime)
            buckets.setdefault(key, []).append(float(slip_bps))

        now_iso = datetime.now(timezone.utc).isoformat()
        saved = 0
        with self._lock:
            for (ticker, side, regime), slips in buckets.items():
                if len(slips) < _MIN_SAMPLES:
                    continue
                curve = self._compute_curve(ticker, side, regime, slips, window_days, now_iso)
                self._cache[(ticker, side, regime)] = curve
                self._save_curve(curve)
                saved += 1
        return saved

    def sample_slippage(
        self,
        ticker: str,
        *,
        side: str = "BUY",
        regime: str = "NORMAL",
        percentile: int = 50,
    ) -> float:
        """보정된 슬리피지 반환 (bps).

        우선순위:
          1. cache[(ticker, side, regime)]
          2. cache[(ticker, side, "ALL")]
          3. FALLBACK_BPS[regime]
          4. GLOBAL_FALLBACK_BPS
        """
        with self._lock:
            curve = (
                self._cache.get((ticker, side, regime))
                or self._cache.get((ticker, side, "ALL"))
            )

        if curve is not None:
            if percentile <= 50:
                return curve.p50
            if percentile <= 90:
                return curve.p90
            return curve.p95

        return _FALLBACK_BPS.get(regime, _GLOBAL_FALLBACK_BPS)

    def load_from_db(self, window_days: int = _DEFAULT_WINDOW) -> int:
        """DB에서 캐시 로드 (재시작 복구용)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ticker, side, regime, p50_bps, p90_bps, p95_bps, "
                "sample_count, calibrated_at FROM slippage_calibration "
                "WHERE window_days = ?",
                (window_days,),
            ).fetchall()
        loaded = 0
        with self._lock:
            for ticker, side, regime, p50, p90, p95, cnt, cal_at in rows:
                curve = SlippageCurve(
                    ticker=ticker, side=side, regime=regime,
                    p50=p50, p90=p90, p95=p95,
                    sample_count=cnt, calibrated_at=cal_at, window_days=window_days,
                )
                self._cache[(ticker, side, regime)] = curve
                loaded += 1
        return loaded

    def staleness_days(self) -> Optional[float]:
        """마지막 calibration 이후 경과일. None이면 미보정."""
        if not self._calibrated_at:
            return None
        delta = datetime.now(timezone.utc) - datetime.fromisoformat(
            self._calibrated_at.replace("Z", "+00:00")
        )
        return delta.total_seconds() / 86400.0

    def _compute_curve(
        self, ticker: str, side: str, regime: str,
        slips: list[float], window_days: int, now_iso: str,
    ) -> SlippageCurve:
        s = sorted(slips)
        n = len(s)
        return SlippageCurve(
            ticker=ticker, side=side, regime=regime,
            p50=self._percentile(s, 50),
            p90=self._percentile(s, 90),
            p95=self._percentile(s, 95),
            sample_count=n,
            calibrated_at=now_iso,
            window_days=window_days,
        )

    @staticmethod
    def _percentile(sorted_vals: list[float], pct: int) -> float:
        if not sorted_vals:
            return _GLOBAL_FALLBACK_BPS
        k = (len(sorted_vals) - 1) * pct / 100
        lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
        return round(sorted_vals[lo] + (k - lo) * (sorted_vals[hi] - sorted_vals[lo]), 2)

    def _save_curve(self, c: SlippageCurve) -> None:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO slippage_calibration "
                    "(ticker, side, regime, window_days, p50_bps, p90_bps, p95_bps, "
                    "sample_count, calibrated_at) VALUES (?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(ticker, side, regime, window_days) DO UPDATE SET "
                    "p50_bps=excluded.p50_bps, p90_bps=excluded.p90_bps, "
                    "p95_bps=excluded.p95_bps, sample_count=excluded.sample_count, "
                    "calibrated_at=excluded.calibrated_at",
                    (c.ticker, c.side, c.regime, c.window_days,
                     c.p50, c.p90, c.p95, c.sample_count, c.calibrated_at),
                )
        except Exception:
            pass  # 쓰기 실패 시 인메모리 캐시로 동작 유지

    def _load_fills(self, cutoff: str) -> list[tuple]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT ticker, side, slippage_bps FROM fills "
                "WHERE filled_at >= ? AND is_dry_run = 0 "
                "AND slippage_bps IS NOT NULL",
                (cutoff,),
            ).fetchall()

    def _load_fills_with_date(self, cutoff: str) -> list[tuple]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT ticker, side, slippage_bps, filled_at FROM fills "
                "WHERE filled_at >= ? AND is_dry_run = 0 "
                "AND slippage_bps IS NOT NULL",
                (cutoff,),
            ).fetchall()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def summary(self) -> dict:
        with self._lock:
            return {
                "cached_curves": len(self._cache),
                "calibrated_at": self._calibrated_at,
                "staleness_days": self.staleness_days(),
                "tickers": list({k[0] for k in self._cache}),
            }
