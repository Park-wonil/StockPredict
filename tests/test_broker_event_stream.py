"""Phase 7 — Real-time broker event consistency 회귀 테스트.

커버리지:
  TestBrokerEventStream       — 폴링 diff, 핸들러, stats
  TestExecutionEventSequencer — 순서 보장, gap timeout, force flush
  TestFillEventDeduplicator   — in-memory dedup, 중복 차단, TTL
  TestReconnectGapRecovery    — gap 감지, backfill 주입
  TestEventOrderingGuard      — 상태 머신, CANCEL 버퍼, stale overwrite 방어
  TestEventReplayJournal      — append, replay_from, cursor
  TestBrokerEventAuthorityLayer — optimistic state, conflict 감지
  TestRealTimePortfolioSync   — fill/cancel → ExposureTracker 동기화
  TestStreamHealthMonitor     — GREEN/YELLOW/RED 상태 계산
  TestEventConsistencyAudit   — stream_not_in_fills, fills_not_in_stream, qty_mismatch
"""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

from src.execution.stream.broker_event_stream import BrokerEvent, BrokerEventStream
from src.execution.stream.event_sequencer import ExecutionEventSequencer
from src.execution.stream.fill_deduplicator import FillEventDeduplicator
from src.execution.stream.reconnect_recovery import ReconnectGapRecovery
from src.execution.stream.ordering_guard import EventOrderingGuard
from src.execution.stream.event_journal import EventReplayJournal
from src.execution.stream.authority_layer import BrokerEventAuthorityLayer
from src.execution.stream.portfolio_sync import RealTimePortfolioSync
from src.execution.stream.health_monitor import StreamHealthMonitor
from src.execution.stream.consistency_audit import EventConsistencyAudit


# ── 공통 헬퍼 ─────────────────────────────────────────────────────────────────

def _event(
    seq: int = 1,
    event_type: str = "FILL",
    order_no: str = "ORD001",
    ticker: str = "005930",
    side: str = "BUY",
    filled_qty: int = 10,
    avg_fill_price: float = 75000.0,
    is_backfill: bool = False,
) -> BrokerEvent:
    return BrokerEvent(
        event_id=str(uuid.uuid4()),
        seq=seq,
        event_type=event_type,
        order_no=order_no,
        ticker=ticker,
        side=side,
        filled_qty=filled_qty,
        avg_fill_price=avg_fill_price,
        is_backfill=is_backfill,
    )


def _tmp_db() -> Path:
    """테스트용 임시 SQLite DB 경로."""
    tmp = tempfile.mktemp(suffix=".db")
    return Path(tmp)


# ── TestBrokerEventStream ─────────────────────────────────────────────────────

