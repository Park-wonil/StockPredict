from __future__ import annotations

from datetime import datetime, timezone

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as st  # noqa: E402

from src.execution.stream.broker_event_stream import BrokerEvent  # noqa: E402
from src.execution.stream.event_journal import EventReplayJournal  # noqa: E402
from src.execution.telemetry.partial_fill import PartialFillTracker  # noqa: E402


def _event(seq: int, event_id: str | None = None) -> BrokerEvent:
    return BrokerEvent(
        event_id=event_id or f"ev-{seq}",
        seq=seq,
        event_type="FILL",
        order_no=f"ord-{seq}",
        ticker="005930",
        side="BUY",
        filled_qty=max(seq, 1),
        avg_fill_price=70_000.0,
        raw_payload={"seq": seq},
        polled_at=datetime.now(timezone.utc).isoformat(),
    )


@given(st.lists(st.integers(min_value=1, max_value=200), min_size=1, max_size=50))
@settings(max_examples=50)
def test_duplicate_fills_are_idempotent(tmp_path, seqs: list[int]) -> None:
    journal = EventReplayJournal(tmp_path / "dup.db")
    journal.init()
    for seq in seqs:
        journal.append(_event(seq, event_id=f"ev-{seq}"))
        journal.append(_event(seq, event_id=f"ev-{seq}"))

    replayed = list(journal.replay_from(0))
    assert len(replayed) == len({row["seq_id"] for row in replayed})
    assert [row["seq_id"] for row in replayed] == sorted({row["seq_id"] for row in replayed})


@given(st.lists(st.integers(min_value=1, max_value=100), min_size=1, max_size=40, unique=True))
@settings(max_examples=50)
def test_out_of_order_events_replay_in_seq_order(tmp_path, seqs: list[int]) -> None:
    journal = EventReplayJournal(tmp_path / "ooo.db")
    journal.init()
    for seq in reversed(seqs):
        journal.append(_event(seq))

    assert [row["seq_id"] for row in journal.replay_from(0)] == sorted(seqs)


@given(st.lists(st.integers(min_value=1, max_value=20), min_size=1, max_size=10))
@settings(max_examples=50)
def test_partial_fill_accumulation_never_exceeds_requested_for_valid_prefix(fills: list[int]) -> None:
    requested = sum(fills)
    tracker = PartialFillTracker()
    tracker.start("o1", ticker="005930", side="BUY", requested_qty=requested)
    for qty in fills:
        tracker.apply_fill("o1", qty, 70_000.0 + qty)

    state = tracker.get("o1")
    assert state is not None
    assert state.filled_qty <= requested
    assert state.remaining_qty >= 0


@given(
    st.lists(st.integers(min_value=1, max_value=80), min_size=1, max_size=30, unique=True),
    st.lists(st.integers(min_value=81, max_value=160), min_size=1, max_size=30, unique=True),
)
@settings(max_examples=30)
def test_replay_merge_is_deterministic(tmp_path, left: list[int], right: list[int]) -> None:
    journal = EventReplayJournal(tmp_path / "merge.db")
    journal.init()
    for seq in left + right:
        journal.append(_event(seq))

    merged = [row["seq_id"] for row in journal.replay_from(0)]
    assert merged == sorted(left + right)

