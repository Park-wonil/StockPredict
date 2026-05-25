"""EventOrderingGuard — 이벤트 상태 머신 위반 방어.

KIS REST 폴링 환경에서 발생 가능한 순서 문제:
  1. CANCEL-before-FILL race: 취소 확인 폴링이 먼저 도착했지만 실제로는 이미 체결됨
  2. Stale overwrite: 이전 상태(SUBMITTED)가 최신 상태(FILLED)보다 늦게 폴링됨
  3. Status regression: FILLED → PARTIALLY_FILLED 역방향 전이 시도

상태 머신:
  NONE → PENDING → SUBMITTED → PARTIALLY_FILLED → FILLED
                              ↘ CANCELLED
                              ↘ FAILED

전이 규칙:
  - 높은 상태에서 낮은 상태로 역행 불가
  - FILLED 이후 CANCEL 도착: FILL_AFTER_CANCEL_ATTEMPT 경고, CANCEL 무시
  - CANCEL 도착 시 2s 버퍼: 이 사이에 FILL이 오면 FILL 우선

상태 우선순위:
  FILLED = 100 > PARTIALLY_FILLED = 70 > CANCELLED = 60 = FAILED = 60
  > SUBMITTED = 30 > PENDING = 10 > NONE = 0
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from src.execution.stream.broker_event_stream import BrokerEvent

_log = logging.getLogger("execution.stream.ordering_guard")

_CANCEL_BUFFER_SEC = 2.0  # CANCEL 이벤트를 이 시간 버퍼링 후 최종 처리

_STATE_PRIORITY: dict[str, int] = {
    "NONE": 0,
    "PENDING": 10,
    "SUBMITTED": 30,
    "PARTIALLY_FILLED": 70,
    "CANCELLED": 60,
    "FAILED": 60,
    "FILLED": 100,
}


def _event_to_state(event_type: str) -> str:
    mapping = {
        "FILL": "FILLED",
        "PARTIAL_FILL": "PARTIALLY_FILLED",
        "CANCEL": "CANCELLED",
        "STATUS_UPDATE": "SUBMITTED",
    }
    return mapping.get(event_type, "SUBMITTED")


@dataclass
class OrderState:
    order_no: str
    current_state: str = "NONE"
    last_updated: float = field(default_factory=time.monotonic)
    # (event, buffered_at) — CANCEL 버퍼
    pending_cancel: Optional[tuple[BrokerEvent, float]] = None


class EventOrderingGuard:
    """상태 머신 기반 이벤트 유효성 검사. Thread-safe.

    사용법:
        guard = EventOrderingGuard(downstream_handler)
        stream.add_handler(guard.on_event)
    """

    def __init__(self, downstream) -> None:
        self._downstream = downstream
        self._lock = threading.Lock()
        self._states: dict[str, OrderState] = {}
        self._rejected_count = 0
        self._cancel_deferred_count = 0
        self._fill_wins_cancel_count = 0

    def on_event(self, event: BrokerEvent) -> None:
        with self._lock:
            state = self._get_or_create(event.order_no)
            result = self._validate(event, state)

        if result == "PASS":
            self._flush_cancel_if_expired(event.order_no)
            self._deliver(event)
        elif result == "BUFFER_CANCEL":
            pass  # 이미 버퍼링됨
        elif result == "REJECT":
            pass  # 로그는 _validate 내부에서

    def tick(self) -> None:
        """주기적으로 호출 — 만료된 CANCEL 버퍼 처리 (폴링 루프에서 1회/초 호출)."""
        with self._lock:
            order_nos = list(self._states.keys())

        for ono in order_nos:
            self._flush_cancel_if_expired(ono)

    def _validate(self, event: BrokerEvent, state: OrderState) -> str:
        new_state = _event_to_state(event.event_type)
        new_priority = _STATE_PRIORITY.get(new_state, 0)
        cur_priority = _STATE_PRIORITY.get(state.current_state, 0)

        # FILLED 후 CANCEL 시도 — CANCEL 무시
        if state.current_state == "FILLED" and new_state == "CANCELLED":
            _log.warning(
                "[GUARD] FILL_AFTER_CANCEL_ATTEMPT order_no=%s — CANCEL 무시",
                event.order_no,
            )
            self._rejected_count += 1
            return "REJECT"

        # CANCEL 이벤트를 버퍼에 2s 보관 (in-flight FILL 대기)
        if new_state == "CANCELLED" and state.current_state not in ("FILLED", "CANCELLED", "FAILED"):
            state.pending_cancel = (event, time.monotonic())
            self._cancel_deferred_count += 1
            _log.debug("[GUARD] CANCEL 버퍼링 order_no=%s", event.order_no)
            return "BUFFER_CANCEL"

        # Stale overwrite 방어: 상태 역행 불가 (단, CANCEL/FAILED는 예외)
        if new_priority < cur_priority and new_state not in ("CANCELLED", "FAILED"):
            _log.warning(
                "[GUARD] 상태 역행 방지 order_no=%s %s→%s (seq=%d)",
                event.order_no, state.current_state, new_state, event.seq,
            )
            self._rejected_count += 1
            return "REJECT"

        # FILL 도착 — 버퍼된 CANCEL 취소
        if new_state in ("FILLED", "PARTIALLY_FILLED") and state.pending_cancel:
            _log.warning(
                "[GUARD] FILL 도착으로 버퍼 CANCEL 폐기 order_no=%s",
                event.order_no,
            )
            state.pending_cancel = None
            self._fill_wins_cancel_count += 1

        state.current_state = new_state
        state.last_updated = time.monotonic()
        return "PASS"

    def _flush_cancel_if_expired(self, order_no: str) -> None:
        with self._lock:
            state = self._states.get(order_no)
            if not state or not state.pending_cancel:
                return
            cancel_event, buffered_at = state.pending_cancel
            elapsed = time.monotonic() - buffered_at
            if elapsed < _CANCEL_BUFFER_SEC:
                return
            # 버퍼 시간 경과 → CANCEL 확정 전달
            state.pending_cancel = None
            state.current_state = "CANCELLED"
            state.last_updated = time.monotonic()

        _log.debug("[GUARD] CANCEL 버퍼 만료 — 전달 order_no=%s", order_no)
        self._deliver(cancel_event)

    def _get_or_create(self, order_no: str) -> OrderState:
        if order_no not in self._states:
            self._states[order_no] = OrderState(order_no=order_no)
        return self._states[order_no]

    def _deliver(self, event: BrokerEvent) -> None:
        try:
            self._downstream(event)
        except Exception as e:
            _log.error("[GUARD] downstream 오류 order_no=%s: %s", event.order_no, e)

    def register_submitted(self, order_no: str) -> None:
        """주문 제출 시 호출 — 상태 초기화."""
        with self._lock:
            self._states[order_no] = OrderState(
                order_no=order_no, current_state="SUBMITTED"
            )

    def get_state(self, order_no: str) -> Optional[str]:
        with self._lock:
            s = self._states.get(order_no)
            return s.current_state if s else None

    def prune_terminal(self, older_than_sec: float = 3600.0) -> int:
        """완료 상태(FILLED/CANCELLED/FAILED) 오래된 항목 제거."""
        cutoff = time.monotonic() - older_than_sec
        terminal = {"FILLED", "CANCELLED", "FAILED"}
        with self._lock:
            stale = [
                ono for ono, s in self._states.items()
                if s.current_state in terminal and s.last_updated < cutoff
            ]
            for ono in stale:
                del self._states[ono]
        return len(stale)

    def stats(self) -> dict:
        with self._lock:
            return {
                "tracked_orders": len(self._states),
                "rejected_count": self._rejected_count,
                "cancel_deferred_count": self._cancel_deferred_count,
                "fill_wins_cancel_count": self._fill_wins_cancel_count,
                "pending_cancel_count": sum(
                    1 for s in self._states.values() if s.pending_cancel
                ),
            }
