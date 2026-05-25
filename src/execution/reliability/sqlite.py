"""SQLite operational guardrails shared by telemetry and replay storage."""
from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, TypeVar

T = TypeVar("T")

SQLITE_BUSY_TIMEOUT_MS = 5_000
SQLITE_RETRY_ATTEMPTS = 5
SQLITE_RETRY_BASE_SLEEP_SEC = 0.025


def connect_sqlite(db_path: Path, *, timeout: float = 10.0) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=timeout, isolation_level=None)
    configure_sqlite(conn)
    return conn


def configure_sqlite(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA cache_size=-8000")


def verify_wal(conn: sqlite3.Connection) -> None:
    mode = conn.execute("PRAGMA journal_mode").fetchone()
    if not mode or str(mode[0]).lower() != "wal":
        raise RuntimeError(f"SQLite WAL mode not active: {mode!r}")


def sqlite_retry(fn: Callable[[], T]) -> T:
    last_error: sqlite3.OperationalError | None = None
    for attempt in range(SQLITE_RETRY_ATTEMPTS):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" not in msg and "busy" not in msg:
                raise
            last_error = exc
            time.sleep(SQLITE_RETRY_BASE_SLEEP_SEC * (2**attempt))
    assert last_error is not None
    raise last_error


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()

