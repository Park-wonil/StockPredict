"""FillEventDeduplicator — 브로커 체결 이벤트 중복 제거.

중복 발생 시나리오:
  1. 동일 체결이 여러 폴링 사이클에서 반복 수신 (polling diff가 정상 차단하지만 race 가능)
  2. ReconnectGapRecovery backfill + 폴링 결과 중복
  3. reconcile_date() 호출로 주입된 synthetic fill vs 실제 stream fill
  4. 브로커 재전송으로 동일 order_no + qty가 두 번 도착

중복 판단 기준:
  - Primary key: (order_no, filled_qty, price_bucket)  ← price_bucket = floor(price / 10) * 10
  - Secondary key: event_id (UUID — 같은 이벤트 객체가 두 경로로 도착하는 경우)

영속성:
  - 인메모리 set: 빠른 경로 (O(1))
  - SQLite fill_dedup_seen 테이블: 프로세스 재시작 후 24h 보호

TTL: 24h — 당일 체결만 중복 대상. 장 마감 후 자동 만료.
"""
from __future__ import annotations

import logging
import sqlite3
import time
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.execution.stream.broker_event_stream import BrokerEvent

_log = logging.getLogger("execution.stream.fill_deduplicator")

_TTL_SEC = 86400.0           # 24h
_PRICE_BUCKET_SIZE = 10      # 호가 반올림 허용 오차 (원 단위)
_DB_PATH = Path(__file__).resolve().parents[4] / "data" / "trading.db"


def _price_bucket(price: float) -> int:
    """가격을 10원 단위로 버킷화 — 호가 단위 반올림 오차 흡수."""
    return int(price / _PRICE_BUCKET_SIZE)


def _make_key(order_no: str, filled_qty: int, avg_fill_price: float) -> str:
    return f"{order_no}:{filled_qty}:{_price_bucket(avg_fill_price)}"


class FillEventDeduplicator:
    """브로커 체결 이벤트 중복 제거. Thread-safe.

    사용법:
        dedup = FillEventDeduplicator()
        dedup.init()

        def my_handler(event: BrokerEvent):
            if dedup.is_duplicate(event):
                return
            dedup.mark_seen(event)
            process(event)
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        # (composite_key → seen_at_monotonic) 인메모리 캐시
        self._seen_keys: dict[str, float] = {}
        self._seen_event_ids: dict[str, float] = {}
        self._dup_count = 0
        self._accept_count = 0

    def init(self) -> None:
        """테이블 생성 + 오늘자 기존 레코드 인메모리 로드."""
        self._ensure_table()
        self._load_today()

    def _ensure_table(self) -> None:
        with sqlite3.connect(str(self._db_path)) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS fill_dedup_seen (
                    composite_key TEXT NOT NULL,
                    event_id      TEXT NOT NULL,
                    order_no      TEXT NOT NULL,
                    seen_at       TEXT NOT NULL,
                    PRIMARY KEY (composite_key)
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fds_seen_at ON fill_dedup_seen(seen_at)"
            )
            conn.commit()

    def _load_today(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        now_mono = time.monotonic()
        try:
            with sqlite3.connect(str(self._db_path)) as conn:
                rows = conn.execute(
                    "SELECT composite_key, event_id FROM fill_dedup_seen WHERE seen_at >= ?",
                    (today,),
                ).fetchall()
            with self._lock:
                for composite_key, event_id in rows:
                    self._seen_keys[composite_key] = now_mono
                    self._seen_event_ids[event_id] = now_mono
            _log.info("[DEDUP] 오늘자 %d건 로드", len(rows))
        except Exception as e:
            _log.error("[DEDUP] 초기 로드 실패: %s", e)

    def is_duplicate(self, event: BrokerEvent) -> bool:
        """True이면 이미 처리한 이벤트 — 무시해야 함."""
        self._prune_expired()
        composite_key = _make_key(event.order_no, event.filled_qty, event.avg_fill_price)
        with self._lock:
            if event.event_id in self._seen_event_ids:
                _log.debug("[DEDUP] event_id 중복 %s", event.event_id)
                self._dup_count += 1
                return True
            if composite_key in self._seen_keys:
                _log.debug("[DEDUP] composite_key 중복 %s", composite_key)
                self._dup_count += 1
                return True
        return False

    def mark_seen(self, event: BrokerEvent) -> None:
        """이벤트를 처리 완료로 기록 (인메모리 + DB)."""
        composite_key = _make_key(event.order_no, event.filled_qty, event.avg_fill_price)
        now_mono = time.monotonic()
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._lock:
            self._seen_keys[composite_key] = now_mono
            self._seen_event_ids[event.event_id] = now_mono
            self._accept_count += 1

        try:
            with sqlite3.connect(str(self._db_path)) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO fill_dedup_seen (composite_key, event_id, order_no, seen_at) "
                    "VALUES (?, ?, ?, ?)",
                    (composite_key, event.event_id, event.order_no, now_iso),
                )
                conn.commit()
        except Exception as e:
            _log.error("[DEDUP] DB 기록 실패 %s: %s", event.order_no, e)

    def _prune_expired(self) -> None:
        cutoff = time.monotonic() - _TTL_SEC
        with self._lock:
            expired_keys = [k for k, ts in self._seen_keys.items() if ts < cutoff]
            for k in expired_keys:
                del self._seen_keys[k]
            expired_ids = [k for k, ts in self._seen_event_ids.items() if ts < cutoff]
            for k in expired_ids:
                del self._seen_event_ids[k]

    def prune_db_old(self) -> int:
        """DB에서 오래된 레코드 삭제 (EOD cleanup). 반환값: 삭제 건수."""
        cutoff = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        try:
            with sqlite3.connect(str(self._db_path)) as conn:
                cur = conn.execute(
                    "DELETE FROM fill_dedup_seen WHERE seen_at < ?", (cutoff,)
                )
                conn.commit()
                return cur.rowcount
        except Exception as e:
            _log.error("[DEDUP] DB prune 실패: %s", e)
            return 0

    def stats(self) -> dict:
        with self._lock:
            return {
                "cached_keys": len(self._seen_keys),
                "cached_event_ids": len(self._seen_event_ids),
                "dup_count": self._dup_count,
                "accept_count": self._accept_count,
            }
