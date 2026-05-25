"""StreamHealthMonitor — 브로커 이벤트 스트림 상태 모니터링.

모니터링 지표:
  - poll_failure_rate: 최근 N회 폴링 성공률
  - last_event_age_sec: 마지막 이벤트 수신 후 경과 시간
  - reconnect_frequency: 시간당 gap 복구 횟수
  - stale_orders: SUBMITTED 상태로 threshold 이상 대기 중인 주문 수
  - seq_gap_rate: 시퀀스 gap 발생 비율

HealthStatus:
  GREEN  — 모든 지표 정상
  YELLOW — 경고 수준 (운영자 모니터링 권고)
  RED    — 즉각 조치 필요

임계값:
  poll_failure_rate > 20% → YELLOW, > 50% → RED
  last_event_age_sec > 300s (5분) → YELLOW, > 600s (10분) → RED
  reconnect_frequency > 3/h → YELLOW, > 10/h → RED
  stale_orders > 0 (30분 이상) → YELLOW, > 3 → RED
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

_log = logging.getLogger("execution.stream.health_monitor")

_POLL_WINDOW = 50         # 최근 N회 폴링 기록
_STALE_ORDER_SEC = 1800.0  # 30분 이상 SUBMITTED → stale


@dataclass
class HealthStatus:
    status: str            # GREEN | YELLOW | RED
    checked_at: str
    poll_failure_rate: float
    last_event_age_sec: Optional[float]
    reconnect_count_1h: int
    stale_order_count: int
    seq_gap_rate: float
    details: list[str] = field(default_factory=list)

    def is_healthy(self) -> bool:
        return self.status == "GREEN"


class StreamHealthMonitor:
    """스트림 상태 실시간 모니터링. Thread-safe.

    BrokerEventStream과 ReconnectGapRecovery의 hook으로 연결:
        stream.on_poll_success = lambda: monitor.on_poll_result(success=True)
        stream.on_poll_fail    = lambda: monitor.on_poll_result(success=False)
        recovery.on_recovery   = monitor.on_reconnect
        stream.add_handler(lambda e: monitor.on_event(e))
    """

    def __init__(
        self,
        *,
        stale_order_threshold_sec: float = _STALE_ORDER_SEC,
    ) -> None:
        self._stale_threshold = stale_order_threshold_sec
        self._lock = threading.Lock()

        # 폴링 이력 (True=성공, False=실패)
        self._poll_results: deque[bool] = deque(maxlen=_POLL_WINDOW)
        # 마지막 이벤트 수신 시각 (monotonic)
        self._last_event_ts: Optional[float] = None
        # 최근 1시간 reconnect 이벤트 타임스탬프
        self._reconnect_ts: deque[float] = deque()
        # order_no → submitted_at (monotonic) — stale 감지용
        self._submitted_orders: dict[str, float] = {}
        # 시퀀스 gap 통계
        self._seq_total = 0
        self._seq_gap = 0
        self._prev_seq: Optional[int] = None

    # ── 외부 hook ─────────────────────────────────────────────────────────────

    def on_poll_result(self, *, success: bool) -> None:
        with self._lock:
            self._poll_results.append(success)

    def on_event(self, event) -> None:
        now = time.monotonic()
        with self._lock:
            self._last_event_ts = now
            # 시퀀스 연속성 확인
            self._seq_total += 1
            if self._prev_seq is not None and event.seq != self._prev_seq + 1:
                self._seq_gap += 1
                _log.warning(
                    "[HEALTH] seq gap detected: prev=%d current=%d",
                    self._prev_seq, event.seq,
                )
            self._prev_seq = event.seq

    def on_reconnect(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._reconnect_ts.append(now)
            self._prune_reconnect_history(now)

    def register_submitted(self, order_no: str) -> None:
        with self._lock:
            self._submitted_orders[order_no] = time.monotonic()

    def on_order_completed(self, order_no: str) -> None:
        with self._lock:
            self._submitted_orders.pop(order_no, None)

    # ── 상태 평가 ─────────────────────────────────────────────────────────────

    def get_status(self) -> HealthStatus:
        now = time.monotonic()
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._lock:
            poll_failure_rate = self._poll_failure_rate()
            last_age = (now - self._last_event_ts) if self._last_event_ts else None
            self._prune_reconnect_history(now)
            reconnect_1h = len(self._reconnect_ts)
            stale = self._count_stale(now)
            seq_gap_rate = (self._seq_gap / self._seq_total) if self._seq_total else 0.0

        issues: list[str] = []
        level = "GREEN"

        # 폴링 실패율
        if poll_failure_rate > 0.5:
            level = "RED"
            issues.append(f"poll_failure_rate={poll_failure_rate:.0%} (>50%)")
        elif poll_failure_rate > 0.2:
            level = max(level, "YELLOW") if level != "RED" else level
            issues.append(f"poll_failure_rate={poll_failure_rate:.0%} (>20%)")

        # 마지막 이벤트 경과 시간
        if last_age is not None:
            if last_age > 600:
                level = "RED"
                issues.append(f"last_event_age={last_age:.0f}s (>10분)")
            elif last_age > 300:
                if level != "RED":
                    level = "YELLOW"
                issues.append(f"last_event_age={last_age:.0f}s (>5분)")

        # 재연결 빈도
        if reconnect_1h > 10:
            level = "RED"
            issues.append(f"reconnect_1h={reconnect_1h} (>10/h)")
        elif reconnect_1h > 3:
            if level != "RED":
                level = "YELLOW"
            issues.append(f"reconnect_1h={reconnect_1h} (>3/h)")

        # stale 주문
        if stale > 3:
            level = "RED"
            issues.append(f"stale_orders={stale} (>3)")
        elif stale > 0:
            if level != "RED":
                level = "YELLOW"
            issues.append(f"stale_orders={stale}")

        # 시퀀스 gap
        if seq_gap_rate > 0.05:
            if level != "RED":
                level = "YELLOW"
            issues.append(f"seq_gap_rate={seq_gap_rate:.1%}")

        return HealthStatus(
            status=level,
            checked_at=now_iso,
            poll_failure_rate=round(poll_failure_rate, 4),
            last_event_age_sec=round(last_age, 1) if last_age is not None else None,
            reconnect_count_1h=reconnect_1h,
            stale_order_count=stale,
            seq_gap_rate=round(seq_gap_rate, 4),
            details=issues,
        )

    def _poll_failure_rate(self) -> float:
        if not self._poll_results:
            return 0.0
        fail = sum(1 for r in self._poll_results if not r)
        return fail / len(self._poll_results)

    def _count_stale(self, now: float) -> int:
        return sum(
            1 for ts in self._submitted_orders.values()
            if now - ts >= self._stale_threshold
        )

    def _prune_reconnect_history(self, now: float) -> None:
        cutoff = now - 3600.0
        while self._reconnect_ts and self._reconnect_ts[0] < cutoff:
            self._reconnect_ts.popleft()
