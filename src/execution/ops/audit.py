"""Immutable operational audit log with hash-chain tamper detection."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from src.execution.reliability.sqlite import connect_sqlite, immediate_transaction, sqlite_retry
from src.execution.reliability.validation import canonical_json, decode_json_object

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"


@dataclass(frozen=True)
class OperationalAuditEvent:
    event_id: str
    event_type: str
    operator: str
    target: str
    before: dict[str, Any]
    after: dict[str, Any]
    reason: str
    rollback_of: str | None
    correlation_id: str | None
    occurred_at: str
    prev_hash: str
    event_hash: str


class ImmutableOperationalAudit:
    """Append-only operational audit store.

    Rows are chained by `prev_hash -> event_hash`; any row mutation or deletion
    is detected by `verify_chain`.
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path

    def init(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS operational_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    target TEXT NOT NULL,
                    before_json TEXT,
                    after_json TEXT,
                    diff_json TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    rollback_of TEXT,
                    correlation_id TEXT,
                    occurred_at TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                );
                CREATE INDEX IF NOT EXISTS idx_oa_target ON operational_audit(target, occurred_at);
                CREATE INDEX IF NOT EXISTS idx_oa_type ON operational_audit(event_type, occurred_at);
                """
            )

    def record(
        self,
        *,
        event_type: str,
        operator: str,
        target: str,
        before: Mapping[str, Any] | None,
        after: Mapping[str, Any] | None,
        reason: str,
        rollback_of: str | None = None,
        correlation_id: str | None = None,
    ) -> OperationalAuditEvent:
        before_dict = dict(before or {})
        after_dict = dict(after or {})
        diff = _diff(before_dict, after_dict)
        occurred_at = datetime.now(timezone.utc).isoformat()
        event_id = str(uuid.uuid4())

        def _write() -> OperationalAuditEvent:
            with self._connect() as conn:
                with immediate_transaction(conn):
                    prev_hash = self._latest_hash(conn)
                    event_hash = self._hash_event(
                        event_id=event_id,
                        event_type=event_type,
                        operator=operator,
                        target=target,
                        before=before_dict,
                        after=after_dict,
                        diff=diff,
                        reason=reason,
                        rollback_of=rollback_of,
                        correlation_id=correlation_id,
                        occurred_at=occurred_at,
                        prev_hash=prev_hash,
                    )
                    conn.execute(
                        """
                        INSERT INTO operational_audit
                        (event_id,event_type,operator,target,before_json,after_json,diff_json,
                         reason,rollback_of,correlation_id,occurred_at,prev_hash,event_hash)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            event_id,
                            event_type,
                            operator,
                            target,
                            canonical_json(before_dict),
                            canonical_json(after_dict),
                            canonical_json(diff) or "{}",
                            reason,
                            rollback_of,
                            correlation_id,
                            occurred_at,
                            prev_hash,
                            event_hash,
                        ),
                    )
                    return OperationalAuditEvent(
                        event_id=event_id,
                        event_type=event_type,
                        operator=operator,
                        target=target,
                        before=before_dict,
                        after=after_dict,
                        reason=reason,
                        rollback_of=rollback_of,
                        correlation_id=correlation_id,
                        occurred_at=occurred_at,
                        prev_hash=prev_hash,
                        event_hash=event_hash,
                    )

        return sqlite_retry(_write)

    def verify_chain(self) -> bool:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT event_id,event_type,operator,target,before_json,after_json,diff_json,
                       reason,rollback_of,correlation_id,occurred_at,prev_hash,event_hash
                FROM operational_audit ORDER BY id ASC
                """
            ).fetchall()
        prev = "GENESIS"
        for row in rows:
            before = decode_json_object(row[4])
            after = decode_json_object(row[5])
            diff = decode_json_object(row[6])
            expected = self._hash_event(
                event_id=row[0],
                event_type=row[1],
                operator=row[2],
                target=row[3],
                before=before,
                after=after,
                diff=diff,
                reason=row[7],
                rollback_of=row[8],
                correlation_id=row[9],
                occurred_at=row[10],
                prev_hash=row[11],
            )
            if row[11] != prev or row[12] != expected:
                return False
            prev = row[12]
        return True

    def _latest_hash(self, conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT event_hash FROM operational_audit ORDER BY id DESC LIMIT 1").fetchone()
        return str(row[0]) if row else "GENESIS"

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_path)

    @staticmethod
    def _hash_event(**payload: Any) -> str:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _diff(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    keys = set(before) | set(after)
    return {
        key: {"before": before.get(key), "after": after.get(key)}
        for key in sorted(keys)
        if before.get(key) != after.get(key)
    }