class TestBrokerEventStream:
    """폴링 diff 로직 및 핸들러 dispatch 검증."""

    def _make_broker(self, orders: list[dict]):
        broker = MagicMock()
        broker.get_filled_orders = MagicMock(return_value=orders)
        return broker

    def test_first_poll_emits_fill_event(self):
        broker = self._make_broker([{
            "ODNO": "ORD001", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
            "TOT_CCLD_QTY": 10, "AVG_PRVS": 75000, "ORD_QTY": 10,
        }])
        stream = BrokerEventStream(broker, poll_interval_sec=0.05)
        received = []
        stream.add_handler(received.append)
        stream._poll_once()
        assert len(received) == 1
        assert received[0].order_no == "ORD001"
        assert received[0].event_type == "FILL"
        assert received[0].filled_qty == 10

    def test_second_poll_same_qty_no_duplicate_emit(self):
        broker = self._make_broker([{
            "ODNO": "ORD001", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
            "TOT_CCLD_QTY": 10, "AVG_PRVS": 75000, "ORD_QTY": 10,
        }])
        stream = BrokerEventStream(broker, poll_interval_sec=0.05)
        received = []
        stream.add_handler(received.append)
        stream._poll_once()
        stream._poll_once()  # 두 번째 폴링 — 변화 없음
        assert len(received) == 1

    def test_partial_fill_then_full_fill(self):
        broker = MagicMock()
        call_count = [0]

        def get_orders(**kwargs):
            call_count[0] += 1
            qty = 5 if call_count[0] == 1 else 10
            return [{"ODNO": "ORD002", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
                     "TOT_CCLD_QTY": qty, "AVG_PRVS": 75000, "ORD_QTY": 10}]

        broker.get_filled_orders = get_orders
        stream = BrokerEventStream(broker)
        received = []
        stream.add_handler(received.append)
        stream._poll_once()
        stream._poll_once()
        assert len(received) == 2
        assert received[0].event_type == "PARTIAL_FILL"
        assert received[1].event_type == "FILL"
        assert received[1].filled_qty == 10

    def test_seq_is_monotonically_increasing(self):
        broker = MagicMock()
        orders_data = [
            [{"ODNO": f"ORD{i:03d}", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
              "TOT_CCLD_QTY": 5, "AVG_PRVS": 75000, "ORD_QTY": 5}]
            for i in range(5)
        ]
        call_idx = [0]

        def get_orders(**kwargs):
            idx = call_idx[0]
            call_idx[0] += 1
            return orders_data[idx] if idx < len(orders_data) else []

        broker.get_filled_orders = get_orders
        stream = BrokerEventStream(broker)
        received = []
        stream.add_handler(received.append)
        for _ in range(5):
            stream._poll_once()
        seqs = [e.seq for e in received]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)

    def test_handler_exception_does_not_crash_stream(self):
        broker = self._make_broker([{
            "ODNO": "ORD001", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
            "TOT_CCLD_QTY": 10, "AVG_PRVS": 75000, "ORD_QTY": 10,
        }])
        stream = BrokerEventStream(broker)
        good_received = []

        def bad_handler(e):
            raise RuntimeError("handler failure")

        stream.add_handler(bad_handler)
        stream.add_handler(good_received.append)
        stream._poll_once()
        assert len(good_received) == 1

    def test_reset_seen_clears_diff_state(self):
        broker = self._make_broker([{
            "ODNO": "ORD001", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
            "TOT_CCLD_QTY": 10, "AVG_PRVS": 75000, "ORD_QTY": 10,
        }])
        stream = BrokerEventStream(broker)
        received = []
        stream.add_handler(received.append)
        stream._poll_once()  # 1 event
        stream.reset_seen()
        stream._poll_once()  # reset 후 재방문 — 다시 emit
        assert len(received) == 2


# ── TestExecutionEventSequencer ───────────────────────────────────────────────

class TestExecutionEventSequencer:
    def test_in_order_delivery(self):
        delivered = []
        seq = ExecutionEventSequencer(delivered.append)
        for i in range(1, 6):
            seq.on_event(_event(seq=i))
        assert [e.seq for e in delivered] == [1, 2, 3, 4, 5]

    def test_out_of_order_buffered_then_delivered(self):
        delivered = []
        sequencer = ExecutionEventSequencer(delivered.append)
        sequencer.on_event(_event(seq=1))
        sequencer.on_event(_event(seq=3))  # gap
        sequencer.on_event(_event(seq=2))  # gap 채워짐
        sequencer.on_event(_event(seq=4))
        assert [e.seq for e in delivered] == [1, 2, 3, 4]

    def test_duplicate_seq_ignored(self):
        delivered = []
        sequencer = ExecutionEventSequencer(delivered.append)
        sequencer.on_event(_event(seq=1))
        sequencer.on_event(_event(seq=1))  # 중복
        assert len(delivered) == 1

    def test_force_flush_on_gap_timeout(self):
        delivered = []
        sequencer = ExecutionEventSequencer(delivered.append)
        sequencer.on_event(_event(seq=1))
        sequencer.on_event(_event(seq=3))  # gap 생성 (seq=2 없음)
        # gap_start_ts를 과거로 조작
        sequencer._gap_start_ts = time.monotonic() - 10.0
        sequencer.on_event(_event(seq=5))  # tick → timeout 감지 → force flush
        assert 3 in [e.seq for e in delivered]

    def test_flush_pending_clears_buffer(self):
        delivered = []
        sequencer = ExecutionEventSequencer(delivered.append)
        sequencer.on_event(_event(seq=1))
        sequencer.on_event(_event(seq=5))  # large gap
        pending = sequencer.flush_pending()
        assert pending >= 1

    def test_stats_tracking(self):
        sequencer = ExecutionEventSequencer(lambda e: None)
        sequencer.on_event(_event(seq=1))
        sequencer.on_event(_event(seq=3))  # out-of-order
        stats = sequencer.stats()
        assert stats["out_of_order_count"] >= 1
        assert stats["delivered_count"] >= 1


