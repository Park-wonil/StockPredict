"""StateDivergenceDetector — cross-component state consistency monitor.

자동 탐지 대상:
  1. pending_exposure_leak   — ExposureTracker에 있지만 fills/order_events에 완료 기록
  2. fill_inconsistency      — fills 테이블에 같은 order_id가 2회 이상 기록
  3. replay_drift            — portfolio_risk_events에 같은 order_id가 2회 이상 기록
  4. oms_portfolio_mismatch  — order_events FILLED인데 ExposureTracker에 pending 잔존
  5. reconciliation_mismatch — fills qty ≠ order_events 최종 filled_qty

탐지만 수행 — 수정은 RecoveryReconciliation 담당. write 금지.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

_log = logging.getLogger("execution.portfolio.divergence")

_PENDING_LOOK_BACK_SEC = 7200  # 2h — pending이 이 시간 이상 미확인이면 leak 의심


@dataclass
class DivergenceEvent:
    kind: str           # 위 5개 중 하나
    severity: str       # 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'INFO'
    order_id: Optional[str]
    ticker: Optional[str]
    detail: str
    detected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def as_dict(self) -> Dict:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "order_id": self.order_id,
            "ticker": self.ticker,
            "detail": self.detail,
            "detected_at": self.detected_at,
        }


@dataclass
class DivergenceReport:
    checked_at: str
    events: List[DivergenceEvent] = field(default_factory=list)

    @property
    def has_critical(self) -> bool:
        return any(e.severity == "CRITICAL" for e in self.events)

    @property
    def has_high(self) -> bool:
        return any(e.severity in ("CRITICAL", "HIGH") for e in self.events)

    def summary(self) -> str:
        counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "INFO": 0}
        for e in self.events:
            counts[e.severity] = counts.get(e.severity, 0) + 1
        return (
            f"[DIVERGENCE REPORT] {self.checked_at} — "
            f"CRITICAL={counts['CRITICAL']} HIGH={counts['HIGH']} "
            f"MEDIUM={counts['MEDIUM']} INFO={counts['INFO']}"
        )

    def log(self) -> None:
        if self.has_critical:
            _log.critical(self.summary())
        elif self.has_high:
            _log.warning(self.summary())
        else:
            _log.info(self.summary())
        for e in self.events:
            lvl = logging.CRITICAL if e.severity == "CRITICAL" else (
                logging.WARNING if e.severity == "HIGH" else logging.INFO
            )
            _log.log(lvl, "[%s] %s order_id=%s ticker=%s detail=%s",
                     e.severity, e.kind, e.order_id, e.ticker, e.detail)


class StateDivergenceDetector:
    """Read-only cross-component state consistency checker.

    Requires access to:
      - db_path: trading.db (fills, order_events, portfolio_risk_events)
      - exposure_tracker: live ExposureTracker instance
    """

    def __init__(self, db_path: Path, exposure_tracker: Any) -> None:
        self._db = db_path
        self._tracker = exposure_tracker

    # ── public API ────────────────────────────────────────────────────────────

    def run_full_check(self, *, look_back_hours: int = 2) -> DivergenceReport:
        """Run all divergence checks and return consolidated report."""
        report = DivergenceReport(checked_at=datetime.now(timezone.utc).isoformat())
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=look_back_hours)
        ).isoformat()

        report.events.extend(self._check_fill_duplicates(cutoff))
        report.events.extend(self._check_replay_duplicates(cutoff))
        report.events.extend(self._check_pending_exposure_leak(cutoff))
        report.events.extend(self._check_oms_portfolio_mismatch())
        report.events.extend(self._check_fill_oms_qty_mismatch(cutoff))

        report.log()
        return report

    # ── checks ────────────────────────────────────────────────────────────────

    def _check_fill_duplicates(self, cutoff: str) -> List[DivergenceEvent]:
        """fills 테이블에서 같은 order_id로 2회 이상 기록된 건 탐지."""
        events = []
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT order_id, ticker, side, COUNT(*) as cnt,
                              SUM(fill_qty) as total_qty
                       FROM fills
                       WHERE filled_at >= ? AND is_dry_run = 0
                       GROUP BY order_id
                       HAVING COUNT(*) > 1""",
                    (cutoff,),
                ).fetchall()
        except Exception as e:
            _log.error("[DIVERGENCE] fill_duplicates query failed: %s", e)
            return events

        for r in rows:
            events.append(DivergenceEvent(
                kind="fill_inconsistency",
                severity="HIGH",
                order_id=r["order_id"],
                ticker=r["ticker"],
                detail=(
                    f"fills 중복: order_id={r['order_id']} "
                    f"count={r['cnt']} total_qty={r['total_qty']}"
                ),
            ))
        return events

    def _check_replay_duplicates(self, cutoff: str) -> List[DivergenceEvent]:
        """portfolio_risk_events에서 같은 order_id + 같은 verdict가 2회 기록된 건."""
        events = []
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT order_id, ticker, COUNT(*) as cnt
                       FROM portfolio_risk_events
                       WHERE decided_at >= ? AND verdict != 'REJECT'
                       GROUP BY order_id
                       HAVING COUNT(*) > 1""",
                    (cutoff,),
                ).fetchall()
        except Exception as e:
            _log.error("[DIVERGENCE] replay_duplicates query failed: %s", e)
            return events

        for r in rows:
            events.append(DivergenceEvent(
                kind="replay_drift",
                severity="MEDIUM",
                order_id=r["order_id"],
                ticker=r["ticker"],
                detail=(
                    f"portfolio_risk_events 중복 evaluate: "
                    f"order_id={r['order_id']} count={r['cnt']}"
                ),
            ))
        return events

    def _check_pending_exposure_leak(self, cutoff: str) -> List[DivergenceEvent]:
        """ExposureTracker pending 중 fills/order_events에 이미 완료 기록이 있는 건."""
        events = []
        pending = self._tracker.pending_list()
        if not pending:
            return events

        pending_ids = [e.order_id for e in pending]

        # portfolio_risk_events.order_id = idempotency_key
        # order_events.idempotency_key 로 조인
        try:
            with self._conn() as conn:
                placeholders = ",".join("?" * len(pending_ids))
                completed_rows = conn.execute(
                    f"""SELECT oe.idempotency_key, oe.new_status, oe.order_no,
                               oe.ticker, oe.event_at
                        FROM order_events oe
                        WHERE oe.idempotency_key IN ({placeholders})
                          AND oe.new_status IN ('FILLED','CANCELLED','FAILED',
                                                'PARTIALLY_FILLED')
                          AND oe.event_at >= ?
                        ORDER BY oe.event_at DESC""",
                    (*pending_ids, cutoff),
                ).fetchall()
        except Exception as e:
            _log.error("[DIVERGENCE] pending_leak query failed: %s", e)
            return events

        completed_by_ikey: Dict[str, dict] = {}
        for r in completed_rows:
            ikey = r["idempotency_key"]
            if ikey and ikey not in completed_by_ikey:
                completed_by_ikey[ikey] = dict(r)

        for entry in pending:
            if entry.order_id in completed_by_ikey:
                completed = completed_by_ikey[entry.order_id]
                events.append(DivergenceEvent(
                    kind="pending_exposure_leak",
                    severity="HIGH",
                    order_id=entry.order_id,
                    ticker=entry.ticker,
                    detail=(
                        f"ExposureTracker pending but order_events status="
                        f"{completed['new_status']} "
                        f"at {completed['event_at']}"
                    ),
                ))
        return events

    def _check_oms_portfolio_mismatch(self) -> List[DivergenceEvent]:
        """ExposureTracker pending 건 중 register 이후 2h 초과한 stale 건."""
        import time
        events = []
        now = time.monotonic()
        stale_threshold = _PENDING_LOOK_BACK_SEC

        pending = self._tracker.pending_list()
        for entry in pending:
            age = now - entry.registered_at
            if age > stale_threshold:
                events.append(DivergenceEvent(
                    kind="oms_portfolio_mismatch",
                    severity="CRITICAL",
                    order_id=entry.order_id,
                    ticker=entry.ticker,
                    detail=(
                        f"Stale pending exposure: "
                        f"ticker={entry.ticker} side={entry.side} "
                        f"age={age/3600:.1f}h — order never confirmed"
                    ),
                ))
        return events

    def _check_fill_oms_qty_mismatch(self, cutoff: str) -> List[DivergenceEvent]:
        """fills.fill_qty 합계 vs order_events의 filled_qty 불일치 탐지."""
        events = []
        try:
            with self._conn() as conn:
                # fills 합계 by order_no
                fill_rows = conn.execute(
                    """SELECT order_no, ticker, SUM(fill_qty) as fill_total
                       FROM fills
                       WHERE filled_at >= ? AND order_no IS NOT NULL AND is_dry_run=0
                       GROUP BY order_no""",
                    (cutoff,),
                ).fetchall()

                # order_events 최종 filled_qty by order_no
                oe_rows = conn.execute(
                    """SELECT order_no, filled_qty, ticker, event_at
                       FROM order_events
                       WHERE order_no IS NOT NULL AND event_at >= ?
                         AND new_status IN ('FILLED','PARTIALLY_FILLED')
                       ORDER BY event_at DESC""",
                    (cutoff,),
                ).fetchall()
        except Exception as e:
            _log.error("[DIVERGENCE] fill_oms_qty_mismatch query failed: %s", e)
            return events

        oe_by_ono: Dict[str, dict] = {}
        for r in oe_rows:
            ono = r["order_no"]
            if ono and ono not in oe_by_ono:
                oe_by_ono[ono] = dict(r)

        for fr in fill_rows:
            ono = fr["order_no"]
            oe = oe_by_ono.get(ono)
            if oe is None:
                continue
            fill_total = int(fr["fill_total"] or 0)
            oe_qty = int(oe["filled_qty"] or 0)
            if fill_total != oe_qty:
                events.append(DivergenceEvent(
                    kind="reconciliation_mismatch",
                    severity="HIGH",
                    order_id=ono,
                    ticker=fr["ticker"],
                    detail=(
                        f"fills.total_qty={fill_total} ≠ "
                        f"order_events.filled_qty={oe_qty} "
                        f"order_no={ono}"
                    ),
                ))
        return events

    # ── internal ──────────────────────────────────────────────────────────────

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA query_only=ON")  # read-only guard
        try:
            yield conn
        finally:
            conn.close()
