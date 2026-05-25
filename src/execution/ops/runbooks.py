"""Operational runbook engine for incident workflows."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from src.execution.ops.observability import record_incident


@dataclass(frozen=True)
class RunbookStep:
    name: str
    action: str
    required: bool = True


@dataclass(frozen=True)
class Runbook:
    name: str
    steps: tuple[RunbookStep, ...]


@dataclass
class RunbookExecution:
    runbook: str
    started_at: str
    completed_at: str | None = None
    completed_steps: list[str] = field(default_factory=list)
    status: str = "RUNNING"


class OperationalRunbookEngine:
    def __init__(self) -> None:
        self._runbooks = {
            "replay_recovery": Runbook(
                "replay_recovery",
                (
                    RunbookStep("enter_read_only", "set control plane READ_ONLY"),
                    RunbookStep("validate_journal", "run replay consistency check"),
                    RunbookStep("rebuild_replay", "rebuild from broker_event_journal"),
                    RunbookStep("verify_restore", "run BackupRestoreValidator"),
                ),
            ),
            "broker_disconnect": Runbook(
                "broker_disconnect",
                (
                    RunbookStep("freeze_submission", "enter READ_ONLY or MAINTENANCE"),
                    RunbookStep("check_authority", "verify broker authority state"),
                    RunbookStep("recover_stream", "run reconnect recovery"),
                    RunbookStep("audit_gap", "compare broker stream and journal"),
                ),
            ),
            "kill_switch": Runbook(
                "kill_switch",
                (
                    RunbookStep("enter_maintenance", "set MAINTENANCE"),
                    RunbookStep("disable_flags", "emergency disable runtime flags"),
                    RunbookStep("snapshot_backup", "create DR snapshot"),
                    RunbookStep("operator_review", "require operator signoff"),
                ),
            ),
            "stale_stream": Runbook(
                "stale_stream",
                (
                    RunbookStep("health_check", "run broker_stream_lag health"),
                    RunbookStep("restart_stream", "restart broker event stream"),
                    RunbookStep("gap_recovery", "run reconnect gap recovery"),
                    RunbookStep("verify_cursor", "confirm cursor monotonicity"),
                ),
            ),
        }

    def get(self, name: str) -> Runbook:
        return self._runbooks[name]

    def execute(self, name: str, step_runner: Callable[[RunbookStep], bool] | None = None) -> RunbookExecution:
        runbook = self.get(name)
        execution = RunbookExecution(runbook=name, started_at=datetime.now(timezone.utc).isoformat())
        for step in runbook.steps:
            ok = step_runner(step) if step_runner else True
            if not ok and step.required:
                execution.status = "FAILED"
                record_incident(name, "failed")
                execution.completed_at = datetime.now(timezone.utc).isoformat()
                return execution
            execution.completed_steps.append(step.name)
        execution.status = "COMPLETED"
        execution.completed_at = datetime.now(timezone.utc).isoformat()
        record_incident(name, "completed")
        return execution