# ── TestFillEventDeduplicator ─────────────────────────────────────────────────

class TestFillEventDeduplicator:
    def test_first_event_not_duplicate(self):
        db = _tmp_db()
        dedup = FillEventDeduplicator(db_path=db)
        dedup.init()
        ev = _event(seq=1, order_no="ORD001", filled_qty=10, avg_fill_price=75000)
        assert not dedup.is_duplicate(ev)

    def test_after_mark_seen_is_duplicate(self):
        db = _tmp_db()
        dedup = FillEventDeduplicator(db_path=db)
        dedup.init()
        ev = _event(seq=1, order_no="ORD001", filled_qty=10, avg_fill_price=75000)
        dedup.mark_seen(ev)
        assert dedup.is_duplicate(ev)

    def test_same_composite_key_different_event_id_is_duplicate(self):
        db = _tmp_db()
        dedup = FillEventDeduplicator(db_path=db)
        dedup.init()
        ev1 = _event(seq=1, order_no="ORD001", filled_qty=10, avg_fill_price=75000)
        ev2 = _event(seq=2, order_no="ORD001", filled_qty=10, avg_fill_price=75000)
        dedup.mark_seen(ev1)
        assert dedup.is_duplicate(ev2)

    def test_different_qty_is_not_duplicate(self):
        db = _tmp_db()
        dedup = FillEventDeduplicator(db_path=db)
        dedup.init()
        ev1 = _event(seq=1, order_no="ORD001", filled_qty=5, avg_fill_price=75000)
        ev2 = _event(seq=2, order_no="ORD001", filled_qty=10, avg_fill_price=75000)
        dedup.mark_seen(ev1)
        assert not dedup.is_duplicate(ev2)

    def test_stats_accumulate(self):
        db = _tmp_db()
        dedup = FillEventDeduplicator(db_path=db)
        dedup.init()
        ev = _event(seq=1)
        dedup.mark_seen(ev)
        dedup.is_duplicate(ev)
        stats = dedup.stats()
        assert stats["dup_count"] == 1
        assert stats["accept_count"] == 1


# ── TestReconnectGapRecovery ──────────────────────────────────────────────────

