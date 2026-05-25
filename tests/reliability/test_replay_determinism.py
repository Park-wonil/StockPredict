from __future__ import annotations

import random
import sqlite3
from datetime import datetime, timezone

from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.stream.event_journal import EventReplayJournal


def _event(seq: int, *, event_id: str | None = None, order_no: str | None = None) -> BrokerEvent:
    return BrokerEvent(
        event_id=event_id or f"ev-{seq}",
        seq=seq,
        event_type="PARTIAL_FILL" if seq % 2 else "FILL",
        order_no=order_no or f"ord-{seq % 3}",
        ticker="005930",
        side="BUY",
        filled_qty=seq,
        avg_fill_price=70_000.0 + seq,
        raw_payload={"b": seq, "a": "stable"},
        polled_at=datetime(2026, 5, 24, 0, 0, seq % 60, tzinfo=timezone.utc).isoformat(),
    )


def test_same_seed_same_replay(tmp_path) -> None:
    def run(seed: int) -> list[dict]:
        db_path = tmp_path / f"replay-{seed}-{random.random()}.db"
        journal = EventReplayJournal(db_path)
        journal.init()
        rng = random.Random(seed)
        seqs = list(range(1, 51))
        rng.shuffle(seqs)
        for seq in sorted(seqs):
            assert journal.append(_event(seq))
        return list(journal.replay_from(0))

    first = run(42)
    second = run(42)
    assert first == second


def test_timezone_determinism_uses_utc_iso_strings(tmp_path) -> None:
    db_path = tmp_path / "tz.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    assert journal.append(_event(1))

    row = list(journal.replay_from(0))[0]
    parsed = datetime.fromisoformat(row["journaled_at"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timezone.utc.utcoffset(parsed)


def test_ordering_determinism_is_seq_ascending(tmp_path) -> None:
    db_path = tmp_path / "ordering.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    for seq in [3, 1, 2]:
        assert journal.append(_event(seq))

    assert [row["seq_id"] for row in journal.replay_from(0)] == [1, 2, 3]


def test_event_idempotency_duplicate_event_is_ignored(tmp_path) -> None:
    db_path = tmp_path / "idempotent.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    ev = _event(1, event_id="same")

    assert journal.append(ev) is True
    assert journal.append(ev) is False
    assert len(list(journal.replay_from(0))) == 1


def test_malformed_replay_event_detection(tmp_path) -> None:
    db_path = tmp_path / "malformed.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO broker_event_journal
            (seq_id,event_id,event_type,order_no,ticker,side,filled_qty,avg_fill_price,
             raw_payload,is_backfill,journaled_at,schema_version)
            VALUES (1,'bad','UNKNOWN','o','005930','BUY',1,1.0,'{}',0,?,1)
            """,
            (datetime.now(timezone.utc).isoformat(),),
        )

    try:
        list(journal.replay_from(0))
    except ValueError as exc:
        assert "malformed replay event" in str(exc)
    else:
        raise AssertionError("malformed replay event was not rejected")

