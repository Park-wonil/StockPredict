from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.execution.ops.live_ops import LongRunningOperationHarness, SQLiteLongRunAudit


def main() -> None:
    parser = argparse.ArgumentParser(description="Live operation long-run audit harness")
    parser.add_argument("--db", type=Path, default=Path("data/trading.db"))
    parser.add_argument("--duration-sec", type=float, default=8 * 3600)
    parser.add_argument("--sample-interval-sec", type=float, default=60.0)
    args = parser.parse_args()

    harness = LongRunningOperationHarness(args.db)
    sqlite_audit = SQLiteLongRunAudit(args.db)
    deadline = time.monotonic() + args.duration_sec
    while time.monotonic() < deadline:
        sample = harness.sample()
        audit = sqlite_audit.audit()
        print(
            {
                "sample": sample,
                "sqlite": audit,
            },
            flush=True,
        )
        if audit.integrity != "ok":
            raise SystemExit("sqlite integrity failed")
        time.sleep(min(args.sample_interval_sec, max(0.0, deadline - time.monotonic())))


if __name__ == "__main__":
    main()

