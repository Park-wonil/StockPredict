"""Disaster recovery toolkit for SQLite-backed execution state."""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from src.execution.reliability.sqlite import connect_sqlite


@dataclass(frozen=True)
class BackupArtifact:
    source_db: Path
    backup_path: Path
    sha256: str
    created_at: str


@dataclass(frozen=True)
class RestoreValidationReport:
    valid: bool
    detail: str
    replay_count: int = 0
    latest_seq: int = 0


class DisasterRecoveryToolkit:
    def __init__(self, db_path: Path, backup_dir: Path) -> None:
        self._db_path = db_path
        self._backup_dir = backup_dir

    def snapshot_backup(self) -> BackupArtifact:
        self._backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = self._backup_dir / f"trading-{stamp}.db"
        with sqlite3.connect(self._db_path) as src, sqlite3.connect(backup_path) as dst:
            src.backup(dst)
        sha = _sha256_file(backup_path)
        self._write_lineage(backup_path, sha)
        return BackupArtifact(
            source_db=self._db_path,
            backup_path=backup_path,
            sha256=sha,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    def restore_snapshot(self, artifact: BackupArtifact, restore_path: Path) -> RestoreValidationReport:
        if _sha256_file(artifact.backup_path) != artifact.sha256:
            return RestoreValidationReport(valid=False, detail="backup checksum mismatch")
        shutil.copy2(artifact.backup_path, restore_path)
        return BackupRestoreValidator(restore_path).verify_restore(expected_sha256=artifact.sha256)

    def replay_rebuild(self, target_db: Path) -> RestoreValidationReport:
        """Rebuild minimal replay DB from broker_event_journal rows."""
        with connect_sqlite(self._db_path) as src, connect_sqlite(target_db) as dst:
            dst.executescript(
                """
                CREATE TABLE IF NOT EXISTS broker_event_journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    seq_id INTEGER NOT NULL UNIQUE,
                    event_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    order_no TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    side TEXT NOT NULL,
                    filled_qty INTEGER NOT NULL,
                    avg_fill_price REAL NOT NULL,
                    raw_payload TEXT,
                    is_backfill INTEGER NOT NULL DEFAULT 0,
                    journaled_at TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1
                );
                """
            )
            rows = src.execute(
                """
                SELECT seq_id,event_id,event_type,order_no,ticker,side,filled_qty,avg_fill_price,
                       raw_payload,is_backfill,journaled_at,schema_version
                FROM broker_event_journal ORDER BY seq_id ASC
                """
            ).fetchall()
            dst.executemany(
                """
                INSERT OR IGNORE INTO broker_event_journal
                (seq_id,event_id,event_type,order_no,ticker,side,filled_qty,avg_fill_price,
                 raw_payload,is_backfill,journaled_at,schema_version)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )
            dst.commit()
        return BackupRestoreValidator(target_db).verify_replay_consistency()

    def corruption_detected(self, db_path: Path | None = None) -> bool:
        target = db_path or self._db_path
        try:
            with sqlite3.connect(target) as conn:
                return conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        except Exception:
            return True

    def cold_start_recovery(self, restore_path: Path) -> RestoreValidationReport:
        return BackupRestoreValidator(restore_path).verify_restore()

    def _write_lineage(self, backup_path: Path, sha: str) -> None:
        lineage = self._backup_dir / "backup_lineage.jsonl"
        lineage.write_text(
            (lineage.read_text() if lineage.exists() else "")
            + f'{{"backup":"{backup_path.name}","sha256":"{sha}","created_at":"{datetime.now(timezone.utc).isoformat()}"}}\n'
        )


class BackupRestoreValidator:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def verify_restore(self, expected_sha256: str | None = None) -> RestoreValidationReport:
        if expected_sha256 and _sha256_file(self._db_path) != expected_sha256:
            return RestoreValidationReport(valid=False, detail="snapshot integrity mismatch")
        if self._corrupt():
            return RestoreValidationReport(valid=False, detail="sqlite corruption detected")
        return self.verify_replay_consistency()

    def verify_replay_consistency(self) -> RestoreValidationReport:
        try:
            with sqlite3.connect(self._db_path) as conn:
                row = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(seq_id),0), COUNT(DISTINCT event_id) FROM broker_event_journal"
                ).fetchone()
                gaps = conn.execute(
                    """
                    SELECT COUNT(*) FROM (
                        SELECT seq_id - LAG(seq_id) OVER (ORDER BY seq_id) AS gap
                        FROM broker_event_journal
                    ) WHERE gap > 1
                    """
                ).fetchone()[0]
        except Exception as exc:
            return RestoreValidationReport(valid=False, detail=str(exc))
        count, latest, distinct_events = int(row[0]), int(row[1]), int(row[2])
        if count != distinct_events:
            return RestoreValidationReport(False, "duplicate event_id after restore", count, latest)
        if gaps:
            return RestoreValidationReport(False, f"replay seq gaps={gaps}", count, latest)
        return RestoreValidationReport(True, "ok", count, latest)

    def _corrupt(self) -> bool:
        try:
            with sqlite3.connect(self._db_path) as conn:
                return conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        except Exception:
            return True


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

