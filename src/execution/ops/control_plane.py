"""Operational control plane for runtime governance."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.execution.ops.audit import ImmutableOperationalAudit
from src.execution.reliability.sqlite import connect_sqlite, immediate_transaction, sqlite_retry
from src.execution.reliability.validation import canonical_json, decode_json_object

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"
RuntimeMode = Literal["LIVE", "SHADOW", "DRY_RUN", "MAINTENANCE", "READ_ONLY"]
CommandStatus = Literal["ACCEPTED", "REJECTED"]


class RuntimeState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: RuntimeMode = "READ_ONLY"
    policy_rollout_state: str = Field(default="stable", min_length=1, max_length=64)
    maintenance_reason: str | None = None
    updated_by: str = "system"
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass(frozen=True)
class OperationalCommandResult:
    command: str
    status: CommandStatus
    reason: str


class OperationalControlPlane:
    """Stores runtime mode and accepted operational commands.

    This is a governance registry. It does not call execution engines directly.
    """

    def __init__(self, db_path: Path = _DB_PATH, *, audit: ImmutableOperationalAudit | None = None) -> None:
        self._db_path = db_path
        self._audit = audit or ImmutableOperationalAudit(db_path)

    def init(self) -> None:
        self._audit.init()
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS operational_control_state (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    mode TEXT NOT NULL,
                    policy_rollout_state TEXT NOT NULL,
                    maintenance_reason TEXT,
                    updated_by TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS operational_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command TEXT NOT NULL,
                    payload_json TEXT,
                    operator TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    requested_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO operational_control_state
                (singleton_id,mode,policy_rollout_state,maintenance_reason,updated_by,updated_at)
                VALUES (1,'READ_ONLY','stable',NULL,'system',?)
                """,
                (datetime.now(timezone.utc).isoformat(),),
            )

    def get_state(self) -> RuntimeState:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT mode,policy_rollout_state,maintenance_reason,updated_by,updated_at
                FROM operational_control_state WHERE singleton_id = 1
                """
            ).fetchone()
        return RuntimeState(
            mode=row[0],
            policy_rollout_state=row[1],
            maintenance_reason=row[2],
            updated_by=row[3],
            updated_at=row[4],
        )

    def set_mode(self, mode: RuntimeMode, *, operator: str, reason: str) -> RuntimeState:
        before = self.get_state()
        after = before.model_copy(
            update={
                "mode": mode,
                "maintenance_reason": reason if mode == "MAINTENANCE" else None,
                "updated_by": operator,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )

        def _write() -> None:
            with self._connect() as conn:
                with immediate_transaction(conn):
                    conn.execute(
                        """
                        UPDATE operational_control_state
                        SET mode=?, policy_rollout_state=?, maintenance_reason=?, updated_by=?, updated_at=?
                        WHERE singleton_id = 1
                        """,
                        (
                            after.mode,
                            after.policy_rollout_state,
                            after.maintenance_reason,
                            after.updated_by,
                            after.updated_at,
                        ),
                    )

        sqlite_retry(_write)
        self._audit.record(
            event_type="RUNTIME_MODE_CHANGED",
            operator=operator,
            target="operational_control_state",
            before=before.model_dump(),
            after=after.model_dump(),
            reason=reason,
        )
        return after

    def set_policy_rollout_state(self, state: str, *, operator: str, reason: str) -> RuntimeState:
        before = self.get_state()
        after = before.model_copy(
            update={
                "policy_rollout_state": state,
                "updated_by": operator,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        with self._connect() as conn:
            with immediate_transaction(conn):
                conn.execute(
                    "UPDATE operational_control_state SET policy_rollout_state=?, updated_by=?, updated_at=? "
                    "WHERE singleton_id=1",
                    (after.policy_rollout_state, after.updated_by, after.updated_at),
                )
        self._audit.record(
            event_type="POLICY_ROLLOUT_STATE_CHANGED",
            operator=operator,
            target="operational_control_state",
            before=before.model_dump(),
            after=after.model_dump(),
            reason=reason,
        )
        return after

    def submit_command(
        self,
        command: str,
        *,
        operator: str,
        reason: str,
        payload: dict[str, Any] | None = None,
    ) -> OperationalCommandResult:
        state = self.get_state()
        status: CommandStatus = "ACCEPTED"
        if state.mode == "MAINTENANCE" and command not in {"EXIT_MAINTENANCE", "HEALTH_CHECK", "BACKUP"}:
            status = "REJECTED"
            reason = f"maintenance mode rejects {command}: {reason}"
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            with immediate_transaction(conn):
                conn.execute(
                    """
                    INSERT INTO operational_commands
                    (command,payload_json,operator,status,reason,requested_at)
                    VALUES (?,?,?,?,?,?)
                    """,
                    (command, canonical_json(payload), operator, status, reason, now),
                )
        self._audit.record(
            event_type="OPERATIONAL_COMMAND",
            operator=operator,
            target=f"command:{command}",
            before={},
            after={"status": status, "payload": payload or {}},
            reason=reason,
        )
        return OperationalCommandResult(command=command, status=status, reason=reason)

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_path)

