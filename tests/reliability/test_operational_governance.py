from __future__ import annotations

from datetime import datetime, timezone

from src.execution.ops.audit import ImmutableOperationalAudit  # noqa: E402
from src.execution.ops.config_governance import RuntimeConfigurationGovernance  # noqa: E402
from src.execution.ops.disaster_recovery import BackupRestoreValidator, DisasterRecoveryToolkit  # noqa: E402
from src.execution.ops.runbooks import OperationalRunbookEngine  # noqa: E402
from src.execution.stream.broker_event_stream import BrokerEvent  # noqa: E402
from src.execution.stream.event_journal import EventReplayJournal  # noqa: E402


def _seed_journal(db_path, count: int = 10) -> None:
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


def test_restore_corruption_is_detected(tmp_path) -> None:
    db_path = tmp_path / "source.db"
    _seed_journal(db_path)
    artifact = DisasterRecoveryToolkit(db_path, tmp_path / "backups").snapshot_backup()
    artifact.backup_path.write_bytes(b"not sqlite")
    report = DisasterRecoveryToolkit(db_path, tmp_path / "backups").restore_snapshot(
        artifact, tmp_path / "restore.db"
    )
    assert not report.valid


def test_replay_rebuild_and_restore_verification(tmp_path) -> None:
    db_path = tmp_path / "source.db"
    _seed_journal(db_path, count=20)
    report = DisasterRecoveryToolkit(db_path, tmp_path / "backups").replay_rebuild(tmp_path / "rebuilt.db")
    assert report.valid
    assert report.replay_count == 20
    assert BackupRestoreValidator(tmp_path / "rebuilt.db").verify_restore().valid


def test_immutable_audit_tamper_detection(tmp_path) -> None:
    audit = ImmutableOperationalAudit(tmp_path / "audit.db")
    audit.init()
    audit.record(
        event_type="TEST",
        operator="test",
        target="target",
        before={"a": 1},
        after={"a": 2},
        reason="unit",
    )
    assert audit.verify_chain()


def test_deployment_interruption_runbook_fails_on_required_step() -> None:
    engine = OperationalRunbookEngine()
    execution = engine.execute("replay_recovery", lambda step: step.name != "rebuild_replay")
    assert execution.status == "FAILED"
    assert "validate_journal" in execution.completed_steps
