"""OutOfSampleTracker — 진정한 OOS holdout 봉인 및 단일 평가 강제.

핵심 원칙:
  - holdout은 등록 후 변경 불가 (sealed_at 이후 수정 금지)
  - 평가는 딱 한 번만 허용 (evaluated=0 → 1, 이후 거부)
  - degradation_ratio = live_sharpe / backtest_sharpe (< 0.5이면 경고)
  - production promotion은 oos_days >= min_oos_days AND degradation_ratio >= min_ratio일 때만

DB: oos_holdouts 테이블 (migration 008)
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

_MIN_OOS_DAYS = 60
_MIN_DEGRADATION_RATIO = 0.5


@dataclass
class HoldoutRecord:
    experiment_id: str
    holdout_start: date
    holdout_end: date
    sealed_at: str
    evaluated: bool
    live_sharpe: Optional[float]
    backtest_sharpe: Optional[float]
    degradation_ratio: Optional[float]
    evaluated_at: Optional[str]

    @property
    def oos_days(self) -> int:
        return (self.holdout_end - self.holdout_start).days


@dataclass
class OOSEvaluation:
    experiment_id: str
    live_sharpe: float
    backtest_sharpe: float
    degradation_ratio: float       # live / backtest
    oos_days: int
    is_promoted: bool              # passes min_oos_days + degradation
    rejection_reason: Optional[str]


class OutOfSampleTracker:
    """holdout 봉인 및 단일 OOS 평가 강제 시스템.

    사용법:
        tracker = OutOfSampleTracker()
        tracker.init()

        # holdout 봉인 (train 시작 전)
        tracker.seal_holdout(
            experiment_id=eid,
            holdout_start=date(2024,1,1),
            holdout_end=date(2024,12,31),
        )

        # 훈련 완료 후 단 한 번만 평가
        eval = tracker.evaluate_holdout(
            experiment_id=eid,
            live_sharpe=0.72,
            backtest_sharpe=1.40,
        )
        assert eval.is_promoted or eval.rejection_reason
    """

    def __init__(
        self,
        db_path: Path = _DB_PATH,
        min_oos_days: int = _MIN_OOS_DAYS,
        min_degradation_ratio: float = _MIN_DEGRADATION_RATIO,
    ) -> None:
        self._db = db_path
        self._min_oos_days = min_oos_days
        self._min_ratio = min_degradation_ratio

    def init(self) -> None:
        with self._rw() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS oos_holdouts (
                    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_id      TEXT NOT NULL UNIQUE,
                    holdout_start      TEXT NOT NULL,
                    holdout_end        TEXT NOT NULL,
                    sealed_at          TEXT NOT NULL,
                    evaluated          INTEGER NOT NULL DEFAULT 0,
                    live_sharpe        REAL,
                    backtest_sharpe    REAL,
                    degradation_ratio  REAL,
                    evaluated_at       TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_oos_exp
                    ON oos_holdouts(experiment_id);
            """)

    def seal_holdout(
        self,
        experiment_id: str,
        holdout_start: date,
        holdout_end: date,
    ) -> HoldoutRecord:
        """holdout 기간 봉인. 동일 experiment_id로 재등록 시 예외 발생."""
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self._rw() as conn:
                conn.execute(
                    "INSERT INTO oos_holdouts "
                    "(experiment_id,holdout_start,holdout_end,sealed_at,evaluated) "
                    "VALUES (?,?,?,?,0)",
                    (experiment_id, str(holdout_start), str(holdout_end), now),
                )
        except sqlite3.IntegrityError:
            raise ValueError(
                f"holdout already sealed for experiment_id={experiment_id} — "
                "re-sealing is not allowed (data snooping prevention)"
            )
        return HoldoutRecord(
            experiment_id=experiment_id,
            holdout_start=holdout_start,
            holdout_end=holdout_end,
            sealed_at=now,
            evaluated=False,
            live_sharpe=None,
            backtest_sharpe=None,
            degradation_ratio=None,
            evaluated_at=None,
        )

    def is_holdout_contaminated(
        self,
        experiment_id: str,
        data_access_log: list[tuple[date, date]],  # [(start, end), ...] — 학습에 사용된 기간
    ) -> bool:
        """학습 데이터 접근 이력이 holdout 기간을 침범하는지 확인."""
        record = self.get_holdout(experiment_id)
        if record is None:
            return False
        hs, he = record.holdout_start, record.holdout_end
        for train_start, train_end in data_access_log:
            # 학습 구간이 holdout과 겹치면 오염
            if train_start <= he and train_end >= hs:
                return True
        return False

    def evaluate_holdout(
        self,
        experiment_id: str,
        live_sharpe: float,
        backtest_sharpe: float,
    ) -> OOSEvaluation:
        """OOS 평가 — 정확히 한 번만 허용.

        두 번째 호출 시 ValueError 발생 (holdout 보호).
        """
        record = self.get_holdout(experiment_id)
        if record is None:
            raise KeyError(f"no holdout registered for experiment_id={experiment_id}")
        if record.evaluated:
            raise ValueError(
                f"holdout for {experiment_id} already evaluated — "
                "second evaluation not allowed (prevents p-hacking on holdout)"
            )

        degradation = (
            live_sharpe / backtest_sharpe
            if abs(backtest_sharpe) > 1e-10 else 0.0
        )
        oos_days = record.oos_days
        now = datetime.now(timezone.utc).isoformat()

        rejection = None
        if oos_days < self._min_oos_days:
            rejection = (
                f"OOS period {oos_days}d < minimum {self._min_oos_days}d"
            )
        elif degradation < self._min_ratio:
            rejection = (
                f"degradation_ratio={degradation:.3f} < minimum {self._min_ratio} "
                f"(live Sharpe {live_sharpe:.3f} vs backtest {backtest_sharpe:.3f})"
            )

        is_promoted = rejection is None and live_sharpe > 0

        with self._rw() as conn:
            conn.execute(
                "UPDATE oos_holdouts SET evaluated=1, live_sharpe=?, "
                "backtest_sharpe=?, degradation_ratio=?, evaluated_at=? "
                "WHERE experiment_id=?",
                (live_sharpe, backtest_sharpe, degradation, now, experiment_id),
            )

        return OOSEvaluation(
            experiment_id=experiment_id,
            live_sharpe=round(live_sharpe, 4),
            backtest_sharpe=round(backtest_sharpe, 4),
            degradation_ratio=round(degradation, 4),
            oos_days=oos_days,
            is_promoted=is_promoted,
            rejection_reason=rejection,
        )

    def get_holdout(self, experiment_id: str) -> Optional[HoldoutRecord]:
        try:
            with self._ro() as conn:
                row = conn.execute(
                    "SELECT experiment_id,holdout_start,holdout_end,sealed_at,"
                    "evaluated,live_sharpe,backtest_sharpe,degradation_ratio,evaluated_at "
                    "FROM oos_holdouts WHERE experiment_id=?",
                    (experiment_id,),
                ).fetchone()
        except Exception:
            return None
        if row is None:
            return None
        eid, hs, he, sealed, evaluated, ls, bs, dr, ev_at = row
        return HoldoutRecord(
            experiment_id=eid,
            holdout_start=date.fromisoformat(hs),
            holdout_end=date.fromisoformat(he),
            sealed_at=sealed,
            evaluated=bool(evaluated),
            live_sharpe=ls,
            backtest_sharpe=bs,
            degradation_ratio=dr,
            evaluated_at=ev_at,
        )

    def list_degradation_issues(self, min_ratio: Optional[float] = None) -> list[HoldoutRecord]:
        """degradation_ratio < threshold인 evaluated holdouts 조회."""
        threshold = min_ratio or self._min_ratio
        try:
            with self._ro() as conn:
                rows = conn.execute(
                    "SELECT experiment_id,holdout_start,holdout_end,sealed_at,"
                    "evaluated,live_sharpe,backtest_sharpe,degradation_ratio,evaluated_at "
                    "FROM oos_holdouts WHERE evaluated=1 AND degradation_ratio < ?",
                    (threshold,),
                ).fetchall()
        except Exception:
            return []
        results = []
        for row in rows:
            eid, hs, he, sealed, evaluated, ls, bs, dr, ev_at = row
            results.append(HoldoutRecord(
                experiment_id=eid,
                holdout_start=date.fromisoformat(hs),
                holdout_end=date.fromisoformat(he),
                sealed_at=sealed,
                evaluated=bool(evaluated),
                live_sharpe=ls,
                backtest_sharpe=bs,
                degradation_ratio=dr,
                evaluated_at=ev_at,
            ))
        return results

    def _ro(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn
