"""레이턴시 추적 — 주문 생성부터 체결까지 각 구간 측정."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


@dataclass
class LatencyRecord:
    order_id: str
    created_at_ts: float = field(default_factory=time.monotonic)
    submitted_at_ts: Optional[float] = None
    first_fill_ts: Optional[float] = None
    completed_at_ts: Optional[float] = None

    @property
    def submit_latency_ms(self) -> Optional[float]:
        if self.submitted_at_ts is None:
            return None
        return (self.submitted_at_ts - self.created_at_ts) * 1000

    @property
    def order_to_fill_ms(self) -> Optional[float]:
        """CREATED → FILLED/PARTIALLY_FILLED 첫 체결까지 ms."""
        ts = self.first_fill_ts or self.completed_at_ts
        if ts is None:
            return None
        return (ts - self.created_at_ts) * 1000

    @property
    def total_latency_ms(self) -> Optional[float]:
        if self.completed_at_ts is None:
            return None
        return (self.completed_at_ts - self.created_at_ts) * 1000


class LatencyTracker:
    """order_id별 레이턴시 추적. thread-safe."""

    def __init__(self, max_records: int = 1000) -> None:
        self._records: dict[str, LatencyRecord] = {}
        self._lock = threading.Lock()
        self._max = max_records

    def start(self, order_id: str) -> LatencyRecord:
        rec = LatencyRecord(order_id=order_id)
        with self._lock:
            if len(self._records) >= self._max:
                # 오래된 것부터 제거 (메모리 누수 방지)
                oldest = next(iter(self._records))
                del self._records[oldest]
            self._records[order_id] = rec
        return rec

    def mark_submitted(self, order_id: str) -> None:
        with self._lock:
            rec = self._records.get(order_id)
        if rec:
            rec.submitted_at_ts = time.monotonic()

    def mark_first_fill(self, order_id: str) -> None:
        with self._lock:
            rec = self._records.get(order_id)
        if rec and rec.first_fill_ts is None:
            rec.first_fill_ts = time.monotonic()

    def mark_completed(self, order_id: str) -> Optional[LatencyRecord]:
        with self._lock:
            rec = self._records.get(order_id)
        if rec and rec.completed_at_ts is None:
            rec.completed_at_ts = time.monotonic()
        return rec

    def pop(self, order_id: str) -> Optional[LatencyRecord]:
        with self._lock:
            return self._records.pop(order_id, None)

    def get(self, order_id: str) -> Optional[LatencyRecord]:
        with self._lock:
            return self._records.get(order_id)
