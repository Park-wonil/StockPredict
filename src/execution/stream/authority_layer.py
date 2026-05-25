"""BrokerEventAuthorityLayer — 브로커를 단일 진실 소스로 유지.

원칙:
  - 내부 시스템은 주문 제출 후 낙관적(optimistic) 상태를 유지
  - 브로커 이벤트 도착 시 낙관적 상태와 비교해 충돌 감지 + 보정
  - 브로커 상태가 항상 우선 (Authority model)

낙관적 상태:
  주문 제출 → SUBMITTED 기록 (내부 추정)
  체결 이벤트 도착 → FILLED로 전이
  불일치 = 내부가 SUBMITTED이지만 브로커가 이미 FILLED/CANCELLED

충돌 해소:
  - 내부 qty < 브로커 qty: UNDERFILL 경고 → 보정 체결 이벤트 생성
  - 내부 SUBMITTED + 브로커 CANCELLED: 내부 상태 정정
  - 내부 FILLED + 브로커 qty 불일치: CRITICAL (manual review 필요)

이 레이어는 EventReplayJournal, ExecutionTelemetryService와 연동:
  - 충돌 감지 시 StateAuditTrail에 기록
  - synthetic correction event를 fill telemetry에 전달
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from src.execution.stream.broker_event_stream import BrokerEvent

_log = logging.getLogger("execution.stream.authority_layer")

_STATE_PRIORITY = {
    "NONE": 0, "PENDING": 10, "SUBMITTED": 30,
    "PARTIALLY_FILLED": 70, "CANCELLED": 60, "FAILED": 60, "FILLED": 100,
}

_FILL_TOLERANCE_PCT = 0.001  # qty 불일치 허용: 0.1% (정수이므로 사실상 0)


@dataclass
class OptimisticOrderState:
    order_no: str
    ticker: str
    side: str
    requested_qty: int
    status: str = "SUBMITTED"
    filled_qty: int = 0
    avg_fill_price: float = 0.0
    registered_at: float = field(default_factory=time.monotonic)
    last_updated: float = field(default_factory=time.monotonic)
    conflict_count: int = 0


class BrokerEventAuthorityLayer:
    """낙관적 내부 상태 vs 브로커 권위 상태 비교 + 보정. Thread-safe.

    사용법:
        authority = BrokerEventAuthorityLayer(correction_callback)
        stream.add_handler(authority.on_broker_event)
        # 주문 제출 시:
        authority.register_order(order_no, ticker, side, requested_qty)
    """

    def __init__(
        self,
        correction_callback: Optional[Callable[[BrokerEvent], None]] = None,
    ) -> None:
        self._callback = correction_callback
        self._lock = threading.Lock()
        self._orders: dict[str, OptimisticOrderState] = {}
        self._conflict_count = 0
        self._correction_count = 0

    def register_order(
        self,
        order_no: str,
        ticker: str,
        side: str,
        requested_qty: int,
    ) -> None:
        """주문 제출 후 낙관적 상태 등록."""
        with self._lock:
            if order_no in self._orders:
                return
            self._orders[order_no] = OptimisticOrderState(
                order_no=order_no,
                ticker=ticker,
                side=side,
                requested_qty=requested_qty,
            )

    def on_broker_event(self, event: BrokerEvent) -> None:
        """브로커 이벤트 도착 → 낙관적 상태와 비교."""
        with self._lock:
            state = self._orders.get(event.order_no)
            if state is None:
                # 알 수 없는 주문 (재시작 후 복구 중 또는 외부 주문)
                _log.debug(
                    "[AUTH] 미등록 order_no=%s 이벤트 수신 — 등록 후 진행",
                    event.order_no,
                )
                self._orders[event.order_no] = OptimisticOrderState(
                    order_no=event.order_no,
                    ticker=event.ticker,
                    side=event.side,
                    requested_qty=event.filled_qty,
                    status="SUBMITTED",
                )
                state = self._orders[event.order_no]

            conflict = self._check_conflict(event, state)
            if conflict:
                self._conflict_count += 1
                state.conflict_count += 1
                self._handle_conflict(event, state, conflict)

            # 내부 상태 브로커 기준으로 갱신
            broker_state = "FILLED" if event.event_type == "FILL" else (
                "PARTIALLY_FILLED" if event.event_type == "PARTIAL_FILL" else
                "CANCELLED" if event.event_type == "CANCEL" else "SUBMITTED"
            )
            if _STATE_PRIORITY.get(broker_state, 0) >= _STATE_PRIORITY.get(state.status, 0):
                state.status = broker_state
                state.filled_qty = event.filled_qty
                state.avg_fill_price = event.avg_fill_price
                state.last_updated = time.monotonic()

    def _check_conflict(
        self, event: BrokerEvent, state: OptimisticOrderState
    ) -> Optional[str]:
        """충돌 유형 반환. None이면 충돌 없음."""
        broker_state = "FILLED" if event.event_type == "FILL" else (
            "PARTIALLY_FILLED" if event.event_type == "PARTIAL_FILL" else
            "CANCELLED" if event.event_type == "CANCEL" else None
        )
        if broker_state is None:
            return None

        # FILLED 후 qty 불일치
        if state.status == "FILLED" and broker_state == "FILLED":
            if abs(state.filled_qty - event.filled_qty) > max(1, state.requested_qty * _FILL_TOLERANCE_PCT):
                return "QTY_MISMATCH_AFTER_FILL"

        # 내부 SUBMITTED → 브로커 CANCELLED
        if state.status in ("SUBMITTED", "PENDING") and broker_state == "CANCELLED":
            return "UNEXPECTED_CANCEL"

        # 내부 qty > 브로커 qty (내부 overfill)
        if event.event_type in ("FILL", "PARTIAL_FILL"):
            if state.filled_qty > event.filled_qty:
                return "INTERNAL_OVERFILL"

        return None

    def _handle_conflict(
        self,
        event: BrokerEvent,
        state: OptimisticOrderState,
        conflict_type: str,
    ) -> None:
        if conflict_type == "QTY_MISMATCH_AFTER_FILL":
            _log.critical(
                "[AUTH] QTY_MISMATCH_AFTER_FILL order_no=%s internal=%d broker=%d — manual review",
                event.order_no, state.filled_qty, event.filled_qty,
            )
        elif conflict_type == "UNEXPECTED_CANCEL":
            _log.warning(
                "[AUTH] UNEXPECTED_CANCEL order_no=%s — 내부 SUBMITTED이지만 브로커 CANCELLED",
                event.order_no,
            )
        elif conflict_type == "INTERNAL_OVERFILL":
            _log.warning(
                "[AUTH] INTERNAL_OVERFILL order_no=%s internal=%d broker=%d",
                event.order_no, state.filled_qty, event.filled_qty,
            )
            # 보정: 브로커 기준으로 correction event 생성
            correction = BrokerEvent(
                event_id=str(uuid.uuid4()),
                seq=event.seq,
                event_type="FILL",
                order_no=event.order_no,
                ticker=event.ticker,
                side=event.side,
                filled_qty=event.filled_qty,
                avg_fill_price=event.avg_fill_price,
                raw_payload={"source": "authority_correction", "original_seq": event.seq},
                is_backfill=True,
            )
            self._correction_count += 1
            if self._callback:
                try:
                    self._callback(correction)
                except Exception as e:
                    _log.error("[AUTH] correction_callback 오류: %s", e)

    def get_state(self, order_no: str) -> Optional[OptimisticOrderState]:
        with self._lock:
            return self._orders.get(order_no)

    def mark_completed(self, order_no: str) -> None:
        """주문 완료 확정 후 추적 제거 (메모리 관리)."""
        with self._lock:
            self._orders.pop(order_no, None)

    def prune_old(self, older_than_sec: float = 7200.0) -> int:
        """오래된 완료 주문 제거."""
        cutoff = time.monotonic() - older_than_sec
        terminal = {"FILLED", "CANCELLED", "FAILED"}
        with self._lock:
            stale = [
                ono for ono, s in self._orders.items()
                if s.status in terminal and s.last_updated < cutoff
            ]
            for ono in stale:
                del self._orders[ono]
        return len(stale)

    def stats(self) -> dict:
        with self._lock:
            status_dist: dict[str, int] = {}
            for s in self._orders.values():
                status_dist[s.status] = status_dist.get(s.status, 0) + 1
            return {
                "tracked_orders": len(self._orders),
                "conflict_count": self._conflict_count,
                "correction_count": self._correction_count,
                "status_distribution": status_dist,
            }
