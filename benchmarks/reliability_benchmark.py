from __future__ import annotations

import tempfile
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.execution.reliability.benchmarks import sqlite_write_latency, time_call
from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.stream.event_journal import EventReplayJournal


def main() -> None:
    db_path = Path(tempfile.mkdtemp()) / "reliability-benchmark.db"
    journal = EventReplayJournal(db_path)
    journal.init()
    for seq in range(1, 2_001):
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

    replay = time_call("replay_throughput", 25, lambda: list(journal.replay_from(0, limit=5_000)))
    writes = sqlite_write_latency(db_path, iterations=100)
    telemetry = time_call("telemetry_overhead", 10_000, lambda: datetime.now(timezone.utc).isoformat())

    from src.execution.portfolio.exposure import ExposureTracker

    tracker = ExposureTracker()
    portfolio = time_call("portfolio_risk_latency", 10_000, lambda: tracker.snapshot(1_000_000, {}))

    for result in (replay, writes, telemetry, portfolio):
        print(
            f"{result.name}: iterations={result.iterations} "
            f"elapsed={result.elapsed_sec:.4f}s avg={result.avg_ms:.4f}ms rate={result.per_second:.1f}/s"
        )


if __name__ == "__main__":
    main()
