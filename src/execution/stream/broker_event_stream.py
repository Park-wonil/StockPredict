"""KIS broker를 폴링 기반 이벤트 스트림으로 추상화.

KIS WebSocket은 시세 데이터만 제공(H0STCNT0/H0STASP0).
체결 확인은 REST API(TTTC0081R) 폴링으로만 가능.
이 모듈은 REST 폴링을 단조 시퀀스 ID 기반 이벤트 스트림으로 변환한다.

사용법:
    stream = BrokerEventStream(broker)
    stream.add_handler(my_fill_handler)
    stream.start()
    ...
    stream.stop()
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

_log = logging.getLogger("execution.stream.broker_event_stream")

_POLL_INTERVAL_SEC = 1.5   # 장중 폴링 주기 (KIS rate limit: 0.12s/req 고려)
_POLL_IDLE_SEC = 10.0      # 비장중 폴링 주기
_MAX_CONSECUTIVE_FAIL = 5  # 연속 폴링 실패 임계값


@dataclass(frozen=True)
class BrokerEvent:
    """정규화된 브로커 체결 이벤트."""
    event_id: str          # UUID
    seq: int               # 전역 단조 증가 시퀀스 ID
    event_type: str        # FILL | PARTIAL_FILL | CANCEL | STATUS_UPDATE
    order_no: str
    ticker: str
    side: str              # BUY | SELL
    filled_qty: int
    avg_fill_price: float
    raw_payload: dict = field(default_factory=dict, hash=False, compare=False)
    polled_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    is_backfill: bool = False  # ReconnectGapRecovery가 주입한 보충 이벤트


EventHandler = Callable[[BrokerEvent], None]


class BrokerEventStream:
    """REST 폴링 → 정규화 이벤트 스트림 변환기.

    polling diff model: 이전 폴링 결과와 비교해 신규/증분 체결만 emit.
    thread-safe: 핸들러 등록·제거는 언제든 안전.
    """

    def __init__(
        self,
        broker: Any,
        *,
        poll_interval_sec: float = _POLL_INTERVAL_SEC,
        poll_idle_sec: float = _POLL_IDLE_SEC,
    ) -> None:
        self._broker = broker
        self._poll_interval = poll_interval_sec
        self._poll_idle = poll_idle_sec
        self._handlers: list[EventHandler] = []
        self._lock = threading.Lock()
        self._seq_counter = 0
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # order_no → 마지막으로 확인한 체결 수량 (신규 체결 diff용)
        self._last_seen: dict[str, int] = {}
        self._consecutive_fail = 0
        self._last_poll_at: float = 0.0
        self._poll_success_count = 0
        self._poll_fail_count = 0

    # ── 핸들러 등록 ────────────────────────────────────────────────────────────

    def add_handler(self, handler: EventHandler) -> None:
        with self._lock:
            self._handlers.append(handler)

    def remove_handler(self, handler: EventHandler) -> None:
        with self._lock:
            self._handlers = [h for h in self._handlers if h is not handler]

    # ── 스트림 제어 ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="broker-event-stream",
            daemon=True,
        )
        self._thread.start()
        _log.info("[STREAM] BrokerEventStream started (interval=%.1fs)", self._poll_interval)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        _log.info("[STREAM] BrokerEventStream stopped")

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ── 핵심 폴링 루프 ────────────────────────────────────────────────────────

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            t0 = time.monotonic()
            try:
                self._poll_once()
                self._consecutive_fail = 0
                self._poll_success_count += 1
            except Exception as e:
                self._consecutive_fail += 1
                self._poll_fail_count += 1
                _log.error(
                    "[STREAM] 폴링 실패 (연속 %d회): %s",
                    self._consecutive_fail, e,
                )
                if self._consecutive_fail >= _MAX_CONSECUTIVE_FAIL:
                    _log.critical(
                        "[STREAM] 연속 폴링 실패 %d회 — StreamHealthMonitor 경보",
                        self._consecutive_fail,
                    )

            elapsed = time.monotonic() - t0
            wait = max(0.0, self._poll_interval - elapsed)
            self._stop_event.wait(timeout=wait)

    def _poll_once(self) -> None:
        """오늘 체결 목록을 폴링하고 신규 이벤트를 emit."""
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        self._last_poll_at = time.monotonic()

        if not hasattr(self._broker, "get_filled_orders"):
            return

        orders = self._broker.get_filled_orders(date=today)

        for o in orders:
            order_no = str(o.get("ODNO") or o.get("odno") or "")
            if not order_no:
                continue

            total_qty = int(o.get("TOT_CCLD_QTY") or 0)
            prev_qty = self._last_seen.get(order_no, 0)
            if total_qty <= prev_qty:
                continue  # 변화 없음

            ticker = str(o.get("PDNO") or o.get("pdno") or "")
            side_cd = str(o.get("SLL_BUY_DVSN_CD") or "2")
            side = "BUY" if side_cd == "2" else "SELL"
            avg_price = float(o.get("AVG_PRVS") or 0)
            req_qty = int(o.get("ORD_QTY") or total_qty)
            event_type = "FILL" if total_qty >= req_qty else "PARTIAL_FILL"

            ev = self._make_event(
                event_type=event_type,
                order_no=order_no,
                ticker=ticker,
                side=side,
                filled_qty=total_qty,
                avg_fill_price=avg_price,
                raw_payload=dict(o),
            )
            self._last_seen[order_no] = total_qty
            self._dispatch(ev)

    def _make_event(self, **kwargs) -> BrokerEvent:
        with self._lock:
            self._seq_counter += 1
            seq = self._seq_counter
        return BrokerEvent(
            event_id=str(uuid.uuid4()),
            seq=seq,
            **kwargs,
        )

    def _dispatch(self, event: BrokerEvent) -> None:
        with self._lock:
            handlers = list(self._handlers)
        for h in handlers:
            try:
                h(event)
            except Exception as e:
                _log.error(
                    "[STREAM] 핸들러 오류 %s: %s",
                    getattr(h, "__name__", repr(h)), e,
                )

    def inject_event(self, event: BrokerEvent) -> None:
        """외부(ReconnectGapRecovery 등)에서 이벤트를 직접 주입."""
        self._dispatch(event)

    def reset_seen(self) -> None:
        """장 재시작 또는 날짜 변경 시 호출 — last_seen 초기화."""
        with self._lock:
            self._last_seen.clear()
        _log.info("[STREAM] last_seen reset")

    def stats(self) -> dict:
        return {
            "is_running": self.is_running,
            "seq_counter": self._seq_counter,
            "consecutive_fail": self._consecutive_fail,
            "poll_success": self._poll_success_count,
            "poll_fail": self._poll_fail_count,
            "last_poll_age_sec": (
                round(time.monotonic() - self._last_poll_at, 1)
                if self._last_poll_at else None
            ),
            "tracked_orders": len(self._last_seen),
        }
