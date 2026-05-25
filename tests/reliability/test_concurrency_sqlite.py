from __future__ import annotations

import threading
from datetime import datetime, timezone

from src.execution.portfolio.exposure import ExposureTracker
from src.execution.portfolio.models import PortfolioOrderContext
from src.execution.reliability.sqlite import connect_sqlite, verify_wal
from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.stream.event_journal import EventReplayJournal


def _ctx(idx: int) -> PortfolioOrderContext:
    return PortfolioOrderContext(
        order_id=f"o-{idx}",
        ticker="005930",
        side="BUY",
        qty=1,
        order_value=10_000.0,
        sector="semis",
        strategy_id="s1",
        adv_krw=1_000_000.0,
    )


def test_exposure_tracker_race_snapshot_is_consistent() -> None:
    tracker = ExposureTracker(pending_ttl_sec=60)

    def worker(start: int) -> None:
        for idx in range(start, start + 100):
            tracker.register_pending(_ctx(idx))
            if idx % 2 == 0:
                tracker.confirm_filled(f"o-{idx}")

    threads = [threading.Thread(target=worker, args=(i * 1000,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    snap = tracker.snapshot(1_000_000.0, {})
    assert snap.pending_count == tracker.pending_count()
    assert snap.pending_value >= 0


def test_replay_cursor_race_is_monotonic(tmp_path) -> None:
    journal = EventReplayJournal(tmp_path / "cursor.db")
    journal.init()

    def advance(values: range) -> None:
        for value in values:
            journal.advance_cursor("consumer", value)

    threads = [threading.Thread(target=advance, args=(range(i, i + 50),)) for i in (1, 25, 75)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert journal.get_cursor("consumer") == 124


def test_sqlite_write_contention_retries(tmp_path) -> None:
    journal = EventReplayJournal(tmp_path / "writes.db")
    journal.init()

    def append_range(offset: int) -> None:
        for idx in range(1, 50):
            seq = offset + idx
            journal.append(
                BrokerEvent(
                    event_id=f"ev-{seq}",
                    seq=seq,
                    event_type="FILL",
                    order_no=f"ord-{seq}",
                    ticker="005930",
                    side="BUY",
                    filled_qty=1,
                    avg_fill_price=70_000.0,
                    polled_at=datetime.now(timezone.utc).isoformat(),
                )
            )

    threads = [threading.Thread(target=append_range, args=(i * 1000,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(list(journal.replay_from(0, limit=1_000))) == 196


def test_wal_verification(tmp_path) -> None:
    with connect_sqlite(tmp_path / "wal.db") as conn:
        verify_wal(conn)

