from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from src.execution.reliability.migration_audit import (
    assert_append_only_preserved,
    assert_replay_schema_compatible,
    snapshot_append_only_counts,
)
from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.stream.event_journal import EventReplayJournal


def test_serialization_compatibility_missing_schema_version_tolerated(tmp_path) -> None:
    db_path = tmp_path / "compat.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    assert journal.append(
        BrokerEvent(
            event_id="ev-1",
            seq=1,
            event_type="FILL",
            order_no="ord-1",
            ticker="005930",
            side="BUY",
            filled_qty=1,
            avg_fill_price=70_000.0,
            raw_payload={"z": 1, "a": 2},
            polled_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    row = list(journal.replay_from(0))[0]
    assert row["schema_version"] == 1
    assert row["raw_payload"] == {"a": 2, "z": 1}


def test_migration_replay_schema_compatible(tmp_path) -> None:
    db_path = tmp_path / "schema.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    assert_replay_schema_compatible(db_path)


def test_append_only_preservation_audit_detects_shrink(tmp_path) -> None:
    db_path = tmp_path / "append.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    journal.append(
        BrokerEvent(
            event_id="ev-1",
            seq=1,
            event_type="FILL",
            order_no="ord-1",
            ticker="005930",
            side="BUY",
            filled_qty=1,
            avg_fill_price=70_000.0,
            polled_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    counts = snapshot_append_only_counts(db_path)
    assert_append_only_preserved(db_path, counts)
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM broker_event_journal")

    try:
        assert_append_only_preserved(db_path, counts)
    except AssertionError as exc:
        assert "shrank" in str(exc)
    else:
        raise AssertionError("append-only shrink was not detected")