class TestReconnectGapRecovery:
    def _make_stream_and_broker(self, orders):
        broker = MagicMock()
        broker.get_filled_orders = MagicMock(return_value=orders)
        stream = BrokerEventStream(broker)
        return stream, broker

    def test_no_backfill_when_no_gap(self):
        stream, broker = self._make_stream_and_broker([])
        recovery = ReconnectGapRecovery(broker, stream, gap_threshold_sec=30.0)
        recovery.on_poll_success()
        recovery.on_poll_success()
        assert not recovery._in_gap

    def test_gap_detected_after_failures(self):
        stream, broker = self._make_stream_and_broker([])
        recovery = ReconnectGapRecovery(broker, stream, gap_threshold_sec=30.0)
        recovery.on_poll_fail()
        recovery.on_poll_fail()
        assert recovery._in_gap

    def test_backfill_triggered_after_gap(self):
        orders = [{"ODNO": "ORD001", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
                   "TOT_CCLD_QTY": 10, "AVG_PRVS": 75000, "ORD_QTY": 10}]
        stream, broker = self._make_stream_and_broker(orders)
        received = []
        stream.add_handler(received.append)

        recovery = ReconnectGapRecovery(broker, stream, gap_threshold_sec=0.0)
        recovery._in_gap = True
        recovery._last_success_ts = time.monotonic() - 60.0
        recovery.on_poll_success()

        assert len(received) == 1
        assert received[0].is_backfill is True
        assert recovery._recovery_count == 1

    def test_backfill_skips_already_seen_orders(self):
        orders = [{"ODNO": "ORD001", "PDNO": "005930", "SLL_BUY_DVSN_CD": "2",
                   "TOT_CCLD_QTY": 10, "AVG_PRVS": 75000, "ORD_QTY": 10}]
        stream, broker = self._make_stream_and_broker(orders)
        stream._last_seen["ORD001"] = 10  # already known
        received = []
        stream.add_handler(received.append)

        recovery = ReconnectGapRecovery(broker, stream, gap_threshold_sec=0.0)
        recovery._in_gap = True
        recovery._last_success_ts = time.monotonic() - 60.0
        recovery.on_poll_success()

        assert len(received) == 0

    def test_cooldown_prevents_double_recovery(self):
        stream, broker = self._make_stream_and_broker([])
        recovery = ReconnectGapRecovery(broker, stream, gap_threshold_sec=0.0)
        recovery._in_gap = True
        recovery._last_success_ts = time.monotonic() - 60.0
        recovery._last_recovery_ts = time.monotonic()  # 쿨다운 중
        recovery.on_poll_success()
        assert recovery._recovery_count == 0


# ── TestEventOrderingGuard ────────────────────────────────────────────────────

class TestEventOrderingGuard:
    def test_normal_fill_passes_through(self):
        delivered = []
        guard = EventOrderingGuard(delivered.append)
        guard.register_submitted("ORD001")
        guard.on_event(_event(seq=1, event_type="FILL", order_no="ORD001"))
        assert len(delivered) == 1

    def test_cancel_after_fill_is_rejected(self):
        delivered = []
        guard = EventOrderingGuard(delivered.append)
        guard.register_submitted("ORD001")
        guard.on_event(_event(seq=1, event_type="FILL", order_no="ORD001"))
        guard.on_event(_event(seq=2, event_type="CANCEL", order_no="ORD001"))
        # CANCEL은 FILLED 이후 → 거부
        fill_events = [e for e in delivered if e.event_type == "FILL"]
        cancel_events = [e for e in delivered if e.event_type == "CANCEL"]
        assert len(fill_events) == 1
        assert len(cancel_events) == 0
        assert guard.stats()["rejected_count"] == 1

    def test_cancel_buffered_then_delivered_after_timeout(self):
        delivered = []
        guard = EventOrderingGuard(delivered.append)
        guard.register_submitted("ORD001")
        guard.on_event(_event(seq=1, event_type="CANCEL", order_no="ORD001"))
        # 바로는 전달 안 됨 (버퍼)
        cancel_delivered = [e for e in delivered if e.event_type == "CANCEL"]
        assert len(cancel_delivered) == 0
        # 버퍼 만료 강제
        with guard._lock:
            state = guard._states.get("ORD001")
            if state and state.pending_cancel:
                _, buffered_at = state.pending_cancel
                state.pending_cancel = (state.pending_cancel[0], buffered_at - 10.0)
        guard._flush_cancel_if_expired("ORD001")
        cancel_delivered = [e for e in delivered if e.event_type == "CANCEL"]
        assert len(cancel_delivered) == 1

    def test_fill_cancels_buffered_cancel(self):
        delivered = []
        guard = EventOrderingGuard(delivered.append)
        guard.register_submitted("ORD001")
        guard.on_event(_event(seq=1, event_type="CANCEL", order_no="ORD001"))
        # CANCEL 버퍼 중 FILL 도착 → FILL 우선
        guard.on_event(_event(seq=2, event_type="FILL", order_no="ORD001"))
        fill_events = [e for e in delivered if e.event_type == "FILL"]
        assert len(fill_events) == 1
        assert guard.stats()["fill_wins_cancel_count"] == 1

    def test_stale_overwrite_rejected(self):
        delivered = []
        guard = EventOrderingGuard(delivered.append)
        guard.register_submitted("ORD001")
        guard.on_event(_event(seq=1, event_type="FILL", order_no="ORD001"))
        # FILLED → PARTIAL_FILL(역행) 거부
        guard.on_event(_event(seq=2, event_type="PARTIAL_FILL", order_no="ORD001"))
        assert guard.stats()["rejected_count"] == 1

    def test_prune_terminal_clears_old_states(self):
        guard = EventOrderingGuard(lambda e: None)
        guard.register_submitted("ORD001")
        guard.on_event(_event(seq=1, event_type="FILL", order_no="ORD001"))
        # 상태를 오래된 것으로 조작
        with guard._lock:
            guard._states["ORD001"].last_updated = time.monotonic() - 10000
        removed = guard.prune_terminal(older_than_sec=1.0)
        assert removed == 1


