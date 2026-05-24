"""SQLite-backed event store for deterministic trading logs.

The trading system should be explainable after the fact.  This store records
market, risk, strategy, order, fill, and system events in append-only form.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

_DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "trading_bot.sqlite3"


@dataclass(frozen=True)
class EventRecord:
    event_type: str
    source: str
    payload: dict[str, Any]
    severity: str = "INFO"
    created_at: str | None = None


class EventStore:
    def __init__(self, db_path: str | Path = _DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def append(
        self,
        event_type: str,
        source: str,
        payload: dict[str, Any],
        *,
        severity: str = "INFO",
    ) -> int:
        record = EventRecord(
            event_type=event_type,
            source=source,
            payload=payload,
            severity=severity,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO events(created_at, event_type, source, severity, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    record.created_at,
                    record.event_type,
                    record.source,
                    record.severity,
                    json.dumps(record.payload, ensure_ascii=False, default=str),
                ),
            )
            return int(cur.lastrowid)

    def latest(self, limit: int = 100, event_type: str | None = None) -> list[dict[str, Any]]:
        query = (
            "SELECT id, created_at, event_type, source, severity, payload_json "
            "FROM events"
        )
        params: list[Any] = []
        if event_type:
            query += " WHERE event_type = ?"
            params.append(event_type)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def counts_by_type(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT event_type, COUNT(*) FROM events GROUP BY event_type"
            ).fetchall()
        return {str(row[0]): int(row[1]) for row in rows}

    def append_many(self, records: Iterable[EventRecord]) -> None:
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO events(created_at, event_type, source, severity, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        r.created_at or datetime.now().isoformat(timespec="seconds"),
                        r.event_type,
                        r.source,
                        r.severity,
                        json.dumps(r.payload, ensure_ascii=False, default=str),
                    )
                    for r in records
                ],
            )

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_type_time "
                "ON events(event_type, created_at)"
            )

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["payload_json"])
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "event_type": row["event_type"],
            "source": row["source"],
            "severity": row["severity"],
            "payload": payload,
        }
