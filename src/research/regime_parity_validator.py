"""RegimeParityValidator — live execution regime vs backtest regime 불일치 감지.

두 regime 분류 시스템의 불일치:
  - src/execution/policy/regime.py: OPENING / NORMAL / VI_HEAVY / VOLATILITY_EXPANSION …
  - src/backtest/regime.py: BULL / BEAR / SIDEWAYS

이 두 시스템은 설계 목적이 다르다:
  - execution regime: 체결 가능 여부, 슬리피지 기대값 (실시간)
  - backtest regime: 팩터 IC 조건부 분석 (사후적)

Parity 관점의 핵심 문제:
  1. VI_HEAVY가 빈번한 날은 BEAR로 분류되는 경향 있지만, backtest는 BEAR 슬리피지를 반영 못함
  2. VOLATILITY_EXPANSION은 SIDEWAYS~BEAR 사이에 퍼지는데 backtest는 구별 못함
  3. Threshold drift: 실전 regime 분류 기준이 바뀌면 backtest 비교 기준이 틀어짐

측정:
  - 같은 날짜에 live regime과 backtest regime을 모두 조회
  - 불일치 패턴 집계
  - 슬리피지 추정값 괴리 계산
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

from src.backtest.regime import (
    infer_regime_from_returns, classify_regime,
    REGIME_BULL, REGIME_BEAR, REGIME_SIDEWAYS, REGIME_UNKNOWN,
)
from src.execution.policy.regime import REGIME_EXPECTED_SLIPPAGE_BPS

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

# execution regime → 대응하는 backtest regime 매핑 (개념적 근사)
_EXEC_TO_BT_REGIME: dict[str, str] = {
    "VI_HEAVY": REGIME_BEAR,
    "VOLATILITY_EXPANSION": REGIME_BEAR,
    "OPENING": REGIME_UNKNOWN,
    "CLOSING": REGIME_UNKNOWN,
    "MIDDAY_LOW_LIQ": REGIME_SIDEWAYS,
    "NORMAL": REGIME_SIDEWAYS,
}

# backtest regime 대표 슬리피지 (기본값 — 실측 보정 전)
_BT_REGIME_SLIP_BPS: dict[str, float] = {
    REGIME_BULL: 18.0,
    REGIME_BEAR: 35.0,
    REGIME_SIDEWAYS: 22.0,
    REGIME_UNKNOWN: 25.0,
}


@dataclass
class RegimeParityFinding:
    date_str: str
    exec_regime: str
    bt_regime: str
    exec_slip_bps: float       # execution regime의 예상 슬리피지
    bt_slip_bps: float         # backtest regime의 예상 슬리피지
    gap_bps: float             # 두 슬리피지 추정치 차이
    mismatch: bool             # 같은 날 다른 방향의 regime 적용 중


@dataclass
class RegimeParityReport:
    checked_dates: int
    mismatch_count: int
    avg_slip_gap_bps: float
    max_slip_gap_bps: float
    findings: list[RegimeParityFinding] = field(default_factory=list)

    @property
    def mismatch_rate(self) -> float:
        return self.mismatch_count / max(self.checked_dates, 1)

    def summary(self) -> str:
        lines = [
            f"[REGIME PARITY] dates={self.checked_dates} "
            f"mismatch={self.mismatch_count} ({self.mismatch_rate:.1%}) "
            f"avg_gap={self.avg_slip_gap_bps:.1f}bps "
            f"max_gap={self.max_slip_gap_bps:.1f}bps"
        ]
        for f in self.findings:
            lines.append(
                f"  {f.date_str} exec={f.exec_regime} bt={f.bt_regime} "
                f"gap={f.gap_bps:.1f}bps"
            )
        return "\n".join(lines)


class RegimeParityValidator:
    """live execution regime과 backtest regime 불일치 감지.

    사용법:
        validator = RegimeParityValidator()
        # market_returns: [(date, daily_return), ...] — 코스피 일별 수익률
        report = validator.validate(market_returns, start_date, end_date)
        if report.mismatch_rate > 0.2:
            alert("regime parity 불량 — calibration 필요")
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def validate(
        self,
        market_returns: list[tuple[date, float]],
        start_date: date,
        end_date: date,
        *,
        mismatch_threshold_bps: float = 20.0,
    ) -> RegimeParityReport:
        """날짜별 두 regime 시스템의 불일치 감지."""
        # backtest regime 추론
        bt_regime_map = infer_regime_from_returns(market_returns)

        # live execution regime 이력 로드 (regime_log 테이블 또는 policy_decisions)
        exec_regime_map = self._load_exec_regime(start_date, end_date)

        findings: list[RegimeParityFinding] = []
        check_dates = sorted(bt_regime_map.keys())

        for d in check_dates:
            if not (start_date <= d <= end_date):
                continue
            bt_regime = bt_regime_map.get(d, REGIME_UNKNOWN)
            exec_regime = exec_regime_map.get(d.isoformat(), "NORMAL")

            exec_slip = REGIME_EXPECTED_SLIPPAGE_BPS.get(exec_regime, 25.0)
            bt_slip = _BT_REGIME_SLIP_BPS.get(bt_regime, 25.0)
            gap = abs(exec_slip - bt_slip)

            # 불일치 판단: exec이 VI_HEAVY/VOLATILITY_EXPANSION인데 bt가 BULL
            expected_bt = _EXEC_TO_BT_REGIME.get(exec_regime)
            mismatch = (
                expected_bt is not None
                and bt_regime != expected_bt
                and gap > mismatch_threshold_bps
            )

            findings.append(RegimeParityFinding(
                date_str=d.isoformat(),
                exec_regime=exec_regime,
                bt_regime=bt_regime,
                exec_slip_bps=exec_slip,
                bt_slip_bps=bt_slip,
                gap_bps=gap,
                mismatch=mismatch,
            ))

        mismatch_count = sum(1 for f in findings if f.mismatch)
        gaps = [f.gap_bps for f in findings]
        avg_gap = sum(gaps) / len(gaps) if gaps else 0.0
        max_gap = max(gaps) if gaps else 0.0

        return RegimeParityReport(
            checked_dates=len(findings),
            mismatch_count=mismatch_count,
            avg_slip_gap_bps=round(avg_gap, 2),
            max_slip_gap_bps=round(max_gap, 2),
            findings=findings,
        )

    def _load_exec_regime(
        self, start_date: date, end_date: date
    ) -> dict[str, str]:
        """portfolio_risk_events.regime 컬럼에서 날짜별 대표 regime 로드."""
        result: dict[str, str] = {}
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT substr(decided_at, 1, 10) as day, regime, COUNT(*) as cnt "
                    "FROM portfolio_risk_events "
                    "WHERE decided_at >= ? AND decided_at <= ? "
                    "GROUP BY day, regime",
                    (f"{start_date}T00:00:00", f"{end_date}T23:59:59"),
                ).fetchall()
        except Exception:
            return {}

        # 날짜당 가장 빈번한 regime 선택
        day_counts: dict[str, dict[str, int]] = {}
        for day, regime, cnt in rows:
            day_counts.setdefault(day, {})[regime] = cnt

        for day, counts in day_counts.items():
            result[day] = max(counts, key=counts.get)
        return result

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn
