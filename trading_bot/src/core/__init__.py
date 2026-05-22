"""Core utilities for the trading bot.

This package intentionally exposes ``get_logger`` because shared modules under
the parent project import ``src.core.get_logger``.
"""

from .event_store import EventStore, EventRecord
from .logger import get_logger

__all__ = ["EventStore", "EventRecord", "get_logger"]
