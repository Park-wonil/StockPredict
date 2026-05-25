"""Structured logging context for execution reliability diagnostics."""
from __future__ import annotations

import contextvars
import logging
import traceback
import uuid
from collections.abc import Mapping
from typing import Any

_correlation_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "correlation_id",
    default=None,
)


def get_correlation_id() -> str:
    current = _correlation_id.get()
    if current:
        return current
    generated = str(uuid.uuid4())
    _correlation_id.set(generated)
    return generated


def set_correlation_id(value: str | None) -> None:
    _correlation_id.set(value)


def log_with_context(
    logger: logging.Logger,
    level: int,
    message: str,
    *,
    trace_context: Mapping[str, Any] | None = None,
    exc: BaseException | None = None,
) -> None:
    extra = {
        "correlation_id": get_correlation_id(),
        "trace_context": dict(trace_context or {}),
    }
    if exc is not None:
        extra["exception_type"] = type(exc).__name__
        extra["exception_lineage"] = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
    logger.log(level, message, extra=extra)

