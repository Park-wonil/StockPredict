"""ResearchGovernanceEngine — experiment registry + validation lifecycle + audit trail.

State machine (forward-only, no rollback):
  REGISTERED → VALIDATING → LEAKAGE_CHECKED → WF_VALIDATED
             → OOS_TRACKED → APPROVED | REJECTED | RETIRED

모든 상태 전환은 experiment_audit 테이블에 append-only 기록된다.
실험 ID는 UUID4 — 충돌 불가.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

# 유효 상태 전환 맵 (from → set of valid to)
_VALID_TRANSITIONS: dict[str, set[str]] = {
    "REGISTERED":      {"VALIDATING", "REJECTED"},
    "VALIDATING":      {"LEAKAGE_CHECKED", "REJECTED"},
    "LEAKAGE_CHECKED": {"WF_VALIDATED", "REJECTED"},
    "WF_VALIDATED":    {"OOS_TRACKED", "REJECTED"},
    "OOS_TRACKED":     {"APPROVED", "REJECTED"},
    "APPROVED":        {"RETIRED"},
    "REJECTED":        set(),
    "RETIRED":         set(),
}


@dataclass
class ExperimentRecord:
    experiment_id: str
    strategy_name: str
    status: str
    dataset_hash: str
    param_hash: str
    feature_hash: Optional[str]
    code_hash: Optional[str]
    parent_experiment_id: Optional[str]
    registered_at: str
    last_updated_at: str


@dataclass
class AuditEntry:
    experiment_id: str
    event_type: str
    old_status: Optional[str]
    new_status: Optional[str]
    actor: str
    detail: Optional[str]
    occurred_at: str


class ResearchGovernanceEngine:
    """실험 등록·상태 관리·감사 추적 중앙 엔진.

    사용법:
        engine = ResearchGovernanceEngine()
        engine.init()
        exp = engine.register_experiment("gapdown_rsi", params, dataset_hash, param_hash)
        engine.submit_for_validation(exp.experiment_id)
        # ... leakage audit, walk-forward 완료 후:
        engine.transition(exp.experiment_id, "LEAKAGE_CHECKED", actor="leakage_audit")
        engine.transition(exp.experiment_id, "WF_VALIDATED", actor="walk_forward_validator")
        engine.transition(exp.experiment_id, "OOS_TRACKED", actor="oos_tracker")
        engine.approve(exp.experiment_id, approver="quant_lead", notes="OOS Sharpe 0.82")
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db = db_path

    def init(self) -> None:
        """테이블 생성 (migration 없이 직접 초기화). alembic upgrade 008 대체."""
        with self._rw() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS experiments (
                    experiment_id       TEXT PRIMARY KEY,
                    strategy_name       TEXT NOT NULL,
                    status              TEXT NOT NULL DEFAULT 'REGISTERED',
                    dataset_hash        TEXT NOT NULL,
                    param_hash          TEXT NOT NULL,
                    feature_hash        TEXT,
                    code_hash           TEXT,
                    parent_experiment_id TEXT,
                    registered_at       TEXT NOT NULL,
                    last_updated_at     TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_exp_strategy
                    ON experiments(strategy_name, status);

                CREATE TABLE IF NOT EXISTS experiment_audit (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_id   TEXT NOT NULL,
                    event_type      TEXT NOT NULL,
                    old_status      TEXT,
                    new_status      TEXT,
                    actor           TEXT,
                    detail          TEXT,
                    occurred_at     TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_exp
                    ON experiment_audit(experiment_id);
            """)

    def register_experiment(
        self,
        strategy_name: str,
        dataset_hash: str,
        param_hash: str,
        feature_hash: Optional[str] = None,
        code_hash: Optional[str] = None,
        parent_experiment_id: Optional[str] = None,
    ) -> ExperimentRecord:
        now = _now_iso()
        eid = str(uuid.uuid4())
        rec = ExperimentRecord(
            experiment_id=eid,
            strategy_name=strategy_name,
            status="REGISTERED",
            dataset_hash=dataset_hash,
            param_hash=param_hash,
            feature_hash=feature_hash,
            code_hash=code_hash,
            parent_experiment_id=parent_experiment_id,
            registered_at=now,
            last_updated_at=now,
        )
        with self._rw() as conn:
            conn.execute(
                "INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?,?)",
                (eid, strategy_name, "REGISTERED", dataset_hash, param_hash,
                 feature_hash, code_hash, parent_experiment_id, now, now),
            )
            self._log_audit(conn, eid, "REGISTERED", None, "REGISTERED",
                            "system", f"strategy={strategy_name}", now)
        return rec

    def submit_for_validation(self, experiment_id: str) -> None:
        self.transition(experiment_id, "VALIDATING", actor="system")

    def transition(
        self,
        experiment_id: str,
        new_status: str,
        actor: str = "system",
        detail: Optional[str] = None,
    ) -> None:
        with self._rw() as conn:
            row = conn.execute(
                "SELECT status FROM experiments WHERE experiment_id=?",
                (experiment_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"experiment {experiment_id} not found")
            old_status = row[0]
            if new_status not in _VALID_TRANSITIONS.get(old_status, set()):
                raise ValueError(
                    f"invalid transition {old_status} → {new_status} "
                    f"for experiment {experiment_id}"
                )
            now = _now_iso()
            conn.execute(
                "UPDATE experiments SET status=?, last_updated_at=? "
                "WHERE experiment_id=?",
                (new_status, now, experiment_id),
            )
            self._log_audit(conn, experiment_id, "STATUS_CHANGE",
                            old_status, new_status, actor, detail, now)

    def approve(
        self,
        experiment_id: str,
        approver: str,
        notes: Optional[str] = None,
    ) -> None:
        detail = f"approver={approver}" + (f" notes={notes}" if notes else "")
        self.transition(experiment_id, "APPROVED", actor=approver, detail=detail)

    def reject(
        self,
        experiment_id: str,
        reasons: list[str],
        actor: str = "system",
    ) -> None:
        detail = json.dumps(reasons, ensure_ascii=False)
        self.transition(experiment_id, "REJECTED", actor=actor, detail=detail)

    def retire(self, experiment_id: str, actor: str = "system") -> None:
        self.transition(experiment_id, "RETIRED", actor=actor)

    def get_experiment(self, experiment_id: str) -> ExperimentRecord:
        with self._ro() as conn:
            row = conn.execute(
                "SELECT experiment_id,strategy_name,status,dataset_hash,param_hash,"
                "feature_hash,code_hash,parent_experiment_id,registered_at,last_updated_at "
                "FROM experiments WHERE experiment_id=?",
                (experiment_id,),
            ).fetchone()
        if row is None:
            raise KeyError(experiment_id)
        return ExperimentRecord(*row)

    def list_experiments(
        self,
        strategy_name: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[ExperimentRecord]:
        clauses, params = [], []
        if strategy_name:
            clauses.append("strategy_name=?")
            params.append(strategy_name)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._ro() as conn:
            rows = conn.execute(
                f"SELECT experiment_id,strategy_name,status,dataset_hash,param_hash,"
                f"feature_hash,code_hash,parent_experiment_id,registered_at,last_updated_at "
                f"FROM experiments {where} ORDER BY registered_at DESC",
                params,
            ).fetchall()
        return [ExperimentRecord(*r) for r in rows]

    def audit_log(self, experiment_id: str) -> list[AuditEntry]:
        with self._ro() as conn:
            rows = conn.execute(
                "SELECT experiment_id,event_type,old_status,new_status,actor,detail,occurred_at "
                "FROM experiment_audit WHERE experiment_id=? ORDER BY id",
                (experiment_id,),
            ).fetchall()
        return [AuditEntry(*r) for r in rows]

    def _log_audit(
        self,
        conn: sqlite3.Connection,
        experiment_id: str,
        event_type: str,
        old_status: Optional[str],
        new_status: Optional[str],
        actor: str,
        detail: Optional[str],
        occurred_at: str,
    ) -> None:
        conn.execute(
            "INSERT INTO experiment_audit "
            "(experiment_id,event_type,old_status,new_status,actor,detail,occurred_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (experiment_id, event_type, old_status, new_status, actor, detail, occurred_at),
        )

    def _ro(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
