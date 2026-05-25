"""Live trading operations validators and monitors.

These components observe and validate operational behavior. They do not change
execution, replay, broker authority, or portfolio-risk semantics.
"""
from __future__ import annotations

import hashlib
import json
import random
import resource
import sqlite3
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from src.execution.ops.audit import ImmutableOperationalAudit
from src.execution.reliability.sqlite import connect_sqlite, immediate_transaction, sqlite_retry
from src.execution.reliability.validation import canonical_json, decode_json_object

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

OrderStage = Literal["SUBMITTED", "BROKER_ACK", "PARTIAL_FILL", "FULL_FILL", "CANCELLED", "TIMEOUT"]
LifecycleLevel = Literal["OK", "WARN", "FAIL"]
AlertKind = Literal["BUY", "SELL", "INFO", "ERROR"]
DeliveryState = Literal["PENDING", "DELIVERED", "FAILED", "ESCALATED"]


@dataclass(frozen=True)
class LifecycleIntegrityResult:
    order_id: str
    level: LifecycleLevel
    missing_stages: tuple[str, ...]
    replay_verified: bool
    details: str


class LiveOrderLifecycleValidator:
    """Validates order lifecycle integrity from telemetry and replay tables."""

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def init(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS live_order_lifecycle_validation (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL,
                    level TEXT NOT NULL,
                    missing_stages TEXT NOT NULL,
                    replay_verified INTEGER NOT NULL,
                    details TEXT NOT NULL,
                    checked_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_lolv_order ON live_order_lifecycle_validation(order_id, checked_at);
                """
            )

    def validate(self, order_id: str, *, timeout_sec: float = 900.0) -> LifecycleIntegrityResult:
        now_ts = datetime.now(timezone.utc).timestamp()
        with self._connect() as conn:
            events = conn.execute(
                """
                SELECT event_type,new_status,filled_qty,remaining_qty,order_no,event_at
                FROM order_events WHERE order_id=? ORDER BY event_at ASC, id ASC
                """,
                (order_id,),
            ).fetchall()
            fills = conn.execute(
                "SELECT fill_qty,fill_price,filled_at FROM fills WHERE order_id=? ORDER BY filled_at ASC, id ASC",
                (order_id,),
            ).fetchall() if _table_exists(conn, "fills") else []
        stages = _infer_lifecycle_stages(events, fills, now_ts, timeout_sec)
        terminal = bool(stages & {"FULL_FILL", "CANCELLED", "TIMEOUT"})
        required = {"SUBMITTED", "BROKER_ACK"} if terminal else {"SUBMITTED"}
        missing = tuple(sorted(required - stages))
        replay_verified = self._verify_replay(order_id, events)
        level: LifecycleLevel = "OK"
        if missing or not replay_verified:
            level = "FAIL"
        elif not terminal:
            level = "WARN"
        result = LifecycleIntegrityResult(
            order_id=order_id,
            level=level,
            missing_stages=missing,
            replay_verified=replay_verified,
            details=f"stages={sorted(stages)} events={len(events)} fills={len(fills)}",
        )
        self._persist(result)
        return result

    def _verify_replay(self, order_id: str, events: list[sqlite3.Row] | list[tuple]) -> bool:
        order_nos = {str(row[4]) for row in events if row[4]}
        if not order_nos:
            return True
        with self._connect() as conn:
            if not _table_exists(conn, "broker_event_journal"):
                return False
            count = conn.execute(
                "SELECT COUNT(*) FROM broker_event_journal WHERE order_no IN (%s)"
                % ",".join("?" for _ in order_nos),
                tuple(order_nos),
            ).fetchone()[0]
        return count > 0

    def _persist(self, result: LifecycleIntegrityResult) -> None:
        self.init()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO live_order_lifecycle_validation
                (order_id,level,missing_stages,replay_verified,details,checked_at)
                VALUES (?,?,?,?,?,?)
                """,
                (
                    result.order_id,
                    result.level,
                    json.dumps(result.missing_stages),
                    1 if result.replay_verified else 0,
                    result.details,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def _connect(self) -> sqlite3.Connection:
        conn = connect_sqlite(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn


class SlackAlert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alert_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    dedup_key: str = Field(min_length=1)
    kind: AlertKind
    text: str = Field(min_length=1)
    order_id: str | None = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    attempts: int = 0
    state: DeliveryState = "PENDING"


class SlackAlertReliabilityLayer:
    """Reliable Slack delivery wrapper with retry, dedup, replay, and missing-alert detection."""

    def __init__(
        self,
        db_path: Path = _DB_PATH,
        *,
        sender: Callable[[str], bool],
        max_attempts: int = 5,
        delivery_timeout_sec: float = 30.0,
        audit: ImmutableOperationalAudit | None = None,
    ) -> None:
        self._db_path = db_path
        self._sender = sender
        self._max_attempts = max_attempts
        self._delivery_timeout_sec = delivery_timeout_sec
        self._audit = audit or ImmutableOperationalAudit(db_path)

    def init(self) -> None:
        self._audit.init()
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS slack_alert_queue (
                    alert_id TEXT PRIMARY KEY,
                    dedup_key TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL,
                    text TEXT NOT NULL,
                    order_id TEXT,
                    created_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    last_attempt_at TEXT,
                    delivered_at TEXT,
                    escalation_reason TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_saq_state ON slack_alert_queue(state, created_at);
                """
            )

    def enqueue_trade_alert(self, *, kind: AlertKind, text: str, order_id: str | None) -> str:
        self.init()
        dedup_key = _hash_text(f"{kind}:{order_id or ''}:{text}")
        alert = SlackAlert(dedup_key=dedup_key, kind=kind, text=text, order_id=order_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO slack_alert_queue
                (alert_id,dedup_key,kind,text,order_id,created_at,attempts,state)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    alert.alert_id,
                    alert.dedup_key,
                    alert.kind,
                    alert.text,
                    alert.order_id,
                    alert.created_at,
                    alert.attempts,
                    alert.state,
                ),
            )
        return alert.alert_id

    def flush_pending(self) -> int:
        self.init()
        delivered = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT alert_id,text,attempts,state FROM slack_alert_queue
                WHERE state IN ('PENDING','FAILED') ORDER BY created_at ASC
                """
            ).fetchall()
        for alert_id, text, attempts, _state in rows:
            if attempts >= self._max_attempts:
                self._escalate(alert_id, "max attempts exceeded")
                continue
            ok = self._sender(text)
            self._mark_attempt(alert_id, delivered=ok)
            delivered += 1 if ok else 0
        self.detect_missing_alerts()
        return delivered

    def detect_missing_alerts(self) -> list[str]:
        """Detect buy/sell order events that do not have a delivered or pending alert."""
        self.init()
        missing: list[str] = []
        with self._connect() as conn:
            if not _table_exists(conn, "order_events"):
                return []
            rows = conn.execute(
                """
                SELECT DISTINCT order_id, side FROM order_events
                WHERE event_type IN ('SUBMITTED','FILLED','PARTIALLY_FILLED')
                AND side IN ('BUY','SELL')
                """
            ).fetchall()
            for order_id, side in rows:
                alert = conn.execute(
                    """
                    SELECT 1 FROM slack_alert_queue
                    WHERE order_id=? AND kind=? AND state IN ('PENDING','DELIVERED')
                    LIMIT 1
                    """,
                    (order_id, side),
                ).fetchone()
                if not alert:
                    missing.append(str(order_id))
                    self._audit.record(
                        event_type="SLACK_ALERT_MISSING",
                        operator="system",
                        target=f"order:{order_id}",
                        before={},
                        after={"side": side},
                        reason="buy/sell order event has no queued or delivered alert",
                    )
        return missing

    def replay_failed(self) -> int:
        with self._connect() as conn:
            conn.execute("UPDATE slack_alert_queue SET state='PENDING' WHERE state='FAILED'")
        return self.flush_pending()

    def _mark_attempt(self, alert_id: str, *, delivered: bool) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE slack_alert_queue
                SET attempts=attempts+1,state=?,last_attempt_at=?,delivered_at=?
                WHERE alert_id=?
                """,
                ("DELIVERED" if delivered else "FAILED", now, now if delivered else None, alert_id),
            )

    def _escalate(self, alert_id: str, reason: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE slack_alert_queue SET state='ESCALATED', escalation_reason=? WHERE alert_id=?",
                (reason, alert_id),
            )
        self._audit.record(
            event_type="SLACK_ALERT_ESCALATED",
            operator="system",
            target=f"slack_alert:{alert_id}",
            before={},
            after={"reason": reason},
            reason=reason,
        )

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_path)


@dataclass(frozen=True)
class WebsocketStatus:
    level: LifecycleLevel
    stale: bool
    reconnects_1m: int
    sequence_gap_count: int
    next_reconnect_delay_sec: float
    detail: str


class WebsocketPersistenceMonitor:
    def __init__(
        self,
        *,
        heartbeat_timeout_sec: float = 45.0,
        reconnect_storm_limit_1m: int = 10,
        reconnect_initial_sec: float = 1.0,
        reconnect_max_sec: float = 30.0,
        jitter_ratio: float = 0.2,
    ) -> None:
        self.heartbeat_timeout_sec = heartbeat_timeout_sec
        self.reconnect_storm_limit_1m = reconnect_storm_limit_1m
        self.reconnect_initial_sec = reconnect_initial_sec
        self.reconnect_max_sec = reconnect_max_sec
        self.jitter_ratio = jitter_ratio
        self._last_heartbeat = time.monotonic()
        self._reconnects: deque[float] = deque()
        self._last_seq: int | None = None
        self._sequence_gap_count = 0
        self._attempt = 0

    def on_event(self, *, seq: int | None = None) -> None:
        self._last_heartbeat = time.monotonic()
        if seq is not None:
            if self._last_seq is not None and seq != self._last_seq + 1:
                self._sequence_gap_count += 1
            self._last_seq = seq
        self._attempt = 0

    def on_reconnect(self) -> float:
        now = time.monotonic()
        self._reconnects.append(now)
        self._prune(now)
        self._attempt += 1
        base = min(self.reconnect_initial_sec * (2 ** max(self._attempt - 1, 0)), self.reconnect_max_sec)
        jitter = base * self.jitter_ratio * random.random()
        return base + jitter

    def status(self) -> WebsocketStatus:
        now = time.monotonic()
        self._prune(now)
        stale = now - self._last_heartbeat > self.heartbeat_timeout_sec
        storm = len(self._reconnects) >= self.reconnect_storm_limit_1m
        level: LifecycleLevel = "OK"
        if storm:
            level = "FAIL"
        elif stale or self._sequence_gap_count:
            level = "WARN"
        return WebsocketStatus(
            level=level,
            stale=stale,
            reconnects_1m=len(self._reconnects),
            sequence_gap_count=self._sequence_gap_count,
            next_reconnect_delay_sec=self.on_reconnect() if stale else 0.0,
            detail=f"stale={stale} storm={storm} gaps={self._sequence_gap_count}",
        )

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        while self._reconnects and self._reconnects[0] < cutoff:
            self._reconnects.popleft()


@dataclass(frozen=True)
class LongRunningAuditSample:
    checked_at: str
    replay_count: int
    wal_size_bytes: int
    memory_rss_kb: int
    telemetry_lag_sec: float | None
    replay_latency_ms: float


class LongRunningOperationHarness:
    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def run_simulation(self, *, duration_sec: float = 8 * 3600, sample_interval_sec: float = 60.0) -> list[LongRunningAuditSample]:
        deadline = time.monotonic() + duration_sec
        samples: list[LongRunningAuditSample] = []
        while time.monotonic() < deadline:
            samples.append(self.sample())
            time.sleep(min(sample_interval_sec, max(0.0, deadline - time.monotonic())))
        return samples

    def sample(self) -> LongRunningAuditSample:
        start = time.perf_counter()
        with connect_sqlite(self._db_path) as conn:
            replay_count = _count_table(conn, "broker_event_journal")
            if _table_exists(conn, "broker_event_journal"):
                conn.execute("SELECT seq_id FROM broker_event_journal ORDER BY seq_id DESC LIMIT 1").fetchone()
            telemetry_lag = _latest_age(conn, "order_events", "event_at")
        replay_latency_ms = (time.perf_counter() - start) * 1000
        return LongRunningAuditSample(
            checked_at=datetime.now(timezone.utc).isoformat(),
            replay_count=replay_count,
            wal_size_bytes=_wal_size(self._db_path),
            memory_rss_kb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            telemetry_lag_sec=telemetry_lag,
            replay_latency_ms=round(replay_latency_ms, 3),
        )


class RestartRecoveryValidator:
    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def validate_after_restart(self, *, broker_open_orders: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        broker_open = {str(o.get("order_id") or o.get("order_no") or o.get("ODNO") or "") for o in broker_open_orders or []}
        with connect_sqlite(self._db_path) as conn:
            pending = _pending_orders(conn)
            partial = _partial_orders(conn)
            replay_ok = _replay_gap_count(conn) == 0
        orphan_pending = [oid for oid in pending if broker_open and oid not in broker_open]
        return {
            "pending_orders": pending,
            "partial_orders": partial,
            "orphan_pending": orphan_pending,
            "replay_rebuild_ok": replay_ok,
            "pending_exposure_rebuild_required": bool(pending or partial),
            "broker_reconciliation_required": bool(orphan_pending),
        }


@dataclass(frozen=True)
class SQLiteLongRunAuditReport:
    wal_size_bytes: int
    page_count: int
    freelist_count: int
    integrity: str
    replay_latency_ms: float
    checkpointed: bool


class SQLiteLongRunAudit:
    def __init__(self, db_path: Path = _DB_PATH, *, wal_checkpoint_threshold_bytes: int = 128 * 1024 * 1024) -> None:
        self._db_path = db_path
        self._threshold = wal_checkpoint_threshold_bytes

    def audit(self) -> SQLiteLongRunAuditReport:
        wal_size = _wal_size(self._db_path)
        checkpointed = False
        start = time.perf_counter()
        with connect_sqlite(self._db_path) as conn:
            if wal_size > self._threshold:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                checkpointed = True
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            page_count = conn.execute("PRAGMA page_count").fetchone()[0]
            freelist_count = conn.execute("PRAGMA freelist_count").fetchone()[0]
            if _table_exists(conn, "broker_event_journal"):
                conn.execute("SELECT COUNT(*) FROM broker_event_journal").fetchone()
        latency_ms = (time.perf_counter() - start) * 1000
        return SQLiteLongRunAuditReport(
            wal_size_bytes=wal_size,
            page_count=int(page_count),
            freelist_count=int(freelist_count),
            integrity=str(integrity),
            replay_latency_ms=round(latency_ms, 3),
            checkpointed=checkpointed,
        )


class OperationalIncidentSimulator:
    """Deterministic incident event generator for chaos/regression tests."""

    def broker_disconnect(self, monitor: WebsocketPersistenceMonitor) -> WebsocketStatus:
        monitor.on_reconnect()
        return monitor.status()

    def websocket_freeze(self, monitor: WebsocketPersistenceMonitor, *, age_sec: float) -> WebsocketStatus:
        monitor._last_heartbeat = time.monotonic() - age_sec
        return monitor.status()

    def slack_outage(self, layer: SlackAlertReliabilityLayer, *, order_id: str = "incident") -> int:
        layer.enqueue_trade_alert(kind="BUY", text="incident buy", order_id=order_id)
        return layer.flush_pending()

    def delayed_fill(self, db_path: Path, order_id: str) -> None:
        with connect_sqlite(db_path) as conn:
            conn.execute(
                """
                INSERT INTO order_events
                (event_id,order_id,ticker,side,order_type,requested_qty,event_type,new_status,
                 filled_qty,remaining_qty,event_at,created_at,is_dry_run)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (str(uuid.uuid4()), order_id, "005930", "BUY", "MARKET", 10, "SUBMITTED", "SUBMITTED", 0, 10, datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat(), 0),
            )

    def duplicate_fill(self, db_path: Path, order_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with connect_sqlite(db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL,
                    fill_qty INTEGER NOT NULL,
                    fill_price REAL NOT NULL,
                    filled_at TEXT NOT NULL
                )
                """
            )
            conn.execute("INSERT INTO fills(order_id,fill_qty,fill_price,filled_at) VALUES (?,?,?,?)", (order_id, 1, 1.0, now))
            conn.execute("INSERT INTO fills(order_id,fill_qty,fill_price,filled_at) VALUES (?,?,?,?)", (order_id, 1, 1.0, now))

    def stale_replay_cursor(self, db_path: Path, *, cursor_name: str = "incident") -> None:
        with connect_sqlite(db_path) as conn:
            with immediate_transaction(conn):
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS journal_cursor (
                        cursor_name TEXT PRIMARY KEY,
                        last_seq_id INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "INSERT OR REPLACE INTO journal_cursor(cursor_name,last_seq_id,updated_at) VALUES (?,?,?)",
                    (cursor_name, 0, datetime.now(timezone.utc).isoformat()),
                )


def _infer_lifecycle_stages(events: list[Any], fills: list[Any], now_ts: float, timeout_sec: float) -> set[str]:
    stages: set[str] = set()
    first_ts: float | None = None
    for row in events:
        event_type = str(row[0])
        new_status = str(row[1])
        event_at = str(row[5])
        if first_ts is None:
            try:
                first_ts = datetime.fromisoformat(event_at).timestamp()
            except ValueError:
                first_ts = now_ts
        if event_type in {"SUBMITTED", "CREATED"} or new_status in {"SUBMITTED", "PENDING"}:
            stages.add("SUBMITTED")
        if row[4]:
            stages.add("BROKER_ACK")
        if event_type in {"PARTIALLY_FILLED", "PARTIAL_FILL"} or new_status == "PARTIALLY_FILLED":
            stages.add("PARTIAL_FILL")
        if event_type == "FILLED" or new_status == "FILLED":
            stages.add("FULL_FILL")
        if event_type == "CANCELLED" or new_status in {"CANCELLED", "FAILED"}:
            stages.add("CANCELLED")
    if fills:
        stages.add("PARTIAL_FILL")
    if first_ts is not None and now_ts - first_ts > timeout_sec and not (stages & {"FULL_FILL", "CANCELLED"}):
        stages.add("TIMEOUT")
    return stages


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _count_table(conn: sqlite3.Connection, table: str) -> int:
    if not _table_exists(conn, table):
        return 0
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _wal_size(db_path: Path) -> int:
    wal = Path(f"{db_path}-wal")
    return wal.stat().st_size if wal.exists() else 0


def _latest_age(conn: sqlite3.Connection, table: str, column: str) -> float | None:
    if not _table_exists(conn, table):
        return None
    row = conn.execute(f"SELECT MAX({column}) FROM {table}").fetchone()
    if not row or not row[0]:
        return None
    return time.time() - datetime.fromisoformat(str(row[0])).timestamp()


def _pending_orders(conn: sqlite3.Connection) -> list[str]:
    if not _table_exists(conn, "order_events"):
        return []
    rows = conn.execute(
        """
        SELECT order_id, MAX(event_at), new_status FROM order_events
        GROUP BY order_id HAVING new_status IN ('PENDING','SUBMITTED')
        """
    ).fetchall()
    return [str(row[0]) for row in rows]


def _partial_orders(conn: sqlite3.Connection) -> list[str]:
    if not _table_exists(conn, "order_events"):
        return []
    rows = conn.execute(
        "SELECT DISTINCT order_id FROM order_events WHERE new_status='PARTIALLY_FILLED'"
    ).fetchall()
    return [str(row[0]) for row in rows]


def _replay_gap_count(conn: sqlite3.Connection) -> int:
    if not _table_exists(conn, "broker_event_journal"):
        return 0
    return int(
        conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT seq_id - LAG(seq_id) OVER (ORDER BY seq_id) AS gap
                FROM broker_event_journal
            ) WHERE gap > 1
            """
        ).fetchone()[0]
    )


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

