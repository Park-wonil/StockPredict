from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from src.execution.ops.live_ops import (
    LiveOrderLifecycleValidator,
    LongRunningOperationHarness,
    OperationalIncidentSimulator,
    RestartRecoveryValidator,
    SQLiteLongRunAudit,
    SlackAlertReliabilityLayer,
    WebsocketPersistenceMonitor,
)
from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.stream.event_journal import EventReplayJournal


def _create_order_tables(db_path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS order_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT,
                order_id TEXT NOT NULL,
                order_no TEXT,
                ticker TEXT NOT NULL,
                side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                requested_qty INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                new_status TEXT NOT NULL,
                filled_qty INTEGER NOT NULL,
                remaining_qty INTEGER NOT NULL,
                event_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_dry_run INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                fill_qty INTEGER NOT NULL,
                fill_price REAL NOT NULL,
                filled_at TEXT NOT NULL
            );
            """
        )


def _insert_order_event(db_path, order_id: str, status: str, event_type: str, order_no: str | None = "ord-1") -> None:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO order_events
            (event_id,order_id,order_no,ticker,side,order_type,requested_qty,event_type,
             new_status,filled_qty,remaining_qty,event_at,created_at,is_dry_run)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            ("ev", order_id, order_no, "005930", "BUY", "MARKET", 10, event_type, status, 0, 10, now, now, 0),
        )


def test_websocket_reconnect_storm_detection() -> None:
    monitor = WebsocketPersistenceMonitor(reconnect_storm_limit_1m=3)
    for _ in range(3):
        monitor.on_reconnect()
    status = monitor.status()
    assert status.level == "FAIL"
    assert status.reconnects_1m >= 3


def test_stale_stream_recovery_detection() -> None:
    monitor = WebsocketPersistenceMonitor(heartbeat_timeout_sec=0.01)
    simulator = OperationalIncidentSimulator()
    status = simulator.websocket_freeze(monitor, age_sec=10)
    assert status.stale is True
    assert status.next_reconnect_delay_sec > 0


def test_alert_delivery_retry_and_missing_alert_detection(tmp_path) -> None:
    db_path = tmp_path / "alerts.db"
    _create_order_tables(db_path)
    _insert_order_event(db_path, "o1", "SUBMITTED", "SUBMITTED")
    attempts = {"count": 0}

    def flaky_sender(_text: str) -> bool:
        attempts["count"] += 1
        return attempts["count"] >= 2

    layer = SlackAlertReliabilityLayer(db_path, sender=flaky_sender, max_attempts=3)
    layer.init()
    missing = layer.detect_missing_alerts()
    assert missing == ["o1"]

    layer.enqueue_trade_alert(kind="BUY", text="buy o1", order_id="o1")
    assert layer.flush_pending() == 0
    assert layer.replay_failed() == 1


def test_restart_during_fill_requires_reconciliation(tmp_path) -> None:
    db_path = tmp_path / "restart.db"
    _create_order_tables(db_path)
    _insert_order_event(db_path, "o1", "PARTIALLY_FILLED", "PARTIALLY_FILLED")
    report = RestartRecoveryValidator(db_path).validate_after_restart(broker_open_orders=[])
    assert "o1" in report["partial_orders"]
    assert report["pending_exposure_rebuild_required"] is True


def test_replay_after_crash_and_lifecycle_verification(tmp_path) -> None:
    db_path = tmp_path / "crash.db"
    _create_order_tables(db_path)
    journal = EventReplayJournal(db_path)
    journal.init()
    journal.append(
        BrokerEvent(
            event_id="bev-1",
            seq=1,
            event_type="FILL",
            order_no="ord-1",
            ticker="005930",
            side="BUY",
            filled_qty=10,
            avg_fill_price=70_000.0,
            polled_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    _insert_order_event(db_path, "o1", "SUBMITTED", "SUBMITTED", order_no="ord-1")
    _insert_order_event(db_path, "o1", "FILLED", "FILLED", order_no="ord-1")
    result = LiveOrderLifecycleValidator(db_path).validate("o1")
    assert result.level == "OK"
    assert result.replay_verified is True


def test_wal_recovery_and_long_run_audit(tmp_path) -> None:
    db_path = tmp_path / "wal.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    for seq in range(1, 20):
        journal.append(
            BrokerEvent(
                event_id=f"bev-{seq}",
                seq=seq,
                event_type="FILL",
                order_no=f"ord-{seq}",
                ticker="005930",
                side="BUY",
                filled_qty=1,
                avg_fill_price=70_000.0,
                polled_at=datetime.now(timezone.utc).isoformat(),
            )
        )
    audit = SQLiteLongRunAudit(db_path, wal_checkpoint_threshold_bytes=1).audit()
    sample = LongRunningOperationHarness(db_path).sample()
    assert audit.integrity == "ok"
    assert sample.replay_count == 19

