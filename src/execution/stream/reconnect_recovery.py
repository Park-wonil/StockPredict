"""ReconnectGapRecovery — 폴링 중단 후 누락 체결 복구.

시나리오:
  1. 네트워크 순단 / KIS API 일시 장애로 폴링 실패 N회
  2. 복구 후 재개할 때 그 사이에 발생한 체결이 last_seen에 없음
  3. 폴링 diff 로직은 "이미 last_seen에 있으면 skip"이므로 복구 시 체결 누락 가능

복구 전략:
  - 마지막 성공 폴링 timestamp 추적
  - 복구 감지: 연속 실패 후 첫 성공 시 gap_duration 계산
  - gap_duration > threshold(30s)이면 당일 전체 체결 재조회
  - last_seen에 없는 체결 → BACKFILL 이벤트로 주입 (is_backfill=True)
  - BACKFILL 이벤트는 deduplicator가 중복 제거하므로 안전

설계 원칙:
  - BrokerEventStream의 hook으로 통합 (외부 설정)
  - last_seen과의 diff는 BrokerEventStream이 이미 보유한 상태를 재사용
  - 복구는 1회만 — 재진입 방지를 위해 _recovering 플래그 사용
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from src.execution.stream.broker_event_stream import BrokerEvent, BrokerEventStream

_log = logging.getLogger("execution.stream.reconnect_recovery")

_GAP_THRESHOLD_SEC = 30.0   # 이 이상 폴링 중단 시 backfill 실행
_RECOVERY_COOLDOWN_SEC = 60.0  # 중복 복구 방지 쿨다운


class ReconnectGapRecovery:
    """폴링 gap 감지 + backfill 체결 복구.

    사용법:
        recovery = ReconnectGapRecovery(broker, stream)
        # BrokerEventStream._poll_once() 성공 후 hook 등록은 subclass 또는 monkey-patch로:
        stream.on_poll_success = recovery.on_poll_success
        stream.on_poll_fail    = recovery.on_poll_fail
    """

    def __init__(
        self,
        broker: Any,
        stream: BrokerEventStream,
        *,
        gap_threshold_sec: float = _GAP_THRESHOLD_SEC,
    ) -> None:
        self._broker = broker
        self._stream = stream
        self._gap_threshold = gap_threshold_sec
        self._lock = threading.Lock()
        self._last_success_ts: Optional[float] = None
        self._consecutive_fail = 0
        self._in_gap = False
        self._recovering = False
        self._last_recovery_ts: float = 0.0
        self._recovery_count = 0

    def on_poll_success(self) -> None:
        """폴링 성공 시 BrokerEventStream에서 호출."""
        now = time.monotonic()
        with self._lock:
            was_in_gap = self._in_gap
            gap_dur = (now - self._last_success_ts) if self._last_success_ts else 0.0
            self._last_success_ts = now
            self._consecutive_fail = 0
            self._in_gap = False

        if was_in_gap and gap_dur >= self._gap_threshold:
            self._trigger_backfill(gap_dur)

    def on_poll_fail(self) -> None:
        """폴링 실패 시 BrokerEventStream에서 호출."""
        with self._lock:
            self._consecutive_fail += 1
            self._in_gap = True

    def _trigger_backfill(self, gap_dur: float) -> None:
        with self._lock:
            if self._recovering:
                return
            cooldown_elapsed = time.monotonic() - self._last_recovery_ts
            if cooldown_elapsed < _RECOVERY_COOLDOWN_SEC:
                _log.info("[RECOVERY] 쿨다운 중 (%.0fs) — backfill 스킵", cooldown_elapsed)
                return
            self._recovering = True

        _log.warning(
            "[RECOVERY] gap 감지 %.1fs — 당일 체결 backfill 시작", gap_dur
        )

        try:
            self._run_backfill()
        except Exception as e:
            _log.error("[RECOVERY] backfill 실패: %s", e)
        finally:
            with self._lock:
                self._recovering = False
                self._last_recovery_ts = time.monotonic()
                self._recovery_count += 1

    def _run_backfill(self) -> None:
        """당일 전체 체결 재조회 → 누락 이벤트 주입."""
        if not hasattr(self._broker, "get_filled_orders"):
            _log.warning("[RECOVERY] broker.get_filled_orders 미구현 — backfill 불가")
            return

        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        orders = self._broker.get_filled_orders(date=today)

        injected = 0
        for o in orders:
            order_no = str(o.get("ODNO") or o.get("odno") or "")
            if not order_no:
                continue

            total_qty = int(o.get("TOT_CCLD_QTY") or 0)
            # stream._last_seen에 이미 있으면 주입 불필요
            last_seen_qty = self._stream._last_seen.get(order_no, 0)
            if total_qty <= last_seen_qty:
                continue

            ticker = str(o.get("PDNO") or o.get("pdno") or "")
            side_cd = str(o.get("SLL_BUY_DVSN_CD") or "2")
            side = "BUY" if side_cd == "2" else "SELL"
            avg_price = float(o.get("AVG_PRVS") or 0)
            req_qty = int(o.get("ORD_QTY") or total_qty)
            event_type = "FILL" if total_qty >= req_qty else "PARTIAL_FILL"

            # seq는 stream의 카운터를 통해 할당 (inject_event는 직접 dispatch)
            with self._stream._lock:
                self._stream._seq_counter += 1
                seq = self._stream._seq_counter

            ev = BrokerEvent(
                event_id=str(uuid.uuid4()),
                seq=seq,
                event_type=event_type,
                order_no=order_no,
                ticker=ticker,
                side=side,
                filled_qty=total_qty,
                avg_fill_price=avg_price,
                raw_payload=dict(o),
                is_backfill=True,
            )
            self._stream._last_seen[order_no] = total_qty
            self._stream.inject_event(ev)
            injected += 1

        _log.warning("[RECOVERY] backfill 완료 — 주입 이벤트 %d건", injected)

    def stats(self) -> dict:
        with self._lock:
            return {
                "in_gap": self._in_gap,
                "consecutive_fail": self._consecutive_fail,
                "recovering": self._recovering,
                "recovery_count": self._recovery_count,
                "last_success_age_sec": (
                    round(time.monotonic() - self._last_success_ts, 1)
                    if self._last_success_ts else None
                ),
            }
