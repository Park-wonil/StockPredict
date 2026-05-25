from __future__ import annotations

from pathlib import Path

from src.execution.ops.config_governance import RuntimeConfigurationGovernance
from src.execution.ops.control_plane import OperationalControlPlane
from src.execution.ops.deployment import DeploymentSafetyGuard
from src.execution.ops.feature_flags import FeatureFlagConfig, RuntimeFeatureFlagSystem
from src.execution.ops.health import HealthCheckFramework


def test_operational_control_plane_and_flags_smoke(tmp_path) -> None:
    db_path = tmp_path / "ops.db"
    control = OperationalControlPlane(db_path)
    control.init()
    state = control.set_mode("MAINTENANCE", operator="ops", reason="smoke")
    assert state.mode == "MAINTENANCE"
    rejected = control.submit_command("PLACE_ORDER", operator="ops", reason="smoke")
    assert rejected.status == "REJECTED"

    flags = RuntimeFeatureFlagSystem(db_path)
    flags.init()
    flags.set_flag(
        FeatureFlagConfig(name="runtime.guard", state="SHADOW", rollout_percentage=100),
        operator="ops",
        reason="smoke",
    )
    decision = flags.evaluate("runtime.guard", subject_key="acct")
    assert decision.shadow is True
    assert decision.enabled is False


def test_config_governance_rejects_secret_key(tmp_path) -> None:
    cfg = RuntimeConfigurationGovernance(tmp_path / "cfg.db")
    cfg.init()
    try:
        cfg.put_config("runtime", {"APP_SECRET": "x"}, operator="ops", reason="bad")
    except ValueError as exc:
        assert "unsafe config keys" in str(exc)
    else:
        raise AssertionError("unsafe config was accepted")


def test_health_and_deployment_guard_smoke(tmp_path) -> None:
    db_path = tmp_path / "health.db"
    from src.execution.stream.event_journal import EventReplayJournal

    EventReplayJournal(db_path).init()
    health = HealthCheckFramework(db_path).sqlite_health()
    assert health.level == "GREEN"

    report = DeploymentSafetyGuard(db_path).precheck()
    assert isinstance(report.passed, bool)

