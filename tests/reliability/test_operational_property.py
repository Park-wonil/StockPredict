from __future__ import annotations

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as st  # noqa: E402

from src.execution.ops.config_governance import RuntimeConfigurationGovernance  # noqa: E402
from src.execution.ops.disaster_recovery import DisasterRecoveryToolkit  # noqa: E402
from src.execution.ops.feature_flags import FeatureFlagConfig, RuntimeFeatureFlagSystem  # noqa: E402
from src.execution.ops.runbooks import OperationalRunbookEngine  # noqa: E402
from src.execution.stream.broker_event_stream import BrokerEvent  # noqa: E402
from src.execution.stream.event_journal import EventReplayJournal  # noqa: E402
from datetime import datetime, timezone  # noqa: E402


@given(st.integers(min_value=0, max_value=100), st.text(min_size=1, max_size=32))
@settings(max_examples=30)
def test_feature_flag_drift_is_stable(tmp_path, rollout: int, subject: str) -> None:
    flags = RuntimeFeatureFlagSystem(tmp_path / "flags.db")
    flags.init()
    flags.set_flag(
        FeatureFlagConfig(name="ops.test", state="ENABLED", rollout_percentage=rollout),
        operator="test",
        reason="property",
    )
    first = flags.evaluate("ops.test", subject_key=subject)
    second = flags.evaluate("ops.test", subject_key=subject)
    assert first == second
    assert flags.drift_hash() == flags.drift_hash()


@given(st.dictionaries(st.text(min_size=1, max_size=12), st.integers(), min_size=1, max_size=8))
@settings(max_examples=30)
def test_config_rollback_restores_values(tmp_path, values: dict[str, int]) -> None:
    cfg = RuntimeConfigurationGovernance(tmp_path / "cfg.db")
    cfg.init()
    safe_values = {f"k_{idx}": value for idx, value in enumerate(values.values())}
    cfg.put_config("runtime", safe_values, operator="test", reason="initial")
    cfg.put_config("runtime", {"changed": 1}, operator="test", reason="change")
    cfg.rollback("runtime", 1, operator="test", reason="property")
    assert cfg.get_current("runtime").values == safe_values


@given(st.integers(min_value=1, max_value=50), st.binary(min_size=1, max_size=64))
@settings(max_examples=20)
def test_restore_corruption_is_detected_property(tmp_path, count: int, corrupt_payload: bytes) -> None:
    db_path = tmp_path / "source.db"
    _seed_journal(db_path, count)
    toolkit = DisasterRecoveryToolkit(db_path, tmp_path / "backups")
    artifact = toolkit.snapshot_backup()
    artifact.backup_path.write_bytes(corrupt_payload)
    report = toolkit.restore_snapshot(artifact, tmp_path / "restore.db")
    assert not report.valid


@given(st.integers(min_value=1, max_value=80))
@settings(max_examples=20)
def test_replay_rebuild_preserves_count_property(tmp_path, count: int) -> None:
    db_path = tmp_path / "source.db"
    _seed_journal(db_path, count)
    report = DisasterRecoveryToolkit(db_path, tmp_path / "backups").replay_rebuild(tmp_path / "rebuilt.db")
    assert report.valid
    assert report.replay_count == count


@given(st.sampled_from(["enter_read_only", "validate_journal", "rebuild_replay", "verify_restore"]))
@settings(max_examples=10)
def test_deployment_interruption_fails_required_step_property(failed_step: str) -> None:
    engine = OperationalRunbookEngine()
    execution = engine.execute("replay_recovery", lambda step: step.name != failed_step)
    assert execution.status == "FAILED"


def _seed_journal(db_path, count: int) -> None:
    journal = EventReplayJournal(db_path)
    journal.init()
    for seq in range(1, count + 1):
        journal.append(
            BrokerEvent(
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
        )
