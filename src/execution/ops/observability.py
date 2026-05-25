"""Operational observability metrics."""
from __future__ import annotations

import logging
from typing import Literal

_log = logging.getLogger("execution.ops.observability")

try:
    from prometheus_client import Counter, Gauge
    _ENABLED = True
except ImportError:
    _ENABLED = False


if _ENABLED:
    OPERATIONAL_COMMANDS = Counter(
        "trading_operational_commands_total",
        "Operational commands by command/status",
        ["command", "status"],
    )
    DEPLOYMENT_GATES = Counter(
        "trading_deployment_gates_total",
        "Deployment safety gate results",
        ["gate", "status"],
    )
    REPLAY_LAG = Gauge("trading_replay_lag_seq", "Replay sequence lag")
    GOVERNANCE_MODE = Gauge("trading_runtime_governance_mode", "Runtime governance mode code")
    INCIDENTS = Counter("trading_operational_incidents_total", "Operational incidents by runbook", ["runbook", "status"])


class _Noop:
    def labels(self, **_: object) -> "_Noop":
        return self

    def inc(self, *_: object, **__: object) -> None:
        return None

    def set(self, *_: object, **__: object) -> None:
        return None


def _metric(name: str) -> object:
    if _ENABLED:
        return globals().get(name, _Noop())
    return _Noop()


def record_operational_command(command: str, status: str) -> None:
    _metric("OPERATIONAL_COMMANDS").labels(command=command, status=status).inc()


def record_deployment_gate(gate: str, status: Literal["pass", "fail"]) -> None:
    _metric("DEPLOYMENT_GATES").labels(gate=gate, status=status).inc()


def set_replay_lag(lag: int) -> None:
    _metric("REPLAY_LAG").set(lag)


def set_runtime_mode(mode: str) -> None:
    code = {"READ_ONLY": 0, "DRY_RUN": 1, "SHADOW": 2, "LIVE": 3, "MAINTENANCE": 4}.get(mode, -1)
    _metric("GOVERNANCE_MODE").set(code)


def record_incident(runbook: str, status: str) -> None:
    _metric("INCIDENTS").labels(runbook=runbook, status=status).inc()

