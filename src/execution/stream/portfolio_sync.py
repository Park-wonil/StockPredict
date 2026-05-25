"""RealTimePortfolioSync — 브로커 체결 이벤트 → ExposureTracker 실시간 동기화.

Phase 5의 ExposureTracker는 주문 등록(register_pending)과 완료(on_order_filled/cancelled)를
ExecutionEngine이 수동 호출한다. 실시간 브로커 이벤트 스트림이 추가된 이후에는
이 레이어가 체결 이벤트를 받아 ExposureTracker를 즉시 갱신한다.

책임:
  - BrokerEvent(FILL) → exposure_tracker.on_order_filled()
  - BrokerEvent(PARTIAL_FILL) → 부분 체결 진행 상태 추적 (완전 체결 시에만 release)
  - BrokerEvent(CANCEL) → exposure_tracker.on_order_cancelled()
  - order_id 매핑: order_no → order_id 역방향 조회 (register 시 저장)

설계:
  - ExposureTracker는 order_id 기준이지만 BrokerEvent는 order_no 기준
  - register_mapping(order_no, order_id) 으로 매핑 유지
  - 매핑 없는 이벤트: 경고 로그 + 스킵 (외부 주문 또는 재시작 후 복구 중)
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

from src.execution.stream.broker_event_stream import BrokerEvent

_log = logging.getLogger("execution.stream.portfolio_sync")

_MAPPING_TTL_SEC = 86400.0  # 24h — 당일 주문 매핑 보관


class RealTimePortfolioSync:
    """BrokerEvent → ExposureTracker 실시간 동기화. Thread-safe.

    사용법:
        sync = RealTimePortfolioSync(exposure_tracker)
        # 주문 제출 후:
        sync.register_mapping(order_no, order_id)
        # 스트림 핸들러로 등록:
        stream.add_handler(sync.on_broker_event)
    """

    def __init__(self, exposure_tracker: Any) -> None:
        self._tracker = exposure_tracker
        self._lock = threading.Lock()
        # order_no → (order_id, registered_at_monotonic)
        self._mapping: dict[str, tuple[str, float]] = {}
        self._fill_count = 0
        self._partial_fill_count = 0
        self._cancel_count = 0
        self._unmapped_count = 0
        # order_no → 현재까지 처리된 filled_qty (partial fill 누적용)
        self._partial_state: dict[str, int] = {}

    def register_mapping(self, order_no: str, order_id: str) -> None:
        """주문 제출 시 order_no ↔ order_id 매핑 등록."""
        with self._lock:
            self._mapping[order_no] = (order_id, time.monotonic())

    def on_broker_event(self, event: BrokerEvent) -> None:
        """BrokerEventStream 핸들러 진입점."""
        with self._lock:
            mapping = self._mapping.get(event.order_no)

        if mapping is None:
            self._unmapped_count += 1
            _log.debug(
                "[SYNC] 매핑 없는 order_no=%s event_type=%s — 스킵",
                event.order_no, event.event_type,
            )
            return

        order_id, _ = mapping

        if event.event_type == "FILL":
            self._handle_fill(event, order_id)
        elif event.event_type == "PARTIAL_FILL":
            self._handle_partial_fill(event, order_id)
        elif event.event_type == "CANCEL":
            self._handle_cancel(event, order_id)

    def _handle_fill(self, event: BrokerEvent, order_id: str) -> None:
        try:
            if hasattr(self._tracker, "on_order_filled"):
                self._tracker.on_order_filled(order_id)
            self._fill_count += 1
            with self._lock:
                self._partial_state.pop(event.order_no, None)
            _log.debug(
                "[SYNC] FILL order_no=%s order_id=%s ticker=%s",
                event.order_no, order_id, event.ticker,
            )
        except Exception as e:
            _log.error("[SYNC] on_order_filled 실패 order_id=%s: %s", order_id, e)

    def _handle_partial_fill(self, event: BrokerEvent, order_id: str) -> None:
        with self._lock:
            prev_qty = self._partial_state.get(event.order_no, 0)

        if event.filled_qty <= prev_qty:
            return  # 이미 처리한 누적 수량

        try:
            # ExposureTracker는 pending 노출을 완전 체결 때만 해제
            # 부분 체결 시에는 추적만 하고 exposure는 유지
            if hasattr(self._tracker, "on_partial_fill"):
                self._tracker.on_partial_fill(order_id, event.filled_qty)
            self._partial_fill_count += 1
            with self._lock:
                self._partial_state[event.order_no] = event.filled_qty
            _log.debug(
                "[SYNC] PARTIAL_FILL order_no=%s filled=%d",
                event.order_no, event.filled_qty,
            )
        except Exception as e:
            _log.error("[SYNC] on_partial_fill 실패 order_id=%s: %s", order_id, e)

    def _handle_cancel(self, event: BrokerEvent, order_id: str) -> None:
        try:
            if hasattr(self._tracker, "on_order_cancelled"):
                self._tracker.on_order_cancelled(order_id)
            self._cancel_count += 1
            with self._lock:
                self._partial_state.pop(event.order_no, None)
            _log.debug(
                "[SYNC] CANCEL order_no=%s order_id=%s",
                event.order_no, order_id,
            )
        except Exception as e:
            _log.error("[SYNC] on_order_cancelled 실패 order_id=%s: %s", order_id, e)

    def prune_mapping(self, older_than_sec: float = _MAPPING_TTL_SEC) -> int:
        """오래된 매핑 제거 (메모리 관리). 반환값: 제거 건수."""
        cutoff = time.monotonic() - older_than_sec
        with self._lock:
            stale = [ono for ono, (_, ts) in self._mapping.items() if ts < cutoff]
            for ono in stale:
                del self._mapping[ono]
                self._partial_state.pop(ono, None)
        return len(stale)

    def stats(self) -> dict:
        with self._lock:
            return {
                "mapped_orders": len(self._mapping),
                "partial_tracking": len(self._partial_state),
                "fill_count": self._fill_count,
                "partial_fill_count": self._partial_fill_count,
                "cancel_count": self._cancel_count,
                "unmapped_count": self._unmapped_count,
            }
