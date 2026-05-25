"""Migration safety checks for append-only/replay tables."""
from __future__ import annotations

import sqlite3
from pathlib import Path

APPEND_ONLY_TABLES = frozenset(
    {
        "broker_event_journal",
        "order_events",
        "fills",
        "policy_decisions",
        "toxicity_events",
        "regime_events",
        "backtest_vs_live",
    }
)

REPLAY_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "broker_event_journal": frozenset(
        {
            "seq_id",
            "event_id",
            "event_type",
            "order_no",
            "ticker",
            "side",
            "filled_qty",
            "avg_fill_price",
            "raw_payload",
            "is_backfill",
            "journaled_at",
        }
    ),
    "journal_cursor": frozenset({"cursor_name", "last_seq_id", "updated_at"}),
}


def table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row[1]) for row in rows}


def assert_replay_schema_compatible(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        for table_name, required in REPLAY_REQUIRED_COLUMNS.items():
            columns = table_columns(conn, table_name)
            missing = required - columns
            if missing:
                raise AssertionError(f"{table_name} missing replay columns: {sorted(missing)}")


def assert_append_only_preserved(db_path: Path, before_counts: dict[str, int]) -> None:
    with sqlite3.connect(db_path) as conn:
        for table_name, before_count in before_counts.items():
            after = conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            if int(after) < before_count:
                raise AssertionError(
                    f"append-only table {table_name} shrank: before={before_count} after={after}"
                )


def snapshot_append_only_counts(db_path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    with sqlite3.connect(db_path) as conn:
        existing = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for table_name in APPEND_ONLY_TABLES & existing:
            counts[table_name] = int(conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])
    return counts