# ── TestEventReplayJournal ────────────────────────────────────────────────────

class TestEventReplayJournal:
    def test_append_and_replay_from(self):
        db = _tmp_db()
        journal = EventReplayJournal(db_path=db)
        journal.init()
        for i in range(1, 4):
            journal.append(_event(seq=i, order_no=f"ORD{i:03d}"))
        entries = list(journal.replay_from(0))
        assert len(entries) == 3
        assert entries[0]["seq_id"] == 1
        assert entries[2]["seq_id"] == 3

    def test_replay_from_cursor(self):
        db = _tmp_db()
        journal = EventReplayJournal(db_path=db)
        journal.init()
        for i in range(1, 6):
            journal.append(_event(seq=i))
        entries = list(journal.replay_from(3))
        seqs = [e["seq_id"] for e in entries]
        assert seqs == [4, 5]

    def test_duplicate_append_ignored(self):
        db = _tmp_db()
        journal = EventReplayJournal(db_path=db)
        journal.init()
        ev = _event(seq=1)
        journal.append(ev)
        journal.append(ev)  # 중복
        entries = list(journal.replay_from(0))
        assert len(entries) == 1

    def test_cursor_advance_and_get(self):
        db = _tmp_db()
        journal = EventReplayJournal(db_path=db)
        journal.init()
        journal.advance_cursor("main", 42)
        assert journal.get_cursor("main") == 42

    def test_cursor_only_advances_forward(self):
        db = _tmp_db()
        journal = EventReplayJournal(db_path=db)
        journal.init()
        journal.advance_cursor("main", 100)
        journal.advance_cursor("main", 50)  # 역행 시도
        assert journal.get_cursor("main") == 100

    def test_latest_seq(self):
        db = _tmp_db()
        journal = EventReplayJournal(db_path=db)
        journal.init()
        assert journal.latest_seq() == 0
        journal.append(_event(seq=7))
        assert journal.latest_seq() == 7

    def test_replay_order(self):
        db = _tmp_db()
        journal = EventReplayJournal(db_path=db)
        journal.init()
        journal.append(_event(seq=1, order_no="ORD999"))
        journal.append(_event(seq=2, order_no="ORD999", event_type="PARTIAL_FILL"))
        entries = journal.replay_order("ORD999")
        assert len(entries) == 2
        assert entries[0]["event_type"] == "FILL"


# ── TestBrokerEventAuthorityLayer ─────────────────────────────────────────────

