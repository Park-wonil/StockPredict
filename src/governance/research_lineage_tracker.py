"""ResearchLineageTracker — 데이터셋·파라미터·코드 lineage 추적 및 재현성 보장.

hash 계산:
  - dataset_hash: sorted(tickers) + start + end + provider → SHA-256
  - param_hash:   canonical JSON of params_dict → SHA-256
  - feature_hash: sorted column names + dtypes + shape → SHA-256
  - code_hash:    strategy class __qualname__ + inspect.getsource → SHA-256

동일 dataset_hash + param_hash인 실험이 이미 존재하면
replay_equivalent를 반환하여 중복 실험을 방지.

DB: research_lineage 테이블 (migration 008)
"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"


@dataclass
class LineageRecord:
    id: int
    experiment_id: str
    parent_experiment_id: Optional[str]
    dataset_hash: str
    feature_hash: Optional[str]
    param_hash: str
    code_hash: Optional[str]
    created_at: str


@dataclass
class LineageChain:
    root_experiment_id: str
    chain: list[LineageRecord]       # 오래된 것부터 순서대로

    @property
    def depth(self) -> int:
        return len(self.chain)

    def hashes_at(self, experiment_id: str) -> Optional[LineageRecord]:
        for rec in self.chain:
            if rec.experiment_id == experiment_id:
                return rec
        return None


class ResearchLineageTracker:
    """실험 lineage 기록 및 재현성 검증.

    사용법:
        tracker = ResearchLineageTracker()
        tracker.init()

        dataset_hash = tracker.compute_dataset_hash(
            tickers=["005930","000660"],
            start="2020-01-01", end="2023-12-31",
            provider="pykrx",
        )
        param_hash = tracker.compute_param_hash({"gap_threshold": -2.0, "rsi": 30})

        # 같은 실험이 이미 있으면 재사용
        existing = tracker.find_replay_equivalent(dataset_hash, param_hash)
        if existing:
            print(f"replay: {existing}")
        else:
            tracker.record_lineage(experiment_id, dataset_hash, param_hash)
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db = db_path

    def init(self) -> None:
        with self._rw() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS research_lineage (
                    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_id        TEXT NOT NULL,
                    parent_experiment_id TEXT,
                    dataset_hash         TEXT NOT NULL,
                    feature_hash         TEXT,
                    param_hash           TEXT NOT NULL,
                    code_hash            TEXT,
                    created_at           TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_lineage_exp
                    ON research_lineage(experiment_id);
                CREATE INDEX IF NOT EXISTS idx_lineage_hash
                    ON research_lineage(dataset_hash, param_hash);
            """)

    def compute_dataset_hash(
        self,
        tickers: list[str],
        start: str,
        end: str,
        provider: str = "pykrx",
    ) -> str:
        """데이터셋 식별 해시. 입력이 같으면 항상 같은 해시 반환."""
        canonical = json.dumps({
            "tickers": sorted(tickers),
            "start": start,
            "end": end,
            "provider": provider,
        }, sort_keys=True, ensure_ascii=False)
        return _sha256(canonical)

    def compute_param_hash(self, params: dict[str, Any]) -> str:
        """파라미터 dict canonical JSON → SHA-256."""
        canonical = json.dumps(params, sort_keys=True, ensure_ascii=False, default=str)
        return _sha256(canonical)

    def compute_feature_hash(self, features: pd.DataFrame) -> str:
        """feature DataFrame 구조 해시 (컬럼명 + dtype + shape).

        데이터 값 자체는 해시하지 않음 — 구조 변경만 감지.
        """
        schema = {
            "columns": sorted(features.columns.tolist()),
            "dtypes": {col: str(dtype) for col, dtype in features.dtypes.items()},
            "shape": list(features.shape),
        }
        canonical = json.dumps(schema, sort_keys=True)
        return _sha256(canonical)

    def compute_code_hash(self, strategy_class: type) -> str:
        """전략 클래스 소스코드 SHA-256. 코드 변경 추적."""
        try:
            source = inspect.getsource(strategy_class)
        except (OSError, TypeError):
            source = strategy_class.__qualname__
        key = f"{strategy_class.__module__}.{strategy_class.__qualname__}:{source}"
        return _sha256(key)

    def record_lineage(
        self,
        experiment_id: str,
        dataset_hash: str,
        param_hash: str,
        feature_hash: Optional[str] = None,
        code_hash: Optional[str] = None,
        parent_experiment_id: Optional[str] = None,
    ) -> LineageRecord:
        now = datetime.now(timezone.utc).isoformat()
        with self._rw() as conn:
            conn.execute(
                "INSERT INTO research_lineage "
                "(experiment_id,parent_experiment_id,dataset_hash,feature_hash,"
                "param_hash,code_hash,created_at) VALUES (?,?,?,?,?,?,?)",
                (experiment_id, parent_experiment_id, dataset_hash,
                 feature_hash, param_hash, code_hash, now),
            )
            row_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        return LineageRecord(
            id=row_id, experiment_id=experiment_id,
            parent_experiment_id=parent_experiment_id,
            dataset_hash=dataset_hash, feature_hash=feature_hash,
            param_hash=param_hash, code_hash=code_hash, created_at=now,
        )

    def find_replay_equivalent(
        self,
        dataset_hash: str,
        param_hash: str,
    ) -> Optional[str]:
        """동일 dataset_hash + param_hash인 기존 experiment_id 반환.

        None이면 신규 실험. 재현 가능한 중복 실험 방지에 사용.
        """
        try:
            with self._ro() as conn:
                row = conn.execute(
                    "SELECT experiment_id FROM research_lineage "
                    "WHERE dataset_hash=? AND param_hash=? "
                    "ORDER BY created_at ASC LIMIT 1",
                    (dataset_hash, param_hash),
                ).fetchone()
        except Exception:
            return None
        return row[0] if row else None

    def get_lineage_chain(self, experiment_id: str) -> LineageChain:
        """실험 lineage 전체 체인 (root까지) 조회."""
        chain: list[LineageRecord] = []
        current_id: Optional[str] = experiment_id

        visited: set[str] = set()
        while current_id and current_id not in visited:
            visited.add(current_id)
            rec = self._get_one(current_id)
            if rec is None:
                break
            chain.insert(0, rec)   # 오래된 것을 앞에
            current_id = rec.parent_experiment_id

        root = chain[0].experiment_id if chain else experiment_id
        return LineageChain(root_experiment_id=root, chain=chain)

    def verify_replay(
        self,
        experiment_id: str,
        dataset_hash: str,
        param_hash: str,
        code_hash: Optional[str] = None,
    ) -> bool:
        """기록된 lineage와 현재 해시 비교. True이면 재현 가능."""
        rec = self._get_one(experiment_id)
        if rec is None:
            return False
        if rec.dataset_hash != dataset_hash or rec.param_hash != param_hash:
            return False
        if code_hash and rec.code_hash and rec.code_hash != code_hash:
            return False
        return True

    def list_experiments_by_dataset(self, dataset_hash: str) -> list[str]:
        """동일 데이터셋 해시로 실행된 모든 실험 ID 목록."""
        try:
            with self._ro() as conn:
                rows = conn.execute(
                    "SELECT DISTINCT experiment_id FROM research_lineage "
                    "WHERE dataset_hash=? ORDER BY created_at",
                    (dataset_hash,),
                ).fetchall()
        except Exception:
            return []
        return [r[0] for r in rows]

    def _get_one(self, experiment_id: str) -> Optional[LineageRecord]:
        try:
            with self._ro() as conn:
                row = conn.execute(
                    "SELECT id,experiment_id,parent_experiment_id,dataset_hash,"
                    "feature_hash,param_hash,code_hash,created_at "
                    "FROM research_lineage WHERE experiment_id=? ORDER BY id ASC LIMIT 1",
                    (experiment_id,),
                ).fetchone()
        except Exception:
            return None
        if row is None:
            return None
        return LineageRecord(*row)

    def _ro(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _rw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
