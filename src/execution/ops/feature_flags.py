"""Runtime feature flags with immutable audit."""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.execution.ops.audit import ImmutableOperationalAudit
from src.execution.reliability.sqlite import connect_sqlite, immediate_transaction, sqlite_retry
from src.execution.reliability.validation import canonical_json, decode_json_object

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"
FlagState = Literal["ENABLED", "DISABLED", "SHADOW"]


class FeatureFlagConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    state: FlagState = "DISABLED"
    rollout_percentage: int = Field(default=0, ge=0, le=100)
    emergency_disabled: bool = False
    runtime_override: dict[str, Any] = Field(default_factory=dict)
    owner: str = Field(default="ops", min_length=1, max_length=128)
    version: int = Field(default=1, ge=1)

    @field_validator("rollout_percentage")
    @classmethod
    def _shadow_rollout_ok(cls, value: int) -> int:
        return value


@dataclass(frozen=True)
class FeatureFlagDecision:
    name: str
    enabled: bool
    shadow: bool
    reason: str
    version: int


class RuntimeFeatureFlagSystem:
    """Control layer for feature gates.

    This module only answers whether a named runtime control is active. Callers
    decide how to use the answer; no execution semantics are encoded here.
    """

    def __init__(
        self,
        db_path: Path = _DB_PATH,
        *,
        audit: ImmutableOperationalAudit | None = None,
    ) -> None:
        self._db_path = db_path
        self._audit = audit or ImmutableOperationalAudit(db_path)

    def init(self) -> None:
        self._audit.init()
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runtime_feature_flags (
                    name TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    rollout_percentage INTEGER NOT NULL,
                    emergency_disabled INTEGER NOT NULL DEFAULT 0,
                    runtime_override TEXT,
                    owner TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def set_flag(
        self,
        config: FeatureFlagConfig,
        *,
        operator: str,
        reason: str,
        rollback_of: str | None = None,
    ) -> None:
        validated = FeatureFlagConfig.model_validate(config)
        before = self.get_flag(validated.name)
        now = datetime.now(timezone.utc).isoformat()

        def _write() -> None:
            with self._connect() as conn:
                with immediate_transaction(conn):
                    conn.execute(
                        """
                        INSERT INTO runtime_feature_flags
                        (name,state,rollout_percentage,emergency_disabled,runtime_override,
                         owner,version,updated_at)
                        VALUES (?,?,?,?,?,?,?,?)
                        ON CONFLICT(name) DO UPDATE SET
                            state=excluded.state,
                            rollout_percentage=excluded.rollout_percentage,
                            emergency_disabled=excluded.emergency_disabled,
                            runtime_override=excluded.runtime_override,
                            owner=excluded.owner,
                            version=runtime_feature_flags.version + 1,
                            updated_at=excluded.updated_at
                        """,
                        (
                            validated.name,
                            validated.state,
                            validated.rollout_percentage,
                            1 if validated.emergency_disabled else 0,
                            canonical_json(validated.runtime_override),
                            validated.owner,
                            validated.version,
                            now,
                        ),
                    )

        sqlite_retry(_write)
        after = self.get_flag(validated.name)
        self._audit.record(
            event_type="FEATURE_FLAG_CHANGED",
            operator=operator,
            target=f"feature_flag:{validated.name}",
            before=before.model_dump() if before else {},
            after=after.model_dump() if after else {},
            reason=reason,
            rollback_of=rollback_of,
        )

    def emergency_disable(self, name: str, *, operator: str, reason: str) -> None:
        current = self.get_flag(name) or FeatureFlagConfig(name=name)
        self.set_flag(
            current.model_copy(update={"emergency_disabled": True, "state": "DISABLED"}),
            operator=operator,
            reason=reason,
        )

    def evaluate(self, name: str, *, subject_key: str) -> FeatureFlagDecision:
        flag = self.get_flag(name)
        if flag is None:
            return FeatureFlagDecision(name=name, enabled=False, shadow=False, reason="missing", version=0)
        if flag.emergency_disabled:
            return FeatureFlagDecision(
                name=name, enabled=False, shadow=False, reason="emergency_disabled", version=flag.version
            )
        if flag.state == "SHADOW":
            return FeatureFlagDecision(name=name, enabled=False, shadow=True, reason="shadow", version=flag.version)
        if flag.state == "DISABLED":
            return FeatureFlagDecision(name=name, enabled=False, shadow=False, reason="disabled", version=flag.version)
        bucket = _stable_bucket(name, subject_key)
        enabled = bucket < flag.rollout_percentage
        return FeatureFlagDecision(
            name=name,
            enabled=enabled,
            shadow=False,
            reason=f"rollout:{flag.rollout_percentage}:bucket:{bucket}",
            version=flag.version,
        )

    def get_flag(self, name: str) -> FeatureFlagConfig | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT name,state,rollout_percentage,emergency_disabled,runtime_override,owner,version
                FROM runtime_feature_flags WHERE name = ?
                """,
                (name,),
            ).fetchone()
        if not row:
            return None
        return FeatureFlagConfig(
            name=row[0],
            state=row[1],
            rollout_percentage=int(row[2]),
            emergency_disabled=bool(row[3]),
            runtime_override=decode_json_object(row[4]),
            owner=row[5],
            version=int(row[6]),
        )

    def drift_hash(self) -> str:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT name,state,rollout_percentage,emergency_disabled,runtime_override,owner,version "
                "FROM runtime_feature_flags ORDER BY name"
            ).fetchall()
        payload = [tuple(row) for row in rows]
        return hashlib.sha256(repr(payload).encode("utf-8")).hexdigest()

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_path)


def _stable_bucket(name: str, subject_key: str) -> int:
    digest = hashlib.sha256(f"{name}:{subject_key}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100