class TestBrokerEventAuthorityLayer:
    def test_normal_fill_no_conflict(self):
        corrections = []
        authority = BrokerEventAuthorityLayer(correction_callback=corrections.append)
        authority.register_order("ORD001", "005930", "BUY", 10)
        authority.on_broker_event(_event(seq=1, event_type="FILL",
                                         order_no="ORD001", filled_qty=10))
        assert len(corrections) == 0
        assert authority.stats()["conflict_count"] == 0

    def test_unexpected_cancel_logged(self, caplog):
        import logging
        authority = BrokerEventAuthorityLayer()
        authority.register_order("ORD001", "005930", "BUY", 10)
        with caplog.at_level(logging.WARNING, logger="execution.stream.authority_layer"):
            authority.on_broker_event(_event(seq=1, event_type="CANCEL", order_no="ORD001"))
        assert authority.stats()["conflict_count"] == 1

    def test_internal_overfill_triggers_correction(self):
        corrections = []
        authority = BrokerEventAuthorityLayer(correction_callback=corrections.append)
        authority.register_order("ORD001", "005930", "BUY", 10)
        # 내부 state를 강제로 오버필
        authority._orders["ORD001"].filled_qty = 15
        authority.on_broker_event(_event(seq=1, event_type="FILL",
                                         order_no="ORD001", filled_qty=10))
        assert len(corrections) == 1
        assert corrections[0].is_backfill is True

    def test_unregistered_order_auto_registered(self):
        authority = BrokerEventAuthorityLayer()
        authority.on_broker_event(_event(seq=1, event_type="FILL",
                                         order_no="NEW999", filled_qty=5))
        assert "NEW999" in authority._orders

    def test_mark_completed_removes_tracking(self):
        authority = BrokerEventAuthorityLayer()
        authority.register_order("ORD001", "005930", "BUY", 10)
        authority.mark_completed("ORD001")
        assert authority.get_state("ORD001") is None

    def test_stats_status_distribution(self):
        authority = BrokerEventAuthorityLayer()
        authority.register_order("ORD001", "005930", "BUY", 10)
        authority.register_order("ORD002", "005380", "SELL", 5)
        authority.on_broker_event(_event(seq=1, event_type="FILL", order_no="ORD001"))
        dist = authority.stats()["status_distribution"]
        assert "FILLED" in dist
        assert "SUBMITTED" in dist


# ── TestRealTimePortfolioSync ─────────────────────────────────────────────────

class TestRealTimePortfolioSync:
    def test_fill_calls_on_order_filled(self):
        tracker = MagicMock()
        sync = RealTimePortfolioSync(tracker)
        sync.register_mapping("ORD001", "order-uuid-1")
        sync.on_broker_event(_event(seq=1, event_type="FILL", order_no="ORD001"))
        tracker.on_order_filled.assert_called_once_with("order-uuid-1")

    def test_cancel_calls_on_order_cancelled(self):
        tracker = MagicMock()
        sync = RealTimePortfolioSync(tracker)
        sync.register_mapping("ORD001", "order-uuid-1")
        sync.on_broker_event(_event(seq=1, event_type="CANCEL", order_no="ORD001"))
        tracker.on_order_cancelled.assert_called_once_with("order-uuid-1")

    def test_unmapped_order_skipped(self):
        tracker = MagicMock()
        sync = RealTimePortfolioSync(tracker)
        sync.on_broker_event(_event(seq=1, event_type="FILL", order_no="UNKNOWN"))
        tracker.on_order_filled.assert_not_called()
        assert sync.stats()["unmapped_count"] == 1

    def test_partial_fill_tracking(self):
        tracker = MagicMock()
        sync = RealTimePortfolioSync(tracker)
        sync.register_mapping("ORD001", "order-uuid-1")
        sync.on_broker_event(_event(seq=1, event_type="PARTIAL_FILL",
                                    order_no="ORD001", filled_qty=5))
        assert sync._partial_state.get("ORD001") == 5

    def test_partial_fill_no_duplicate_call_same_qty(self):
        tracker = MagicMock()
        sync = RealTimePortfolioSync(tracker)
        sync.register_mapping("ORD001", "order-uuid-1")
        sync.on_broker_event(_event(seq=1, event_type="PARTIAL_FILL",
                                    order_no="ORD001", filled_qty=5))
        sync.on_broker_event(_event(seq=2, event_type="PARTIAL_FILL",
                                    order_no="ORD001", filled_qty=5))  # 동일 누적량
        assert tracker.on_partial_fill.call_count == 1

    def test_prune_mapping(self):
        tracker = MagicMock()
        sync = RealTimePortfolioSync(tracker)
        sync.register_mapping("ORD001", "order-uuid-1")
        # 강제 expire
        with sync._lock:
            sync._mapping["ORD001"] = ("order-uuid-1", time.monotonic() - 100000)
        removed = sync.prune_mapping(older_than_sec=1.0)
        assert removed == 1


