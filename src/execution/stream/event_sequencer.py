"""ExecutionEventSequencer — 전역 단조 시퀀스 ID 할당 + 순서 보장.

폴링 기반 스트림에서 이벤트는 일반적으로 순서대로 도착하지만,
재전송(retry)이나 backfill 주입 시 순서가 어긋날 수 있다.
Sequencer는 이를 검출하고 downstream에 순서대로 전달한다.

설계 원칙:
  - seq는 전역 단조 증가 (프로세스 재시작 시 0 리셋 — journal seq_id가 영속 기준)
  - gap timeout: 5초 내 채워지지 않은 gap은 강제 flush
  - buffer 크기: MAX 100 — 초과 시 즉시 flush (압력 방어)
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from src.execution.stream.broker_event_stream import BrokerEvent, EventHandler

_log = logging.getLogger("execution.stream.event_sequencer")

_GAP_TIMEOUT_SEC = 5.0   # gap이 이 시간 이상 지속되면 강제 flush
_MAX_BUFFER = 100         # 버퍼 최대 크기


class ExecutionEventSequencer:
    """이벤트 순서 보장 레이어.

    BrokerEventStream의 handler로 등록해 사용:
        sequencer = ExecutionEventSequencer(downstream_handler)
        stream.add_handler(sequencer.on_event)

    downstream_handler는 항상 seq 오름차순으로 호출된다.
    """

    def __init__(self, downstream: EventHandler) -> None:
        self._downstream = downstream
        self._lock = threading.Lock()
        self._next_expected_seq: int = 1
        # seq → (event, buffered_at_monotonic)
        self._buffer: dict[int, tuple[BrokerEvent, float]] = {}
        self._gap_start_ts: Optional[float] = None
        self._out_of_order_count = 0
        self._forced_flush_count = 0
        self._delivered_count = 0

    def on_event(self, event: BrokerEvent) -> None:
        """BrokerEventStream 핸들러 진입점."""
        with self._lock:
            self._ingest(event)
            self._flush_ready()
            self._check_gap_timeout()

    def _ingest(self, event: BrokerEvent) -> None:
        seq = event.seq
        if seq < self._next_expected_seq:
            _log.debug("[SEQ] 중복/과거 이벤트 무시 seq=%d expected=%d", seq, self._next_expected_seq)
            return
        if seq == self._next_expected_seq:
            self._deliver(event)
            self._next_expected_seq += 1
        else:
            # gap 검출
            if not self._buffer:
                self._gap_start_ts = time.monotonic()
            self._buffer[seq] = (event, time.monotonic())
            self._out_of_order_count += 1
            _log.warning(
                "[SEQ] out-of-order seq=%d expected=%d — 버퍼 대기",
                seq, self._next_expected_seq,
            )

    def _flush_ready(self) -> None:
        """버퍼에서 연속 시퀀스를 꺼내 전달."""
        while self._next_expected_seq in self._buffer:
            event, _ = self._buffer.pop(self._next_expected_seq)
            self._deliver(event)
            self._next_expected_seq += 1

        if not self._buffer:
            self._gap_start_ts = None

        # 버퍼 크기 압력 방어
        if len(self._buffer) >= _MAX_BUFFER:
            self._force_flush()

    def _check_gap_timeout(self) -> None:
        if not self._buffer or self._gap_start_ts is None:
            return
        elapsed = time.monotonic() - self._gap_start_ts
        if elapsed >= _GAP_TIMEOUT_SEC:
            _log.warning(
                "[SEQ] gap timeout %.1fs — 버퍼 강제 flush (%d건)",
                elapsed, len(self._buffer),
            )
            self._force_flush()

    def _force_flush(self) -> None:
        """gap을 무시하고 버퍼를 seq 순서로 강제 전달."""
        for seq in sorted(self._buffer.keys()):
            event, _ = self._buffer.pop(seq)
            self._deliver(event)
            self._forced_flush_count += 1
            # 강제 flush 후 next_expected를 재보정
            self._next_expected_seq = seq + 1
        self._gap_start_ts = None

    def _deliver(self, event: BrokerEvent) -> None:
        self._delivered_count += 1
        try:
            self._downstream(event)
        except Exception as e:
            _log.error("[SEQ] downstream 오류 seq=%d: %s", event.seq, e)

    def flush_pending(self) -> int:
        """외부에서 즉시 force flush 요청 (종료 직전 등). 반환값: flush된 건수."""
        with self._lock:
            count = len(self._buffer)
            if count:
                self._force_flush()
            return count

    def stats(self) -> dict:
        with self._lock:
            return {
                "next_expected_seq": self._next_expected_seq,
                "buffer_size": len(self._buffer),
                "out_of_order_count": self._out_of_order_count,
                "forced_flush_count": self._forced_flush_count,
                "delivered_count": self._delivered_count,
            }
