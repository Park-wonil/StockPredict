"""Versioned runtime configuration governance."""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field

from src.execution.ops.audit import ImmutableOperationalAudit
from src.execution.reliability.sqlite import connect_sqlite, immediate_transaction
from src.execution.reliability.validation import canonical_json, decode_json_object

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"
_UNSAFE_KEYS = frozenset({"APP_SECRET", "SLACK_BOT_TOKEN", "PASSWORD", "SECRET"})


class RuntimeConfigDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    namespace: str = Field(min_length=1, max_length=128)
    values: dict[str, Any] = Field(default_factory=dict)
    version: int = Field(default=1, ge=1)
    parent_version: int | None = None
    checksum: str | None = None


@dataclass(frozen=True)
class ConfigDiff:
    namespace: str
    before_version: int | None
    after_version: int
    changed_keys: tuple[str, ...]
    unsafe_keys: tuple[str, ...]


class RuntimeConfigurationGovernance:
    def __init__(self, db_path: Path = _DB_PATH, *, audit: ImmutableOperationalAudit | None = None) -> None:
        self._db_path = db_path
        self._audit = audit or ImmutableOperationalAudit(db_path)

    def init(self) -> None:
        self._audit.init()
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runtime_config_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    namespace TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    parent_version INTEGER,
                    values_json TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(namespace, version)
                );
                CREATE INDEX IF NOT EXISTS idx_rcv_namespace ON runtime_config_versions(namespace, version);
                """
            )

    def put_config(
        self,
        namespace: str,
        values: Mapping[str, Any],
        *,
        operator: str,
        reason: str,
    ) -> ConfigDiff:
        if unsafe := _unsafe_keys(values):
            raise ValueError(f"unsafe config keys detected: {sorted(unsafe)}")
        before = self.get_current(namespace)
        version = (before.version + 1) if before else 1
        doc = RuntimeConfigDocument(
            namespace=namespace,
            values=dict(values),
            version=version,
            parent_version=before.version if before else None,
        )
        checksum = _checksum(doc.values)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            with immediate_transaction(conn):
                conn.execute(
                    """
                    INSERT INTO runtime_config_versions
                    (namespace,version,parent_version,values_json,checksum,operator,reason,created_at)
                    VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (
                        namespace,
                        version,
                        doc.parent_version,
                        canonical_json(doc.values) or "{}",
                        checksum,
                        operator,
                        reason,
                        now,
                    ),
                )
        after = RuntimeConfigDocument(
            namespace=namespace,
            values=doc.values,
            version=version,
            parent_version=doc.parent_version,
            checksum=checksum,
        )
        diff = _config_diff(before, after)
        self._audit.record(
            event_type="RUNTIME_CONFIG_CHANGED",
            operator=operator,
            target=f"runtime_config:{namespace}",
            before=before.model_dump() if before else {},
            after=after.model_dump(),
            reason=reason,
        )
        return diff

    def rollback(self, namespace: str, version: int, *, operator: str, reason: str) -> ConfigDiff:
        target = self.get_version(namespace, version)
        if target is None:
            raise ValueError(f"config version not found: {namespace}@{version}")
        return self.put_config(namespace, target.values, operator=operator, reason=f"rollback: {reason}")

    def get_current(self, namespace: str) -> RuntimeConfigDocument | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT namespace,version,parent_version,values_json,checksum
                FROM runtime_config_versions WHERE namespace=?
                ORDER BY version DESC LIMIT 1
                """,
                (namespace,),
            ).fetchone()
        return _row_to_doc(row)

    def get_version(self, namespace: str, version: int) -> RuntimeConfigDocument | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT namespace,version,parent_version,values_json,checksum
                FROM runtime_config_versions WHERE namespace=? AND version=?
                """,
                (namespace, version),
            ).fetchone()
        return _row_to_doc(row)

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_path)


def _checksum(values: Mapping[str, Any]) -> str:
    payload = canonical_json(values) or "{}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _unsafe_keys(values: Mapping[str, Any]) -> set[str]:
    return {key for key in values if key.upper() in _UNSAFE_KEYS or "SECRET" in key.upper()}


def _row_to_doc(row: Any) -> RuntimeConfigDocument | None:
    if not row:
        return None
    return RuntimeConfigDocument(
        namespace=row[0],
        version=int(row[1]),
        parent_version=row[2],
        values=decode_json_object(row[3]),
        checksum=row[4],
    )


def _config_diff(before: RuntimeConfigDocument | None, after: RuntimeConfigDocument) -> ConfigDiff:
    before_values = before.values if before else {}
    keys = set(before_values) | set(after.values)
    changed = tuple(sorted(key for key in keys if before_values.get(key) != after.values.get(key)))
    return ConfigDiff(
        namespace=after.namespace,
        before_version=before.version if before else None,
        after_version=after.version,
        changed_keys=changed,
        unsafe_keys=tuple(sorted(_unsafe_keys(after.values))),
    )