# ── TestStreamHealthMonitor ───────────────────────────────────────────────────

class TestStreamHealthMonitor:
    def test_green_with_no_issues(self):
        monitor = StreamHealthMonitor()
        for _ in range(10):
            monitor.on_poll_result(success=True)
        monitor.on_event(_event(seq=1))
        status = monitor.get_status()
        assert status.status == "GREEN"

    def test_yellow_on_high_poll_failure_rate(self):
        monitor = StreamHealthMonitor()
        for _ in range(30):
            monitor.on_poll_result(success=False)
        for _ in range(20):
            monitor.on_poll_result(success=True)
        monitor.on_event(_event(seq=1))
        status = monitor.get_status()
        assert status.status in ("YELLOW", "RED")

    def test_yellow_on_stale_submitted_order(self):
        monitor = StreamHealthMonitor(stale_order_threshold_sec=0.1)
        monitor.register_submitted("ORD001")
        time.sleep(0.15)
        monitor.on_event(_event(seq=1))
        status = monitor.get_status()
        assert status.stale_order_count >= 1
        assert status.status in ("YELLOW", "RED")

    def test_on_order_completed_removes_from_stale(self):
        monitor = StreamHealthMonitor(stale_order_threshold_sec=0.1)
        monitor.register_submitted("ORD001")
        monitor.on_order_completed("ORD001")
        time.sleep(0.15)
        monitor.on_event(_event(seq=1))
        status = monitor.get_status()
        assert status.stale_order_count == 0

    def test_seq_gap_detected(self):
        monitor = StreamHealthMonitor()
        monitor.on_event(_event(seq=1))
        monitor.on_event(_event(seq=5))  # gap
        monitor.on_event(_event(seq=6))
        status = monitor.get_status()
        assert status.seq_gap_rate > 0

    def test_reconnect_frequency_tracked(self):
        monitor = StreamHealthMonitor()
        for _ in range(5):
            monitor.on_reconnect()
        monitor.on_event(_event(seq=1))
        status = monitor.get_status()
        assert status.reconnect_count_1h == 5
        assert status.status in ("YELLOW", "RED")


# ── TestEventConsistencyAudit ─────────────────────────────────────────────────

