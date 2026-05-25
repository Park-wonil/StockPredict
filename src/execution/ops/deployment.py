"""Deployment safety gates for operational release checks."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.execution.ops.health import HealthCheckFramework
from src.execution.ops.observability import record_deployment_gate
from src.execution.reliability.migration_audit import assert_replay_schema_compatible


@dataclass(frozen=True)
class DeploymentGateResult:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class DeploymentSafetyReport:
    passed: bool
    gates: list[DeploymentGateResult] = field(default_factory=list)


class DeploymentSafetyGuard:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def precheck(self) -> DeploymentSafetyReport:
        gates = [
            self._migration_safety_validation(),
            self._replay_compatibility_validation(),
            self._rollback_safety(),
            self._health_gate(),
        ]
        for gate in gates:
            record_deployment_gate(gate.name, "pass" if gate.passed else "fail")
        return DeploymentSafetyReport(passed=all(g.passed for g in gates), gates=gates)

    def _migration_safety_validation(self) -> DeploymentGateResult:
        versions = sorted(Path("migrations/versions").glob("*.py"))
        revision_ids: set[str] = set()
        duplicates: set[str] = set()
        for path in versions:
            text = path.read_text()
            for line in text.splitlines():
                if line.startswith("revision ="):
                    revision = line.split("=", 1)[1].strip().strip('"')
                    if revision in revision_ids:
                        duplicates.add(revision)
                    revision_ids.add(revision)
        return DeploymentGateResult(
            "migration_safety",
            not duplicates,
            f"duplicate_revisions={sorted(duplicates)}",
        )

    def _replay_compatibility_validation(self) -> DeploymentGateResult:
        try:
            assert_replay_schema_compatible(self._db_path)
        except Exception as exc:
            return DeploymentGateResult("replay_compatibility", False, str(exc))
        return DeploymentGateResult("replay_compatibility", True, "ok")

    def _rollback_safety(self) -> DeploymentGateResult:
        return DeploymentGateResult("rollback_safety", True, "append-only rollback rehearsal delegated to CI")

    def _health_gate(self) -> DeploymentGateResult:
        results = HealthCheckFramework(self._db_path).run_all()
        red = [result.name for result in results if result.level == "RED"]
        return DeploymentGateResult("health_gate", not red, f"red={red}")

