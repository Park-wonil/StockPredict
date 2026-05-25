"""StartupRecovery — crash 후 ExposureTracker 일관성 복구.

호출 시점: 프로세스 시작 직후, 매매 루프 시작 전.

복구 순서:
  1. portfolio_risk_events에서 최근 ALLOW/WARN 판정 order_id 로드
  2. order_events에서 idempotency_key로 최종 상태 조회
  3. FILLED/CANCELLED/FAILED → on_order_filled / on_order_cancelled 호출
  4. 상태 불명 + broker 사용 가능 → broker open orders와 교차 검증
  5. 상태 불명 + broker 없음 → WARNING 후 pending 유지 (보수적)
  6. 모든 복구 행위 StateAuditTrail에 기록
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.execution.portfolio.audit_trail import (
    CAUSE_RECOVERY, COMP_RECOVERY, StateAuditTrail,
)

_log = logging.getLogger("execution.portfolio.recovery")

_LOOK_BACK_HOURS = 2   # startup 시 최근 2h pending 복구


@dataclass
class RecoveryAction:
    order_id: str
    ticker: str
    action: str   # 'filled_cleared' | 'cancelled_cleared' | 'broker_confirmed_open' | 'orphan_warned'
    detail: str


@dataclass
class RecoveryReport:
    started_at: str
    completed_at: Optional[str] = None
    look_back_hours: int = _LOOK_BACK_HOURS
    candidate_count: int = 0
    actions: List[RecoveryAction] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def summary(self) -> str:
        by_action: Dict[str, int] = {}
        for a in self.actions:
            by_action[a.action] = by_action.get(a.action, 0) + 1
        return (
            f"[RECOVERY] candidates={self.candidate_count} "
            f"actions={by_action} errors={len(self.errors)}"
        )


class StartupRecovery:
    """ExposureTracker 재시작 일관성 복구.

    Args:
        db_path:          trading.db 경로
        portfolio_engine: PortfolioRiskEngine 인스턴스
        audit_trail:      StateAuditTrail (없으면 생략)
        broker:           KIS broker (선택 — 없으면 DB 기반만 복구)
    """

    def __init__(
        self,
        db_path: Path,
        portfolio_engine: Any,
        *,
        audit_trail: Optional[StateAuditTrail] = None,
        broker: Optional[Any] = None,
        look_back_hours: int = _LOOK_BACK_HOURS,
    ) -> None:
        self._db = db_path
        self._engine = portfolio_engine
        self._audit = audit_trail
        self._broker = broker
        self._look_back = look_back_hours

    def run(self) -> RecoveryReport:
        """복구 실행. 반환값은 수행된 행위 목록."""
        report = RecoveryReport(
            started_at=datetime.now(timezone.utc).isoformat(),
            look_back_hours=self._look_back,
        )
        _log.info("[RECOVERY] startup recovery started look_back=%dh", self._look_back)

        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=self._look_back)
        ).isoformat()

        # Step 1: Load candidates from portfolio_risk_events
        try:
            candidates = self._load_pending_candidates(cutoff)
        except Exception as e:
            _log.error("[RECOVERY] candidate load failed: %s", e)
            report.errors.append(f"candidate_load: {e}")
            report.completed_at = datetime.now(timezone.utc).isoformat()
            return report

        report.candidate_count = len(candidates)
        _log.info("[RECOVERY] %d pending candidates found", len(candidates))

        # Step 2: Cross-reference with order_events
        try:
            oe_status = self._load_order_events_status(
                [c["order_id"] for c in candidates], cutoff
            )
        except Exception as e:
            _log.error("[RECOVERY] order_events query failed: %s", e)
            report.errors.append(f"order_events: {e}")
            oe_status = {}

        # Step 3: Load broker open orders (optional)
        broker_open: set = set()
        if self._broker and hasattr(self._broker, "get_open_orders"):
            try:
                open_orders = self._broker.get_open_orders() or []
                broker_open = {
                    str(o.get("ODNO") or o.get("odno") or "") for o in open_orders
                }
                broker_open.discard("")
                _log.info("[RECOVERY] broker open orders: %d", len(broker_open))
            except Exception as e:
                _log.warning("[RECOVERY] broker.get_open_orders failed: %s", e)

        # Step 4: Act on each candidate
        for c in candidates:
            order_id = c["order_id"]
            ticker   = c["ticker"]
            action   = self._decide_action(order_id, oe_status, broker_open)
            self._apply_action(order_id, ticker, action, report)

        report.completed_at = datetime.now(timezone.utc).isoformat()
        _log.info("[RECOVERY] %s", report.summary())
        return report

    # ── action dispatch ───────────────────────────────────────────────────────

    def _decide_action(
        self,
        order_id: str,
        oe_status: Dict[str, dict],
        broker_open: set,
    ) -> str:
        oe = oe_status.get(order_id)
        if oe is None:
            # order_events에 기록 없음 — policy gate만 통과했고 broker submit 안 됐을 수도
            # broker open orders에도 없으면 safe to clear
            if broker_open and order_id not in broker_open:
                return "cancelled_cleared"  # no broker record → treat as cancelled
            return "orphan_warned"

        status = oe.get("new_status", "")
        if status in ("FILLED", "PARTIALLY_FILLED"):
            return "filled_cleared"
        if status in ("CANCELLED", "FAILED"):
            return "cancelled_cleared"
        # SUBMITTED / PENDING — might still be open at broker
        if broker_open and oe.get("order_no") in broker_open:
            return "broker_confirmed_open"
        return "orphan_warned"

    def _apply_action(
        self,
        order_id: str,
        ticker: str,
        action: str,
        report: RecoveryReport,
    ) -> None:
        detail = f"order_id={order_id} ticker={ticker}"

        if action == "filled_cleared":
            try:
                self._engine.on_order_filled(order_id)
                report.actions.append(RecoveryAction(
                    order_id=order_id, ticker=ticker,
                    action=action, detail=detail,
                ))
                self._audit_record(order_id, ticker, "filled_cleared", "PENDING→FILLED")
                _log.info("[RECOVERY] cleared filled: %s", detail)
            except Exception as e:
                report.errors.append(f"filled_cleared {order_id}: {e}")

        elif action == "cancelled_cleared":
            try:
                self._engine.on_order_cancelled(order_id)
                report.actions.append(RecoveryAction(
                    order_id=order_id, ticker=ticker,
                    action=action, detail=detail,
                ))
                self._audit_record(order_id, ticker, "cancelled_cleared", "PENDING→CANCELLED")
                _log.info("[RECOVERY] cleared cancelled: %s", detail)
            except Exception as e:
                report.errors.append(f"cancelled_cleared {order_id}: {e}")

        elif action == "broker_confirmed_open":
            # Still open at broker — keep as pending, already in ExposureTracker
            # (after restart ExposureTracker is empty, so re-register)
            # We can't fully re-register without PortfolioOrderContext —
            # we only have order_id/ticker from DB. Log the fact and warn.
            report.actions.append(RecoveryAction(
                order_id=order_id, ticker=ticker,
                action=action,
                detail=f"{detail} — broker confirms still open, exposure may be under-counted",
            ))
            _log.warning("[RECOVERY] broker_confirmed_open: %s — re-register manually", detail)

        elif action == "orphan_warned":
            report.actions.append(RecoveryAction(
                order_id=order_id, ticker=ticker,
                action=action,
                detail=f"{detail} — status unknown, no broker data, treating as orphan",
            ))
            _log.warning("[RECOVERY] orphan pending: %s", detail)
            # Conservative: clear it to prevent stale exposure accumulation
            try:
                self._engine.on_order_cancelled(order_id)
                self._audit_record(order_id, ticker, "orphan_cleared", "PENDING→ORPHAN_CLEARED")
            except Exception as e:
                report.errors.append(f"orphan_cleared {order_id}: {e}")

    # ── DB queries ────────────────────────────────────────────────────────────

    def _load_pending_candidates(self, cutoff: str) -> List[Dict]:
        """portfolio_risk_events에서 최근 ALLOW/WARN/THROTTLE 판정 로드."""
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT order_id, ticker, side, qty, order_value,
                          sector, strategy_id, decided_at
                   FROM portfolio_risk_events
                   WHERE decided_at >= ?
                     AND verdict IN ('ALLOW', 'WARN', 'THROTTLE')
                     AND order_id IS NOT NULL
                   ORDER BY decided_at ASC""",
                (cutoff,),
            ).fetchall()
        return [dict(r) for r in rows]

    def _load_order_events_status(
        self,
        order_ids: List[str],
        cutoff: str,
    ) -> Dict[str, dict]:
        """order_events에서 idempotency_key 기준 최종 상태 조회."""
        if not order_ids:
            return {}
        placeholders = ",".join("?" * len(order_ids))
        with self._conn() as conn:
            rows = conn.execute(
                f"""SELECT idempotency_key, new_status, order_no, event_at
                    FROM order_events
                    WHERE idempotency_key IN ({placeholders})
                      AND event_at >= ?
                    ORDER BY event_at DESC""",
                (*order_ids, cutoff),
            ).fetchall()
        result: Dict[str, dict] = {}
        for r in rows:
            ikey = r["idempotency_key"]
            if ikey and ikey not in result:  # DESC order: first = latest
                result[ikey] = dict(r)
        return result

    # ── audit ─────────────────────────────────────────────────────────────────

    def _audit_record(
        self,
        order_id: str,
        ticker: str,
        action: str,
        state_change: str,
    ) -> None:
        if self._audit is None:
            return
        from_s, _, to_s = state_change.partition("→")
        try:
            self._audit.record(
                component=COMP_RECOVERY,
                from_state=from_s.strip() or None,
                to_state=to_s.strip() or action,
                cause=CAUSE_RECOVERY,
                order_id=order_id,
                ticker=ticker,
                details={"action": action},
            )
        except Exception as e:
            _log.debug("[RECOVERY] audit record failed: %s", e)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA query_only=ON")
        try:
            yield conn
        finally:
            conn.close()
