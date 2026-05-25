from __future__ import annotations

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as st  # noqa: E402

from src.execution.ops.live_ops import WebsocketPersistenceMonitor  # noqa: E402


@given(st.lists(st.integers(min_value=1, max_value=10), min_size=1, max_size=30))
@settings(max_examples=20)
def test_websocket_sequence_continuity_property(seqs: list[int]) -> None:
    monitor = WebsocketPersistenceMonitor()
    for seq in seqs:
        monitor.on_event(seq=seq)
    expected_gaps = sum(1 for prev, cur in zip(seqs, seqs[1:]) if cur != prev + 1)
    assert monitor.status().sequence_gap_count == expected_gaps

