"""Narrow Protocol contracts used by reliability tests and adapters."""
from __future__ import annotations

from typing import Any, Protocol


class FilledOrdersBroker(Protocol):
    def get_filled_orders(self, *, date: str) -> list[dict[str, Any]]:
        """Return broker fill rows for a YYYYMMDD date."""


class ReplayJournal(Protocol):
    def append(self, event: Any) -> bool:
        """Append a normalized event, returning False for duplicates."""

    def replay_from(self, seq_id: int, limit: int = 10_000) -> object:
        """Replay entries after seq_id in deterministic seq order."""

