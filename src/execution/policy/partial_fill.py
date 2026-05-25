"""PartialFillTimeoutHandler — 부분체결 타임아웃 감지 및 취소 트리거.

상태: PENDING → PARTIAL → COMPLETED | TIMED_OUT | CANCELLED
취소 판단 기준:
  - 마지막 체결 후 timeout_sec 경과
  - 체결 진행률 < min_completion 이면 즉시 취소 후보 마킹
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

_log = logging.getLogger("execution.policy.partial_fill")

_DEFAULT_TIMEOUT_SEC  = 30.0   # 마지막 체결 후 30초
_DEFAULT_MIN_COMPLETE = 0.10   # 10% 미만이면 즉시 취소 후보
_TERMINAL_TTL_SEC     = 300.0  # TIMED_OUT 기록 5분 보관 후 pruning


@dataclass
class PartialFillState:
    order_id: str
    ticker: str
    requested_qty: int
    side: str
    filled_qty: int = 0
    last_fill_ts: float = field(default_factory=time.monotonic)
    created_ts: float = field(default_factory=time.monotonic)
    status: str = "PENDING"    # PENDING / PARTIAL / COMPLETED / TIMED_OUT / CANCELLED

    @property
    def fill_rate(self) -> float:
        return self.filled_qty / self.requested_qty if self.requested_qty > 0 else 0.0

    @property
    def remaining_qty(self) -> int:
        return max(self.requested_qty - self.filled_qty, 0)


@dataclass(frozen=True)
class TimeoutEvent:
    order_id: str
    ticker: str
    filled_qty: int
    remaining_qty: int
    fill_rate: float
    elapsed_sec: float
    reason: str


class PartialFillTimeoutHandler:
    """부분체결 상태 추적 + 타임아웃 감지. Thread-safe.

    cancel_callback(order_id, remaining_qty) → None 은 호출자가 주입.
    """

    def __init__(
        self,
        *,
        timeout_sec: float = _DEFAULT_TIMEOUT_SEC,
        min_completion: float = _DEFAULT_MIN_COMPLETE,
        cancel_callback: Optional[Callable[[str, int], None]] = None,
    ) -> None:
        self._timeout       = timeout_sec
        self._min_complete  = min_completion
        self._cancel_cb     = cancel_callback
        self._lock          = threading.Lock()
        self._states: dict[str, PartialFillState] = {}
        # terminal_ts: order_id → monotonic ts when TIMED_OUT was set
        # Prevents fill-after-timeout from being silently dropped
        self._terminal_ts: dict[str, float] = {}

    # ── lifecycle ──────────────────────────────────────────────────────────────

    def register(self, order_id: str, ticker: str, requested_qty: int, side: str) -> None:
        with self._lock:
            if order_id in self._states:
                _log.debug("[PF] already registered %s — skipped", order_id)
                return
            self._states[order_id] = PartialFillState(
                order_id=order_id,
                ticker=ticker,
                requested_qty=requested_qty,
                side=side,
            )
        _log.debug("[PF] registered %s qty=%d", order_id, requested_qty)

    def on_fill(self, order_id: str, filled_qty: int) -> None:
        with self._lock:
            # fill-after-timeout guard: order was already TIMED_OUT
            if order_id in self._terminal_ts:
                elapsed = time.monotonic() - self._terminal_ts[order_id]
                _log.warning(
                    "[PF] FILL_AFTER_TIMEOUT order_id=%s qty=%d "
                    "elapsed_since_timeout=%.1fs — fill ignored in PF handler",
                    order_id, filled_qty, elapsed,
                )
                return

            state = self._states.get(order_id)
            if state is None:
                return
            state.filled_qty = filled_qty
            state.last_fill_ts = time.monotonic()
            if state.filled_qty >= state.requested_qty:
                state.status = "COMPLETED"
                self._states.pop(order_id, None)
                _log.debug("[PF] completed %s", order_id)
            else:
                state.status = "PARTIAL"

    def on_cancelled(self, order_id: str) -> None:
        with self._lock:
            state = self._states.pop(order_id, None)
            if state:
                state.status = "CANCELLED"
        _log.debug("[PF] cancelled %s", order_id)

    def on_completed(self, order_id: str) -> None:
        with self._lock:
            self._states.pop(order_id, None)

    # ── 타임아웃 스캔 (주기적으로 호출) ──────────────────────────────────────

    def scan_timeouts(self) -> list[TimeoutEvent]:
        """타임아웃된 partial fill 목록 반환 + cancel_callback 호출."""
        now = time.monotonic()
        events: list[TimeoutEvent] = []

        with self._lock:
            order_ids = list(self._states.keys())

        for oid in order_ids:
            with self._lock:
                state = self._states.get(oid)
                if state is None or state.status == "COMPLETED":
                    continue
                elapsed = now - state.last_fill_ts
                timed_out = elapsed >= self._timeout

            if not timed_out:
                continue

            # 즉시 취소 후보: fill_rate < min_completion
            reason = "TIMEOUT"
            if state.fill_rate < self._min_completion_threshold(state):
                reason = "TIMEOUT_LOW_FILL"

            ev = TimeoutEvent(
                order_id=state.order_id,
                ticker=state.ticker,
                filled_qty=state.filled_qty,
                remaining_qty=state.remaining_qty,
                fill_rate=round(state.fill_rate, 4),
                elapsed_sec=round(elapsed, 1),
                reason=reason,
            )
            events.append(ev)

            with self._lock:
                if oid in self._states:
                    self._states[oid].status = "TIMED_OUT"
                    self._states.pop(oid)
                    self._terminal_ts[oid] = time.monotonic()
            self._prune_terminal()

            _log.warning(
                "[PF] timeout %s ticker=%s filled=%d/%d rate=%.1f%% elapsed=%.1fs",
                oid, state.ticker, state.filled_qty, state.requested_qty,
                state.fill_rate * 100, elapsed,
            )

            if self._cancel_cb:
                try:
                    self._cancel_cb(state.order_id, state.remaining_qty)
                except Exception as e:
                    _log.error("[PF] cancel_callback failed %s: %s", oid, e)

        return events

    def _min_completion_threshold(self, state: PartialFillState) -> float:
        return self._min_complete

    def _prune_terminal(self) -> None:
        now = time.monotonic()
        with self._lock:
            stale = [k for k, ts in self._terminal_ts.items()
                     if now - ts > _TERMINAL_TTL_SEC]
            for k in stale:
                del self._terminal_ts[k]

    def is_terminal(self, order_id: str) -> bool:
        """Return True if order was already TIMED_OUT (fill-after-timeout check)."""
        with self._lock:
            return order_id in self._terminal_ts

    # ── 조회 ──────────────────────────────────────────────────────────────────

    def get_state(self, order_id: str) -> Optional[PartialFillState]:
        with self._lock:
            return self._states.get(order_id)

    def active_count(self) -> int:
        with self._lock:
            return len(self._states)

    def pending_orders(self) -> list[PartialFillState]:
        with self._lock:
            return list(self._states.values())