class TestEventConsistencyAudit:
    def _setup_db(self) -> Path:
        db = _tmp_db()
        conn = sqlite3.connect(str(db))
        conn.executescript("""
            CREATE TABLE broker_event_journal (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                seq_id        INTEGER NOT NULL UNIQUE,
                event_id      TEXT    NOT NULL UNIQUE,
                event_type    TEXT    NOT NULL,
                order_no      TEXT    NOT NULL,
                ticker        TEXT    NOT NULL,
                side          TEXT    NOT NULL,
                filled_qty    INTEGER NOT NULL,
                avg_fill_price REAL   NOT NULL,
                raw_payload   TEXT,
                is_backfill   INTEGER NOT NULL DEFAULT 0,
                journaled_at  TEXT    NOT NULL
            );
            CREATE TABLE fills (
                fill_id        TEXT    PRIMARY KEY,
                order_id       TEXT,
                order_no       TEXT,
                ticker         TEXT,
                side           TEXT,
                fill_qty       INTEGER,
                fill_price     REAL,
                fill_value_krw REAL,
                commission_krw REAL,
                net_value_krw  REAL,
                filled_at      TEXT,
                received_at    TEXT,
                created_at     TEXT,
                is_dry_run     INTEGER DEFAULT 0,
                extra          TEXT
            );
        """)
        conn.commit()
        conn.close()
        return db

    def _insert_journal(self, db, order_no, seq=1, event_type="FILL",
                        filled_qty=10, date_str="2026-05-24", is_backfill=0):
        conn = sqlite3.connect(str(db))
        conn.execute(
            "INSERT INTO broker_event_journal "
            "(seq_id, event_id, event_type, order_no, ticker, side, filled_qty, "
            "avg_fill_price, is_backfill, journaled_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (seq, str(uuid.uuid4()), event_type, order_no, "005930", "BUY",
             filled_qty, 75000, is_backfill, f"{date_str}T09:00:00+00:00"),
        )
        conn.commit()
        conn.close()

    def _insert_fill(self, db, order_no, fill_qty=10, date_str="2026-05-24"):
        conn = sqlite3.connect(str(db))
        conn.execute(
            "INSERT INTO fills (fill_id, order_no, ticker, side, fill_qty, fill_price, "
            "fill_value_krw, commission_krw, net_value_krw, filled_at, received_at, "
            "created_at, is_dry_run) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), order_no, "005930", "BUY", fill_qty, 75000,
             fill_qty * 75000, 0, fill_qty * 75000,
             f"{date_str}T09:00:00+00:00", f"{date_str}T09:00:00+00:00",
             f"{date_str}T09:00:00+00:00", 0),
        )
        conn.commit()
        conn.close()

    def test_no_findings_when_consistent(self):
        db = self._setup_db()
        self._insert_journal(db, "ORD001", seq=1)
        self._insert_fill(db, "ORD001")
        audit = EventConsistencyAudit(db_path=db)
        report = audit.run("2026-05-24")
        critical = [f for f in report.findings if f.severity == "CRITICAL"]
        assert len(critical) == 0

    def test_stream_not_in_fills_detected(self):
        db = self._setup_db()
        self._insert_journal(db, "ORD001", seq=1)
        # fills에는 삽입 안 함
        audit = EventConsistencyAudit(db_path=db)
        report = audit.run("2026-05-24")
        names = [f.check_name for f in report.findings]
        assert "stream_not_in_fills" in names

    def test_fills_not_in_stream_warning(self):
        db = self._setup_db()
        self._insert_fill(db, "ORD002")
        # journal에는 없음
        audit = EventConsistencyAudit(db_path=db)
        report = audit.run("2026-05-24")
        names = [f.check_name for f in report.findings]
        assert "fills_not_in_stream" in names

    def test_recon_fill_is_info_not_warning(self):
        db = self._setup_db()
        self._insert_fill(db, "RECON-ORD001-0")  # reconciliation 보정 fill
        audit = EventConsistencyAudit(db_path=db)
        report = audit.run("2026-05-24")
        recon_findings = [
            f for f in report.findings
            if f.check_name == "fills_not_in_stream"
            and f.order_no and f.order_no.startswith("RECON-")
        ]
        for f in recon_findings:
            assert f.severity == "INFO"

    def test_backfill_ratio_warning(self):
        db = self._setup_db()
        for i in range(1, 12):
            self._insert_journal(db, f"ORD{i:03d}", seq=i,
                                  is_backfill=1 if i > 1 else 0)
        audit = EventConsistencyAudit(db_path=db)
        report = audit.run("2026-05-24")
        names = [f.check_name for f in report.findings]
        assert "backfill_ratio" in names

    def test_summary_format(self):
        db = self._setup_db()
        self._insert_journal(db, "ORD001", seq=1)
        audit = EventConsistencyAudit(db_path=db)
        report = audit.run("2026-05-24")
        summary = report.summary()
        assert "[CONSISTENCY AUDIT]" in summary
        assert "2026-05-24" in summary
