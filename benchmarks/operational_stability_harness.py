from __future__ import annotations

import argparse
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.execution.ops.health import HealthCheckFramework
from src.execution.stream.broker_event_stream import BrokerEvent
from src.execution.stream.event_journal import EventReplayJournal


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration-sec", type=float, default=60.0)
    parser.add_argument("--restart-cycles", type=int, default=10)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    db_path = Path(tempfile.mkdtemp()) / "long-running-stability.db"
    journal = EventReplayJournal(db_path)
    journal.init()

    deadline = time.monotonic() + args.duration_sec
    seq = 0
    while time.monotonic() < deadline:
        seq += 1
        journal.append(_event(seq))

    expected = [row["seq_id"] for row in journal.replay_from(0, limit=seq + 1)]
    for _ in range(args.restart_cycles):
        restarted = EventReplayJournal(db_path)
        restarted.init()
        observed = [row["seq_id"] for row in restarted.replay_from(0, limit=seq + 1)]
        if observed != expected:
            raise SystemExit("restart replay consistency failed")

    def contend(offset: int) -> None:
        local = EventReplayJournal(db_path)
        local.init()
        for idx in range(1, 50):
            local.append(_event(offset + idx))

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(contend, [10_000 * i for i in range(1, args.workers + 1)]))

    with sqlite3.connect(db_path) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    health = HealthCheckFramework(db_path).run_all()
    red = [item.name for item in health if item.level == "RED"]
    print({"events": seq, "integrity": integrity, "red_health": red})
    if integrity != "ok" or red:
        raise SystemExit("long-running stability harness failed")


def _event(seq: int) -> BrokerEvent:
    return BrokerEvent(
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


if __name__ == "__main__":
    main()

