"""Operational health checks for long-running runtime governance."""
from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from src.execution.reliability.sqlite import connect_sqlite, verify_wal

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"
HealthLevel = Literal["GREEN", "YELLOW", "RED"]


@dataclass(frozen=True)
class HealthCheckResult:
    name: str
    level: HealthLevel
    checked_at: str
    details: dict[str, object] = field(default_factory=dict)


class HealthCheckFramework:
    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def run_all(self) -> list[HealthCheckResult]:
        return [
            self.replay_health(),
            self.telemetry_lag(),
            self.broker_stream_lag(),
            self.sqlite_health(),
            self.drift_health(),
            self.portfolio_sync_health(),
        ]

    def replay_health(self) -> HealthCheckResult:
        with self._connect() as conn:
            exists = _table_exists(conn, "broker_event_journal")
            if not exists:
                return _result("replay", "YELLOW", {"reason": "broker_event_journal_missing"})
            row = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq_id),0) FROM broker_event_journal").fetchone()
            gaps = conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT seq_id - LAG(seq_id) OVER (ORDER BY seq_id) AS gap
                    FROM broker_event_journal
                ) WHERE gap > 1
                """
            ).fetchone()[0]
        return _result("replay", "GREEN" if gaps == 0 else "YELLOW", {"count": row[0], "latest_seq": row[1], "gaps": gaps})

    def telemetry_lag(self, warn_sec: float = 300.0, red_sec: float = 900.0) -> HealthCheckResult:
        with self._connect() as conn:
            if not _table_exists(conn, "order_events"):
                return _result("telemetry_lag", "YELLOW", {"reason": "order_events_missing"})
            row = conn.execute("SELECT MAX(event_at) FROM order_events").fetchone()
        return _age_result("telemetry_lag", row[0], warn_sec, red_sec)

    def broker_stream_lag(self, warn_sec: float = 300.0, red_sec: float = 900.0) -> HealthCheckResult:
        with self._connect() as conn:
            if not _table_exists(conn, "broker_event_journal"):
                return _result("broker_stream_lag", "YELLOW", {"reason": "journal_missing"})
            row = conn.execute("SELECT MAX(journaled_at) FROM broker_event_journal").fetchone()
        return _age_result("broker_stream_lag", row[0], warn_sec, red_sec)

    def sqlite_health(self) -> HealthCheckResult:
        try:
            with self._connect() as conn:
                verify_wal(conn)
                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                page_count = conn.execute("PRAGMA page_count").fetchone()[0]
                db_size = os.path.getsize(self._db_path) if self._db_path.exists() else 0
        except Exception as exc:
            return _result("sqlite", "RED", {"error": str(exc)})
        level: HealthLevel = "GREEN" if integrity == "ok" else "RED"
        return _result("sqlite", level, {"integrity": integrity, "page_count": page_count, "db_size": db_size})

    def drift_health(self) -> HealthCheckResult:
        with self._connect() as conn:
            if not _table_exists(conn, "backtest_vs_live"):
                return _result("drift", "YELLOW", {"reason": "backtest_vs_live_missing"})
            row = conn.execute(
                "SELECT COUNT(*) FROM backtest_vs_live WHERE severity IN ('WARN','CRITICAL')"
            ).fetchone()
        return _result("drift", "GREEN" if row[0] == 0 else "YELLOW", {"warning_or_critical": row[0]})

    def portfolio_sync_health(self) -> HealthCheckResult:
        with self._connect() as conn:
            if not _table_exists(conn, "portfolio_risk_events"):
                return _result("portfolio_sync", "YELLOW", {"reason": "portfolio_risk_events_missing"})
            row = conn.execute("SELECT COUNT(*) FROM portfolio_risk_events").fetchone()
        return _result("portfolio_sync", "GREEN", {"events": row[0]})

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_path)


def _result(name: str, level: HealthLevel, details: dict[str, object]) -> HealthCheckResult:
    return HealthCheckResult(name=name, level=level, checked_at=datetime.now(timezone.utc).isoformat(), details=details)


def _age_result(name: str, ts: str | None, warn_sec: float, red_sec: float) -> HealthCheckResult:
    if not ts:
        return _result(name, "YELLOW", {"reason": "no_timestamp"})
    age = time.time() - datetime.fromisoformat(ts).timestamp()
    if age > red_sec:
        level: HealthLevel = "RED"
    elif age > warn_sec:
        level = "YELLOW"
    else:
        level = "GREEN"
    return _result(name, level, {"age_sec": round(age, 1), "last_ts": ts})


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return row is not None

