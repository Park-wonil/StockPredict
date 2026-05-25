from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest

from src.execution.reliability.benchmarks import sqlite_write_latency, time_call
from src.execution.reliability.logging import get_correlation_id, log_with_context, set_correlation_id
from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.stream.event_journal import EventReplayJournal


def test_structured_logging_correlation_and_exception_lineage(caplog) -> None:
    logger = logging.getLogger("test.reliability")
    set_correlation_id("corr-1")
    with caplog.at_level(logging.ERROR):
        try:
            raise RuntimeError("boom")
        except RuntimeError as exc:
            log_with_context(logger, logging.ERROR, "failed", trace_context={"order_id": "o1"}, exc=exc)

    assert get_correlation_id() == "corr-1"
    record = caplog.records[0]
    assert record.correlation_id == "corr-1"
    assert record.trace_context == {"order_id": "o1"}
    assert record.exception_type == "RuntimeError"
    assert "RuntimeError: boom" in record.exception_lineage


@pytest.mark.performance
def test_replay_throughput_sanity(tmp_path) -> None:
    journal = EventReplayJournal(tmp_path / "replay-perf.db")
    journal.init()
    for seq in range(1, 501):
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

    result = time_call("replay_throughput", 20, lambda: list(journal.replay_from(0, limit=1_000)))
    assert result.per_second > 10


@pytest.mark.performance
def test_sqlite_write_latency_sanity(tmp_path) -> None:
    result = sqlite_write_latency(tmp_path / "latency.db", iterations=50)
    assert result.avg_ms < 50


@pytest.mark.performance
def test_telemetry_overhead_sanity() -> None:
    result = time_call("telemetry_noop", 1_000, lambda: get_correlation_id())
    assert result.avg_ms < 1


@pytest.mark.performance
def test_portfolio_risk_latency_sanity() -> None:
    from src.execution.portfolio.exposure import ExposureTracker

    tracker = ExposureTracker()
    result = time_call("portfolio_risk_snapshot", 1_000, lambda: tracker.snapshot(1_000_000, {}))
    assert result.avg_ms < 2

