"""EventReplayJournal — 브로커 이벤트 append-only 원장.

모든 브로커 이벤트의 원본(raw_payload)과 정규화된 형태를 영속 저장.
재시작 후 재생, 감사, consistency audit의 기반.

설계 원칙:
  - Append-only: INSERT만, UPDATE/DELETE 없음
  - seq_id: BrokerEvent.seq (프로세스 단위 단조, DB 내에서는 PRIMARY KEY로 고유성 보장)
  - 커서: journal_cursor 테이블에 (cursor_name, last_seq_id) 저장
  - 재생: replay_from(seq_id) → generator (메모리 효율)
  - DB: data/trading.db 공유 (별도 DB 파일 불필요)
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.reliability.sqlite import connect_sqlite, immediate_transaction, sqlite_retry, verify_wal
from src.execution.reliability.validation import (
    ReplayEventDict,
    canonical_json,
    decode_json_object,
    validate_broker_event,
    validate_replay_event,
)

_log = logging.getLogger("execution.stream.event_journal")

_DB_PATH = Path(__file__).resolve().parents[4] / "data" / "trading.db"
_SCHEMA_VERSION = 1


class EventReplayJournal:
    """Append-only 이벤트 원장. Thread-safe.

    사용법:
        journal = EventReplayJournal()
        journal.init()

        def journal_handler(event: BrokerEvent):
            journal.append(event)

        stream.add_handler(journal_handler)

        # 재생
        for entry in journal.replay_from(last_seq):
            process(entry)
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._append_count = 0

    def init(self) -> None:
        """테이블 생성 (멱등). 애플리케이션 시작 시 1회 호출."""
        with self._connect() as conn:
            verify_wal(conn)
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS broker_event_journal (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    seq_id       INTEGER NOT NULL UNIQUE,
                    event_id     TEXT    NOT NULL UNIQUE,
                    event_type   TEXT    NOT NULL,
                    order_no     TEXT    NOT NULL,
                    ticker       TEXT    NOT NULL,
                    side         TEXT    NOT NULL,
                    filled_qty   INTEGER NOT NULL,
                    avg_fill_price REAL  NOT NULL,
                    raw_payload  TEXT,
                    is_backfill  INTEGER NOT NULL DEFAULT 0,
                    journaled_at TEXT    NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_bej_order_no
                    ON broker_event_journal(order_no);
                CREATE INDEX IF NOT EXISTS idx_bej_journaled_at
                    ON broker_event_journal(journaled_at);
                CREATE INDEX IF NOT EXISTS idx_bej_seq_id
                    ON broker_event_journal(seq_id);

                CREATE TABLE IF NOT EXISTS journal_cursor (
                    cursor_name TEXT PRIMARY KEY,
                    last_seq_id INTEGER NOT NULL DEFAULT 0,
                    updated_at  TEXT    NOT NULL
                );
            """)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(broker_event_journal)").fetchall()}
            if "schema_version" not in cols:
                conn.execute(
                    "ALTER TABLE broker_event_journal "
                    "ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1"
                )

    def append(self, event: BrokerEvent) -> bool:
        """이벤트를 원장에 기록. 중복(UNIQUE constraint)이면 False 반환."""
        now = datetime.now(timezone.utc).isoformat()
        try:
            valid = validate_broker_event(event)
            with self._lock:
                def _write() -> int:
                    with self._connect() as conn:
                        with immediate_transaction(conn):
                            cur = conn.execute(
                                """
                                INSERT OR IGNORE INTO broker_event_journal
                                (seq_id, event_id, event_type, order_no, ticker, side,
                                 filled_qty, avg_fill_price, raw_payload, is_backfill, journaled_at,
                                 schema_version)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    valid.seq,
                                    valid.event_id,
                                    valid.event_type,
                                    valid.order_no,
                                    valid.ticker,
                                    valid.side,
                                    valid.filled_qty,
                                    valid.avg_fill_price,
                                    canonical_json(valid.raw_payload),
                                    1 if valid.is_backfill else 0,
                                    now,
                                    _SCHEMA_VERSION,
                                ),
                            )
                            return cur.rowcount
                inserted = sqlite_retry(_write)
                if inserted == 0:
                    return False
                self._append_count += 1
                return True
        except Exception as e:
            _log.error("[JOURNAL] append 실패 seq=%d order_no=%s: %s",
                       event.seq, event.order_no, e)
            return False

    def advance_cursor(self, cursor_name: str, seq_id: int) -> None:
        """커서를 seq_id까지 전진. last_seq_id보다 작으면 무시."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            def _write() -> None:
                with self._connect() as conn:
                    with immediate_transaction(conn):
                        conn.execute(
                            """
                            INSERT INTO journal_cursor (cursor_name, last_seq_id, updated_at)
                            VALUES (?, ?, ?)
                            ON CONFLICT(cursor_name) DO UPDATE SET
                                last_seq_id = CASE WHEN excluded.last_seq_id > last_seq_id
                                                  THEN excluded.last_seq_id
                                                  ELSE last_seq_id END,
                                updated_at  = excluded.updated_at
                            """,
                            (cursor_name, seq_id, now),
                        )
            sqlite_retry(_write)

    def get_cursor(self, cursor_name: str) -> int:
        """커서 위치 반환. 없으면 0."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_seq_id FROM journal_cursor WHERE cursor_name = ?",
                (cursor_name,),
            ).fetchone()
        return row[0] if row else 0

    def replay_from(self, seq_id: int, limit: int = 10_000) -> Iterator[ReplayEventDict]:
        """seq_id 이후 이벤트를 순서대로 생성. 메모리 효율을 위해 generator."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT seq_id, event_id, event_type, order_no, ticker, side,
                       filled_qty, avg_fill_price, raw_payload, is_backfill, journaled_at,
                       schema_version
                FROM broker_event_journal
                WHERE seq_id > ?
                ORDER BY seq_id ASC
                LIMIT ?
                """,
                (seq_id, limit),
            ).fetchall()
        for row in rows:
            yield validate_replay_event({
                "seq_id": row[0],
                "event_id": row[1],
                "event_type": row[2],
                "order_no": row[3],
                "ticker": row[4],
                "side": row[5],
                "filled_qty": row[6],
                "avg_fill_price": row[7],
                "raw_payload": decode_json_object(row[8]),
                "is_backfill": bool(row[9]),
                "journaled_at": row[10],
                "schema_version": row[11] if len(row) > 11 else 1,
            })

    def replay_order(self, order_no: str) -> list[dict[str, Any]]:
        """특정 order_no의 모든 이벤트 반환."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT seq_id, event_id, event_type, ticker, side,
                       filled_qty, avg_fill_price, is_backfill, journaled_at
                FROM broker_event_journal
                WHERE order_no = ?
                ORDER BY seq_id ASC
                """,
                (order_no,),
            ).fetchall()
        return [
            {
                "seq_id": r[0], "event_id": r[1], "event_type": r[2],
                "ticker": r[3], "side": r[4], "filled_qty": r[5],
                "avg_fill_price": r[6], "is_backfill": bool(r[7]),
                "journaled_at": r[8],
            }
            for r in rows
        ]

    def latest_seq(self) -> int:
        """원장 최대 seq_id. 빈 원장이면 0."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(seq_id) FROM broker_event_journal"
            ).fetchone()
        return row[0] if row and row[0] is not None else 0

    def count_date(self, date_str: str) -> int:
        """날짜(YYYY-MM-DD)의 이벤트 수."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM broker_event_journal WHERE journaled_at >= ? AND journaled_at < ?",
                (f"{date_str}T00:00:00", f"{date_str}T23:59:59.999999"),
            ).fetchone()
        return row[0] if row else 0

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self._db_path, timeout=10)

    def stats(self) -> dict[str, int]:
        latest = self.latest_seq()
        return {
            "latest_seq": latest,
            "append_count_session": self._append_count,
        }
