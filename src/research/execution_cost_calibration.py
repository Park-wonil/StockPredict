"""ExecutionCostCalibration — 실측 fills에서 비용 커브 동적 구축.

커브 유형:
  1. ticker × side 기본 비용 커브 (평균, p50, p95)
  2. 시간대별 비용 프로파일 (hour_of_day 0~15 KST 기준)
  3. 주문 규모별 시장충격 커브 (order_value_krw → avg_slippage_bps)

이 커브들은:
  - ExecutionCalibratedBacktester에서 슬리피지 파라미터로 사용
  - ResearchTruthAudit에서 "과도한 낙관론" 판단 기준으로 사용
  - LiveVsBacktestDriftMonitor에서 drift 기준선으로 사용

DB 의존:
  - fills 테이블 (slippage_bps, fill_value_krw, filled_at, ticker, side)
  - cost_curves 테이블 (migration 007에서 생성)
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"
_KST_OFFSET = 9   # UTC+9


@dataclass
class IntraداyCostPoint:
    hour_kst: int         # KST 시간대 (9~15)
    avg_slip_bps: float
    p50_slip_bps: float
    p95_slip_bps: float
    sample_count: int


@dataclass
class SizeImpactPoint:
    order_size_bucket_krw: float   # 주문 규모 버킷 (단위: 백만원)
    avg_slip_bps: float
    sample_count: int


@dataclass
class TickerCostCurve:
    ticker: str
    side: str
    avg_slip_bps: float
    p50_slip_bps: float
    p95_slip_bps: float
    avg_commission_bps: float
    total_cost_bps: float          # p50_slip + commission
    sample_count: int
    calibrated_at: str


@dataclass
class CostCalibrationResult:
    ticker_curves: list[TickerCostCurve]
    intraday_profile: list[IntraداyCostPoint]
    size_impact: list[SizeImpactPoint]
    calibrated_at: str
    window_days: int
    total_fills_used: int


class ExecutionCostCalibration:
    """실측 fills → 다차원 비용 커브 구축. EOD 실행 또는 온디맨드.

    사용법:
        cal = ExecutionCostCalibration()
        result = cal.run(window_days=30)
        # ticker 비용 조회
        curve = cal.get_ticker_curve("005930", "BUY")
        # 시간대 비용
        profile = cal.get_intraday_cost(hour_kst=9)
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path
        self._ticker_curves: dict[tuple[str, str], TickerCostCurve] = {}
        self._intraday: list[IntraداyCostPoint] = []
        self._size_impact: list[SizeImpactPoint] = []

    def init(self) -> None:
        """cost_curves 테이블 생성 (멱등)."""
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS cost_curves (
                    id                INTEGER PRIMARY KEY AUTOINCREMENT,
                    curve_type        TEXT NOT NULL,
                    ticker            TEXT,
                    side              TEXT,
                    dimension_key     TEXT NOT NULL,
                    avg_slip_bps      REAL,
                    p50_slip_bps      REAL,
                    p95_slip_bps      REAL,
                    avg_commission_bps REAL,
                    sample_count      INTEGER,
                    window_days       INTEGER,
                    calibrated_at     TEXT NOT NULL,
                    UNIQUE (curve_type, ticker, side, dimension_key, window_days)
                );
                CREATE INDEX IF NOT EXISTS idx_cc_ticker
                    ON cost_curves(ticker, side, curve_type);
            """)

    def run(self, window_days: int = 30) -> CostCalibrationResult:
        """전체 calibration 파이프라인 실행."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        now_iso = datetime.now(timezone.utc).isoformat()

        rows = self._load_fills(cutoff)
        ticker_curves = self._build_ticker_curves(rows, now_iso, window_days)
        intraday = self._build_intraday_profile(rows, now_iso, window_days)
        size_impact = self._build_size_impact(rows, now_iso, window_days)

        self._ticker_curves = {(c.ticker, c.side): c for c in ticker_curves}
        self._intraday = intraday
        self._size_impact = size_impact

        self._persist(ticker_curves, intraday, size_impact, window_days, now_iso)

        return CostCalibrationResult(
            ticker_curves=ticker_curves,
            intraday_profile=intraday,
            size_impact=size_impact,
            calibrated_at=now_iso,
            window_days=window_days,
            total_fills_used=len(rows),
        )

    def get_ticker_curve(self, ticker: str, side: str) -> Optional[TickerCostCurve]:
        return self._ticker_curves.get((ticker, side))

    def get_intraday_cost(self, hour_kst: int) -> Optional[IntraداyCostPoint]:
        for pt in self._intraday:
            if pt.hour_kst == hour_kst:
                return pt
        return None

    def get_size_impact(self, order_value_krw: float) -> float:
        """주문 규모에 맞는 예상 시장충격 bps 반환."""
        bucket = math.floor(order_value_krw / 1_000_000)
        for pt in sorted(self._size_impact, key=lambda x: x.order_size_bucket_krw):
            if pt.order_size_bucket_krw >= bucket:
                return pt.avg_slip_bps
        if self._size_impact:
            return self._size_impact[-1].avg_slip_bps
        return 25.0

    def _build_ticker_curves(
        self, rows: list[tuple], now_iso: str, window_days: int
    ) -> list[TickerCostCurve]:
        buckets: dict[tuple[str, str], list[tuple[float, float]]] = {}
        for ticker, side, slip, commission_krw, fill_value in rows:
            if slip is None:
                continue
            comm_bps = (commission_krw / fill_value * 10_000) if fill_value > 0 else 0.0
            buckets.setdefault((ticker, side), []).append((float(slip), comm_bps))

        curves = []
        for (ticker, side), data in buckets.items():
            if len(data) < 3:
                continue
            slips = sorted(x[0] for x in data)
            comms = [x[1] for x in data]
            avg_slip = sum(slips) / len(slips)
            p50 = self._pct(slips, 50)
            p95 = self._pct(slips, 95)
            avg_comm = sum(comms) / len(comms)
            curves.append(TickerCostCurve(
                ticker=ticker, side=side,
                avg_slip_bps=round(avg_slip, 2),
                p50_slip_bps=round(p50, 2),
                p95_slip_bps=round(p95, 2),
                avg_commission_bps=round(avg_comm, 2),
                total_cost_bps=round(p50 + avg_comm, 2),
                sample_count=len(data),
                calibrated_at=now_iso,
            ))
        return curves

    def _build_intraday_profile(
        self, rows: list[tuple], now_iso: str, window_days: int
    ) -> list[IntraداyCostPoint]:
        hourly: dict[int, list[float]] = {}
        for _, _, slip, _, _, filled_at in [
            (*r, None) if len(r) == 5 else r for r in rows
        ] if rows and len(rows[0]) == 5 else []:
            pass  # handled below

        # 시간대별로 다시 쿼리
        cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        try:
            with self._connect() as conn:
                time_rows = conn.execute(
                    "SELECT CAST((CAST(substr(filled_at, 12, 2) AS INTEGER) + ?) AS INTEGER) "
                    "  % 24 as hour_kst, slippage_bps "
                    "FROM fills WHERE filled_at >= ? AND is_dry_run = 0 "
                    "AND slippage_bps IS NOT NULL",
                    (_KST_OFFSET, cutoff),
                ).fetchall()
        except Exception:
            return []

        for hour_kst, slip in time_rows:
            if slip is None:
                continue
            hourly.setdefault(hour_kst, []).append(float(slip))

        result = []
        for h in range(9, 16):
            slips = sorted(hourly.get(h, []))
            if not slips:
                continue
            result.append(IntraداyCostPoint(
                hour_kst=h,
                avg_slip_bps=round(sum(slips) / len(slips), 2),
                p50_slip_bps=round(self._pct(slips, 50), 2),
                p95_slip_bps=round(self._pct(slips, 95), 2),
                sample_count=len(slips),
            ))
        return result

    def _build_size_impact(
        self, rows: list[tuple], now_iso: str, window_days: int
    ) -> list[SizeImpactPoint]:
        size_buckets: dict[int, list[float]] = {}
        for _, _, slip, _, fill_value in rows:
            if slip is None or fill_value is None or fill_value <= 0:
                continue
            bucket_m = max(1, int(fill_value / 1_000_000))
            size_buckets.setdefault(bucket_m, []).append(float(slip))

        result = []
        for bucket_m, slips in sorted(size_buckets.items()):
            if len(slips) < 3:
                continue
            result.append(SizeImpactPoint(
                order_size_bucket_krw=bucket_m,
                avg_slip_bps=round(sum(slips) / len(slips), 2),
                sample_count=len(slips),
            ))
        return result

    def _persist(
        self,
        ticker_curves: list[TickerCostCurve],
        intraday: list[IntraداyCostPoint],
        size_impact: list[SizeImpactPoint],
        window_days: int,
        now_iso: str,
    ) -> None:
        try:
            with self._connect() as conn:
                for c in ticker_curves:
                    conn.execute(
                        "INSERT INTO cost_curves "
                        "(curve_type, ticker, side, dimension_key, avg_slip_bps, "
                        "p50_slip_bps, p95_slip_bps, avg_commission_bps, sample_count, "
                        "window_days, calibrated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(curve_type, ticker, side, dimension_key, window_days) "
                        "DO UPDATE SET avg_slip_bps=excluded.avg_slip_bps, "
                        "p50_slip_bps=excluded.p50_slip_bps, "
                        "p95_slip_bps=excluded.p95_slip_bps, "
                        "sample_count=excluded.sample_count, "
                        "calibrated_at=excluded.calibrated_at",
                        ("ticker", c.ticker, c.side, f"{c.ticker}:{c.side}",
                         c.avg_slip_bps, c.p50_slip_bps, c.p95_slip_bps,
                         c.avg_commission_bps, c.sample_count, window_days, now_iso),
                    )
                for pt in intraday:
                    conn.execute(
                        "INSERT INTO cost_curves "
                        "(curve_type, ticker, side, dimension_key, avg_slip_bps, "
                        "p50_slip_bps, p95_slip_bps, sample_count, window_days, calibrated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(curve_type, ticker, side, dimension_key, window_days) "
                        "DO UPDATE SET avg_slip_bps=excluded.avg_slip_bps, "
                        "p50_slip_bps=excluded.p50_slip_bps, "
                        "p95_slip_bps=excluded.p95_slip_bps, "
                        "sample_count=excluded.sample_count, "
                        "calibrated_at=excluded.calibrated_at",
                        ("intraday", None, None, str(pt.hour_kst),
                         pt.avg_slip_bps, pt.p50_slip_bps, pt.p95_slip_bps,
                         pt.sample_count, window_days, now_iso),
                    )
        except Exception:
            pass

    def _load_fills(self, cutoff: str) -> list[tuple]:
        try:
            with self._connect() as conn:
                return conn.execute(
                    "SELECT ticker, side, slippage_bps, commission_krw, fill_value_krw "
                    "FROM fills WHERE filled_at >= ? AND is_dry_run = 0",
                    (cutoff,),
                ).fetchall()
        except Exception:
            return []

    @staticmethod
    def _pct(sorted_vals: list[float], p: int) -> float:
        if not sorted_vals:
            return 0.0
        k = (len(sorted_vals) - 1) * p / 100
        lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
        return sorted_vals[lo] + (k - lo) * (sorted_vals[hi] - sorted_vals[lo])

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn
