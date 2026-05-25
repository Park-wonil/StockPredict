"""EventConsistencyAudit — 스트림 vs fills 테이블 일관성 감사.

감사 항목:
  1. stream_not_in_fills: broker_event_journal에 있지만 fills 테이블에 없는 체결
     → 이벤트는 수신했지만 텔레메트리 기록에 실패한 경우
  2. fills_not_in_stream: fills 테이블에 있지만 broker_event_journal에 없는 체결
     → 직접 DB 삽입, reconciliation 보정, 또는 스트림 누락
  3. qty_mismatch: 같은 order_no에서 fills.total_qty ≠ journal의 최종 filled_qty
  4. seq_gaps: broker_event_journal의 seq_id 연속성 위반
  5. backfill_ratio: 전체 이벤트 중 is_backfill 비율 — 높으면 폴링 불안정

사용법:
  audit = EventConsistencyAudit()
  report = audit.run(date_str="2026-05-24")
  if report.has_issue:
      alert(report.summary())

EOD 또는 운영자 온디맨드로 실행. 읽기 전용 쿼리만 사용.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_log = logging.getLogger("execution.stream.consistency_audit")

_DB_PATH = Path(__file__).resolve().parents[4] / "data" / "trading.db"
_QTY_TOLERANCE = 0  # 수량 불일치 허용 없음


@dataclass
class AuditFinding:
    check_name: str
    severity: str          # INFO | WARNING | CRITICAL
    order_no: Optional[str]
    detail: str


@dataclass
class ConsistencyAuditReport:
    date_str: str
    audited_at: str
    journal_event_count: int
    fills_count: int
    backfill_ratio: float
    findings: list[AuditFinding] = field(default_factory=list)

    @property
    def has_issue(self) -> bool:
        return any(f.severity in ("WARNING", "CRITICAL") for f in self.findings)

    @property
    def critical_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "CRITICAL")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "WARNING")

    def summary(self) -> str:
        lines = [
            f"[CONSISTENCY AUDIT] {self.date_str} — "
            f"journal={self.journal_event_count} fills={self.fills_count} "
            f"backfill={self.backfill_ratio:.1%}",
            f"  CRITICAL={self.critical_count} WARNING={self.warning_count}",
        ]
        for f in self.findings:
            tag = f"[{f.severity}]"
            ono = f" order_no={f.order_no}" if f.order_no else ""
            lines.append(f"  {tag} [{f.check_name}]{ono} {f.detail}")
        return "\n".join(lines)


class EventConsistencyAudit:
    """읽기 전용 일관성 감사기. 공유 trading.db에서 직접 쿼리."""

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def run(self, date_str: str) -> ConsistencyAuditReport:
        """날짜(YYYY-MM-DD) 기준 전체 감사 수행."""
        now_iso = datetime.now(timezone.utc).isoformat()
        findings: list[AuditFinding] = []

        with self._connect() as conn:
            journal_count, backfill_count = self._count_journal(conn, date_str)
            fills_count = self._count_fills(conn, date_str)

            findings += self._check_stream_not_in_fills(conn, date_str)
            findings += self._check_fills_not_in_stream(conn, date_str)
            findings += self._check_qty_mismatch(conn, date_str)
            findings += self._check_seq_gaps(conn, date_str)

        backfill_ratio = (backfill_count / journal_count) if journal_count else 0.0
        if backfill_ratio > 0.1:
            findings.append(AuditFinding(
                check_name="backfill_ratio",
                severity="WARNING",
                order_no=None,
                detail=f"backfill={backfill_count}/{journal_count} ({backfill_ratio:.1%}) — 폴링 불안정 의심",
            ))

        report = ConsistencyAuditReport(
            date_str=date_str,
            audited_at=now_iso,
            journal_event_count=journal_count,
            fills_count=fills_count,
            backfill_ratio=backfill_ratio,
            findings=findings,
        )

        if report.has_issue:
            _log.warning(report.summary())
        else:
            _log.info("[AUDIT] %s — 이상 없음 (journal=%d fills=%d)",
                      date_str, journal_count, fills_count)

        return report

    def _count_journal(self, conn: sqlite3.Connection, date_str: str) -> tuple[int, int]:
        row = conn.execute(
            "SELECT COUNT(*), SUM(is_backfill) FROM broker_event_journal "
            "WHERE journaled_at >= ? AND journaled_at < ?",
            (f"{date_str}T00:00:00", f"{date_str}T23:59:59.999999"),
        ).fetchone()
        total = row[0] or 0
        backfill = int(row[1] or 0)
        return total, backfill

    def _count_fills(self, conn: sqlite3.Connection, date_str: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) FROM fills WHERE filled_at >= ? AND filled_at < ? AND is_dry_run = 0",
            (f"{date_str}T00:00:00", f"{date_str}T23:59:59.999999"),
        ).fetchone()
        return row[0] if row else 0

    def _check_stream_not_in_fills(
        self, conn: sqlite3.Connection, date_str: str
    ) -> list[AuditFinding]:
        """journal에 FILL/PARTIAL_FILL이 있지만 fills 테이블에 없는 주문."""
        rows = conn.execute(
            """
            SELECT DISTINCT j.order_no, j.filled_qty, j.avg_fill_price
            FROM broker_event_journal j
            WHERE j.journaled_at >= ? AND j.journaled_at < ?
              AND j.event_type IN ('FILL', 'PARTIAL_FILL')
              AND NOT EXISTS (
                  SELECT 1 FROM fills f
                  WHERE f.order_no = j.order_no
                    AND f.is_dry_run = 0
              )
            """,
            (f"{date_str}T00:00:00", f"{date_str}T23:59:59.999999"),
        ).fetchall()

        findings = []
        for order_no, qty, price in rows:
            findings.append(AuditFinding(
                check_name="stream_not_in_fills",
                severity="CRITICAL",
                order_no=order_no,
                detail=f"journal에 체결 기록이 있지만 fills 테이블에 없음 qty={qty} price={price:.0f}",
            ))
        return findings

    def _check_fills_not_in_stream(
        self, conn: sqlite3.Connection, date_str: str
    ) -> list[AuditFinding]:
        """fills 테이블에 있지만 journal에 없는 체결 — 직접 삽입 또는 reconciliation."""
        rows = conn.execute(
            """
            SELECT DISTINCT f.order_no, SUM(f.fill_qty) as total_qty
            FROM fills f
            WHERE f.filled_at >= ? AND f.filled_at < ? AND f.is_dry_run = 0
              AND f.order_no IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM broker_event_journal j
                  WHERE j.order_no = f.order_no
              )
            GROUP BY f.order_no
            """,
            (f"{date_str}T00:00:00", f"{date_str}T23:59:59.999999"),
        ).fetchall()

        findings = []
        for order_no, total_qty in rows:
            # RECON- prefix는 reconciliation 보정 — INFO 레벨
            severity = "INFO" if str(order_no).startswith("RECON-") else "WARNING"
            findings.append(AuditFinding(
                check_name="fills_not_in_stream",
                severity=severity,
                order_no=order_no,
                detail=f"fills에만 존재 qty={total_qty} (reconciliation 또는 직접 삽입)",
            ))
        return findings

    def _check_qty_mismatch(
        self, conn: sqlite3.Connection, date_str: str
    ) -> list[AuditFinding]:
        """journal 최종 filled_qty ≠ fills 합계 qty."""
        rows = conn.execute(
            """
            SELECT
                j.order_no,
                MAX(j.filled_qty) as journal_qty,
                SUM(f.fill_qty)   as fill_qty
            FROM broker_event_journal j
            JOIN fills f ON f.order_no = j.order_no AND f.is_dry_run = 0
            WHERE j.journaled_at >= ? AND j.journaled_at < ?
              AND j.event_type = 'FILL'
            GROUP BY j.order_no
            HAVING ABS(journal_qty - fill_qty) > ?
            """,
            (f"{date_str}T00:00:00", f"{date_str}T23:59:59.999999", _QTY_TOLERANCE),
        ).fetchall()

        findings = []
        for order_no, j_qty, f_qty in rows:
            findings.append(AuditFinding(
                check_name="qty_mismatch",
                severity="CRITICAL",
                order_no=order_no,
                detail=f"journal_qty={j_qty} fills_qty={f_qty} 불일치",
            ))
        return findings

    def _check_seq_gaps(
        self, conn: sqlite3.Connection, date_str: str
    ) -> list[AuditFinding]:
        """seq_id 연속성 위반 감지."""
        rows = conn.execute(
            """
            SELECT seq_id,
                   LAG(seq_id) OVER (ORDER BY seq_id) as prev_seq
            FROM broker_event_journal
            WHERE journaled_at >= ? AND journaled_at < ?
            ORDER BY seq_id
            """,
            (f"{date_str}T00:00:00", f"{date_str}T23:59:59.999999"),
        ).fetchall()

        findings = []
        gap_count = 0
        for seq_id, prev_seq in rows:
            if prev_seq is not None and seq_id - prev_seq > 1:
                gap_count += 1

        if gap_count > 0:
            findings.append(AuditFinding(
                check_name="seq_gaps",
                severity="WARNING",
                order_no=None,
                detail=f"seq_id gap {gap_count}건 감지 — backfill 또는 프로세스 재시작 가능성",
            ))
        return findings

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn
