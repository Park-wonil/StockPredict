"""StateAuditTrail — 상태 전이 인과관계 추적.

모든 중요 상태 전이에 state_transition_id를 부여하고
causality chain(부모 전이 ID)을 기록한다.

fill lineage:  CREATED → SUBMITTED → FILLED → exposure_cleared
expose lineage: evaluate → register_pending → filled/cancelled
replay lineage: policy_decision → portfolio_decision → fill → reconciliation

스키마: state_transitions 테이블 (append-only, UPDATE/DELETE 절대 금지)
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_log = logging.getLogger("execution.portfolio.audit_trail")

_DDL = """
CREATE TABLE IF NOT EXISTS state_transitions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    transition_id   TEXT NOT NULL UNIQUE,
    order_id        TEXT,
    order_no        TEXT,
    ticker          TEXT,
    component       TEXT NOT NULL,
    from_state      TEXT,
    to_state        TEXT NOT NULL,
    cause           TEXT NOT NULL,
    cause_id        TEXT,
    details         TEXT,
    ts              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_st_order_id   ON state_transitions(order_id, ts);
CREATE INDEX IF NOT EXISTS idx_st_ticker      ON state_transitions(ticker, ts);
CREATE INDEX IF NOT EXISTS idx_st_component   ON state_transitions(component, ts);
CREATE INDEX IF NOT EXISTS idx_st_cause_id    ON state_transitions(cause_id);
"""

# component 상수 — 오타 방지
COMP_EXPOSURE_TRACKER = "ExposureTracker"
COMP_PARTIAL_FILL     = "PartialFillHandler"
COMP_POLICY_ENGINE    = "PolicyEngine"
COMP_PORTFOLIO_ENGINE = "PortfolioEngine"
COMP_RECONCILIATION   = "Reconciliation"
COMP_RECOVERY         = "StartupRecovery"
COMP_TELEMETRY        = "TelemetryService"

# cause 상수
CAUSE_FILL            = "FILL"
CAUSE_CANCEL          = "CANCEL"
CAUSE_TIMEOUT         = "TIMEOUT"
CAUSE_BROKER_SYNC     = "BROKER_SYNC"
CAUSE_POLICY_GATE     = "POLICY_GATE"
CAUSE_PORTFOLIO_GATE  = "PORTFOLIO_GATE"
CAUSE_RECOVERY        = "RECOVERY"
CAUSE_OPERATOR        = "OPERATOR"
CAUSE_FILL_AFTER_TO   = "FILL_AFTER_TIMEOUT"


class StateAuditTrail:
    """Append-only state transition recorder.

    Thread-safe via SQLite WAL.  절대 UPDATE/DELETE 호출 금지.
    """

    def __init__(self, db_path: Path) -> None:
        self._db = db_path
        self._ensure_schema()

    def record(
        self,
        *,
        component: str,
        from_state: Optional[str],
        to_state: str,
        cause: str,
        order_id: Optional[str] = None,
        order_no: Optional[str] = None,
        ticker: Optional[str] = None,
        cause_id: Optional[str] = None,
        details: Optional[Dict] = None,
    ) -> str:
        """Record one state transition. Returns transition_id."""
        tid = str(uuid.uuid4())
        row = {
            "transition_id": tid,
            "order_id":      order_id,
            "order_no":      order_no,
            "ticker":        ticker,
            "component":     component,
            "from_state":    from_state,
            "to_state":      to_state,
            "cause":         cause,
            "cause_id":      cause_id,
            "details":       json.dumps(details, ensure_ascii=False) if details else None,
            "ts":            datetime.now(timezone.utc).isoformat(),
        }
        try:
            with self._conn() as conn:
                conn.execute(
                    """INSERT INTO state_transitions
                       (transition_id, order_id, order_no, ticker, component,
                        from_state, to_state, cause, cause_id, details, ts)
                       VALUES
                       (:transition_id, :order_id, :order_no, :ticker, :component,
                        :from_state, :to_state, :cause, :cause_id, :details, :ts)""",
                    row,
                )
                conn.commit()
        except Exception as e:
            _log.error("[AUDIT] record failed component=%s cause=%s: %s", component, cause, e)
        return tid

    # ── lineage queries ───────────────────────────────────────────────────────

    def fill_lineage(self, order_id: str) -> List[Dict]:
        """특정 order_id의 전체 전이 이력 (시간순)."""
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT * FROM state_transitions
                       WHERE order_id = ?
                       ORDER BY ts ASC""",
                    (order_id,),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            _log.error("[AUDIT] fill_lineage query failed: %s", e)
            return []

    def exposure_lineage(self, order_id: str) -> List[Dict]:
        """ExposureTracker 관련 전이만 조회."""
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT * FROM state_transitions
                       WHERE order_id = ?
                         AND component IN (?, ?)
                       ORDER BY ts ASC""",
                    (order_id, COMP_EXPOSURE_TRACKER, COMP_PORTFOLIO_ENGINE),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            _log.error("[AUDIT] exposure_lineage query failed: %s", e)
            return []

    def anomaly_transitions(self, *, since_hours: int = 24) -> List[Dict]:
        """비정상 전이 조회 (FILL_AFTER_TIMEOUT, unexpected RECOVERY 등)."""
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).isoformat()
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT * FROM state_transitions
                       WHERE cause IN (?, ?)
                         AND ts >= ?
                       ORDER BY ts DESC""",
                    (CAUSE_FILL_AFTER_TO, CAUSE_RECOVERY, cutoff),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            _log.error("[AUDIT] anomaly_transitions query failed: %s", e)
            return []

    def query_by_ticker(self, ticker: str, *, since_hours: int = 24) -> List[Dict]:
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).isoformat()
        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """SELECT * FROM state_transitions
                       WHERE ticker = ? AND ts >= ?
                       ORDER BY ts DESC LIMIT 200""",
                    (ticker, cutoff),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            _log.error("[AUDIT] query_by_ticker failed: %s", e)
            return []

    # ── internal ──────────────────────────────────────────────────────────────

    def _ensure_schema(self) -> None:
        try:
            with self._conn() as conn:
                conn.executescript(_DDL)
        except Exception as e:
            _log.error("[AUDIT] schema init failed: %s", e)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            yield conn
        finally:
            conn.close()
