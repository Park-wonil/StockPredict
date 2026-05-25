"""Small benchmark helpers used by pytest performance sanity tests."""
from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class BenchmarkResult:
    name: str
    iterations: int
    elapsed_sec: float

    @property
    def per_second(self) -> float:
        return self.iterations / self.elapsed_sec if self.elapsed_sec > 0 else float("inf")

    @property
    def avg_ms(self) -> float:
        return (self.elapsed_sec / self.iterations) * 1000 if self.iterations else 0.0


def time_call(name: str, iterations: int, fn: Callable[[], T]) -> BenchmarkResult:
    start = time.perf_counter()
    for _ in range(iterations):
        fn()
    elapsed = time.perf_counter() - start
    return BenchmarkResult(name=name, iterations=iterations, elapsed_sec=elapsed)


def sqlite_write_latency(db_path: Path, iterations: int = 100) -> BenchmarkResult:
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS perf_writes (id INTEGER PRIMARY KEY, v TEXT)")

        def write_once() -> None:
            conn.execute("INSERT INTO perf_writes (v) VALUES ('x')")
            conn.commit()

        return time_call("sqlite_write_latency", iterations, write_once)

