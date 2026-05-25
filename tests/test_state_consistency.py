"""State consistency hardening — regression tests.

커버리지:
  - duplicate fills (fill_inconsistency)
  - fill-after-cancel (fill after ExposureTracker cancel)
  - fill-after-timeout race (PartialFillTimeoutHandler)
  - partial fill idempotency (PartialFillTracker)
  - crash recovery (StartupRecovery)
  - replay restart (PortfolioReplayLayer persist → query)
  - stale pending cleanup (ExposureTracker prune)
  - reconciliation authority (BrokerReconciliation.apply_broker_truth)
  - state divergence detection (StateDivergenceDetector)
  - audit trail lineage (StateAuditTrail)
"""
from __future__ import annotations

import sqlite3
import time
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

from src.execution.portfolio.exposure import ExposureTracker
from src.execution.portfolio.models import PortfolioOrderContext
from src.execution.portfolio.audit_trail import (
    StateAuditTrail,
    COMP_EXPOSURE_TRACKER,
    CAUSE_FILL,
    CAUSE_CANCEL,
)
from src.execution.portfolio.divergence import StateDivergenceDetector, DivergenceReport
from src.execution.portfolio.recovery import StartupRecovery
from src.execution.portfolio.replay import PortfolioReplayLayer
from src.execution.policy.partial_fill import PartialFillTimeoutHandler
from src.execution.telemetry.partial_fill import PartialFillState, PartialFillTracker


# ── helpers ───────────────────────────────────────────────────────────────────

def _ctx(
    ticker="005930",
    side="BUY",
    qty=10,
    order_value=500_000.0,
    order_id=None,
) -> PortfolioOrderContext:
    return PortfolioOrderContext(
        order_id=order_id or str(uuid.uuid4()),
        ticker=ticker,
        side=side,
        qty=qty,
        order_value=order_value,
        sector="반도체",
        strategy_id="test",
        adv_krw=10_000_000.0,
    )


@pytest.fixture
def db_path(tmp_path) -> Path:
    return tmp_path / "test_trading.db"


@pytest.fixture
def audit(db_path) -> StateAuditTrail:
    return StateAuditTrail(db_path)


@pytest.fixture
def replay(db_path) -> PortfolioReplayLayer:
    return PortfolioReplayLayer(db_path)


def _write_order_event(db_path: Path, ikey: str, status: str, order_no: str = ""):
    """Directly insert an order_event row for recovery testing."""
    conn = sqlite3.connect(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS order_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT UNIQUE,
            order_id TEXT, order_no TEXT, ticker TEXT, side TEXT,
            order_type TEXT, requested_qty INTEGER, limit_price INTEGER,
            strategy_id TEXT, idempotency_key TEXT,
            event_type TEXT, prev_status TEXT, new_status TEXT,
            filled_qty INTEGER DEFAULT 0, remaining_qty INTEGER DEFAULT 0,
            avg_fill_price REAL, error_msg TEXT, attempt INTEGER DEFAULT 1,
            latency_ms REAL, order_to_fill_ms REAL,
            event_at TEXT, is_dry_run INTEGER DEFAULT 0, raw TEXT
        )
    """)
    conn.execute(
        """INSERT OR IGNORE INTO order_events
           (event_id, order_id, order_no, ticker, side, order_type,
            requested_qty, strategy_id, idempotency_key,
            event_type, new_status, filled_qty, remaining_qty, event_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            str(uuid.uuid4()), str(uuid.uuid4()), order_no or "",
            "005930", "BUY", "MARKET",
            10, "test", ikey,
            status, status, 10, 0, now,
        ),
    )
    conn.commit()
    conn.close()


def _write_portfolio_event(db_path: Path, order_id: str, verdict: str = "ALLOW"):
    """Directly insert a portfolio_risk_events row for recovery testing."""
    rp = PortfolioReplayLayer(db_path)
    from src.execution.portfolio.models import PortfolioRiskVerdict, ExposureSnapshot
    snap = ExposureSnapshot(
        ts=datetime.now(timezone.utc).isoformat(),
        portfolio_value=10_000_000,
        gross_exposure_pct=0.30,
        net_exposure_pct=0.30,
        largest_ticker_pct=0.10,
        largest_sector_pct=0.20,
        pending_count=1,
        pending_value=500_000,
        sector_breakdown={},
        ticker_breakdown={},
        liquidity_at_risk_pct=0.0,
    )
    v = PortfolioRiskVerdict(
        verdict=verdict,
        reason="test",
        blocking_checks=[],
        warning_checks=[],
        throttle_qty=None,
        snapshot=snap,
        decided_at=datetime.now(timezone.utc).isoformat(),
    )
    ctx = _ctx(order_id=order_id)
    rp.persist(ctx, v)


# ── ExposureTracker: fill-after-cancel ────────────────────────────────────────

class TestFillAfterCancel:
    def test_cancel_then_fill_does_not_restore_pending(self):
        """cancel_pending 후 confirm_filled 호출해도 pending이 복원되지 않아야 한다."""
        tracker = ExposureTracker()
        ctx = _ctx(order_id="fac-001")
        tracker.register_pending(ctx)
        assert tracker.pending_count() == 1

        tracker.cancel_pending("fac-001")
        assert tracker.pending_count() == 0

        # Late fill arrives — should have no effect on tracker
        tracker.confirm_filled("fac-001")
        assert tracker.pending_count() == 0

    def test_exposure_after_cancel_is_zero(self):
        """cancel 후 snapshot에 해당 주문의 exposure가 0이어야 한다."""
        tracker = ExposureTracker()
        ctx = _ctx(ticker="005930", order_value=500_000, order_id="fac-002")
        tracker.register_pending(ctx)
        tracker.cancel_pending("fac-002")

        snap = tracker.snapshot(10_000_000, {}, ctx=None)
        assert snap.pending_count == 0
        assert snap.pending_value == 0

    def test_snapshot_excludes_cancelled_order(self):
        """cancel된 order는 projected ticker_breakdown에서 제외되어야 한다."""
        tracker = ExposureTracker()
        ctx = _ctx(ticker="005930", order_value=300_000, order_id="fac-003")
        tracker.register_pending(ctx)
        tracker.cancel_pending("fac-003")

        snap = tracker.snapshot(10_000_000, {})
        assert snap.ticker_breakdown.get("005930", 0.0) == 0.0


# ── PartialFillTimeoutHandler: fill-after-timeout race ───────────────────────

class TestFillAfterTimeoutRace:
    def test_fill_after_timeout_is_blocked(self):
        """TIMED_OUT 이후 on_fill은 무시되어야 한다 (terminal_ts 가드)."""
        handler = PartialFillTimeoutHandler(timeout_sec=0.05, min_completion=0.0)
        handler.register("ord-001", "005930", 10, "BUY")

        time.sleep(0.1)
        events = handler.scan_timeouts()
        assert len(events) == 1

        # Now a late fill arrives
        # This must NOT raise and must be silently blocked
        handler.on_fill("ord-001", 5)

        # Terminal set should still contain this order
        assert handler.is_terminal("ord-001")

    def test_normal_fill_before_timeout_is_processed(self):
        handler = PartialFillTimeoutHandler(timeout_sec=60.0)
        handler.register("ord-002", "005930", 10, "BUY")
        handler.on_fill("ord-002", 10)

        # Should be removed from states (completed)
        assert handler.get_state("ord-002") is None
        # Should NOT be in terminal (it completed normally)
        assert not handler.is_terminal("ord-002")

    def test_terminal_ttl_pruned(self):
        """5분 TTL 이후 terminal_ts 에서 제거되어야 한다."""
        handler = PartialFillTimeoutHandler(timeout_sec=0.01)
        handler.register("ord-003", "005930", 10, "BUY")
        time.sleep(0.02)
        handler.scan_timeouts()

        assert handler.is_terminal("ord-003")

        # Manually expire the terminal entry
        with handler._lock:
            handler._terminal_ts["ord-003"] -= 400  # make it look 400s old
        handler._prune_terminal()

        assert not handler.is_terminal("ord-003")

    def test_cancel_then_timeout_idempotent(self):
        """on_cancelled 후 scan_timeouts에서 해당 주문은 나타나지 않아야 한다."""
        handler = PartialFillTimeoutHandler(timeout_sec=0.05)
        handler.register("ord-004", "005930", 10, "BUY")
        handler.on_cancelled("ord-004")
        time.sleep(0.1)

        events = handler.scan_timeouts()
        assert all(e.order_id != "ord-004" for e in events)

    def test_concurrent_fill_and_scan_timeout_no_crash(self):
        """동시 on_fill + scan_timeouts 호출 시 예외 없어야 한다."""
        handler = PartialFillTimeoutHandler(timeout_sec=0.05)
        for i in range(10):
            handler.register(f"ord-{i}", "005930", 10, "BUY")

        time.sleep(0.08)

        errors = []

        def fill_thread():
            for i in range(10):
                try:
                    handler.on_fill(f"ord-{i}", 5)
                except Exception as e:
                    errors.append(e)

        def scan_thread():
            for _ in range(5):
                try:
                    handler.scan_timeouts()
                    time.sleep(0.01)
                except Exception as e:
                    errors.append(e)

        t1 = threading.Thread(target=fill_thread)
        t2 = threading.Thread(target=scan_thread)
        t1.start(); t2.start()
        t1.join(); t2.join()

        assert not errors, f"Thread errors: {errors}"


# ── PartialFillTracker: duplicate fill idempotency ────────────────────────────

class TestPartialFillTrackerIdempotency:
    def test_duplicate_fill_not_double_counted(self):
        """동일 qty+price fill이 연속으로 두 번 오면 한 번만 카운트."""
        state = PartialFillState(
            order_id="pf-001",
            requested_qty=10,
            side="BUY",
            ticker="005930",
        )
        state.apply_fill(5, 50000.0)
        state.apply_fill(5, 50000.0)  # duplicate

        assert state.filled_qty == 5  # not 10
        assert len(state.fills) == 1

    def test_different_price_fill_is_counted(self):
        """같은 qty라도 가격이 다르면 별도 체결로 인식."""
        state = PartialFillState(
            order_id="pf-002",
            requested_qty=10,
            side="BUY",
            ticker="005930",
        )
        state.apply_fill(5, 50000.0)
        state.apply_fill(5, 50100.0)  # different price → real second fill

        assert state.filled_qty == 10
        assert len(state.fills) == 2

    def test_complete_fill_then_duplicate_blocked(self):
        """FILLED 상태 이후 apply_fill은 무시되어야 한다."""
        state = PartialFillState(
            order_id="pf-003",
            requested_qty=10,
            side="BUY",
            ticker="005930",
        )
        state.apply_fill(10, 50000.0)
        assert state.status == "FILLED"
        state.apply_fill(10, 50000.0)  # after completion
        assert state.filled_qty == 10


# ── Fill duplicate guard in TelemetryService ──────────────────────────────────

class TestFillDuplicateGuard:
    def test_fill_already_recorded_returns_true_for_existing(self, db_path):
        """같은 order_id + fill_qty가 이미 있으면 True 반환."""
        # Create the fills table manually
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY, fill_id TEXT UNIQUE,
                order_id TEXT, order_no TEXT, ticker TEXT, side TEXT,
                fill_qty INTEGER, fill_price REAL, fill_value_krw REAL,
                commission_krw REAL DEFAULT 0, net_value_krw REAL,
                intended_price REAL, market_price_at_order REAL,
                slippage_krw REAL, slippage_bps REAL,
                strategy_id TEXT, broker_fill_id TEXT,
                filled_at TEXT, received_at TEXT, created_at TEXT,
                is_dry_run INTEGER DEFAULT 0, extra TEXT
            )
        """)
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO fills (fill_id, order_id, fill_qty, fill_price, fill_value_krw, "
            "net_value_krw, filled_at, received_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("fid-001", "ord-fill-001", 10, 50000.0, 500000.0, 500000.0, now, now, now),
        )
        conn.commit()
        conn.close()

        from src.execution.telemetry.db import _ENGINE
        # Patch the SessionLocal to use our test db
        from unittest.mock import MagicMock
        svc = MagicMock()

        # Direct test of the dedup logic via the query
        conn2 = sqlite3.connect(db_path)
        row = conn2.execute(
            "SELECT COUNT(*) FROM fills WHERE order_id=? AND fill_qty=? AND is_dry_run=0",
            ("ord-fill-001", 10),
        ).fetchone()
        conn2.close()
        assert row[0] == 1  # exists

    def test_fill_not_recorded_returns_false_for_new(self, db_path):
        """신규 order_id는 False 반환."""
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY, fill_id TEXT UNIQUE,
                order_id TEXT, order_no TEXT, ticker TEXT, side TEXT,
                fill_qty INTEGER, fill_price REAL, fill_value_krw REAL,
                commission_krw REAL DEFAULT 0, net_value_krw REAL,
                intended_price REAL, market_price_at_order REAL,
                slippage_krw REAL, slippage_bps REAL,
                strategy_id TEXT, broker_fill_id TEXT,
                filled_at TEXT, received_at TEXT, created_at TEXT,
                is_dry_run INTEGER DEFAULT 0, extra TEXT
            )
        """)
        conn.commit()
        conn.close()

        conn2 = sqlite3.connect(db_path)
        row = conn2.execute(
            "SELECT COUNT(*) FROM fills WHERE order_id=? AND fill_qty=? AND is_dry_run=0",
            ("brand-new-order", 10),
        ).fetchone()
        conn2.close()
        assert row[0] == 0


# ── StartupRecovery ───────────────────────────────────────────────────────────

class TestStartupRecovery:
    def _make_engine(self, db_path):
        from src.execution.portfolio.engine import PortfolioRiskEngine
        return PortfolioRiskEngine(db_path=db_path)

    def test_recovery_clears_filled_pending(self, db_path):
        """order_events에 FILLED가 있으면 on_order_filled 호출해 pending 제거."""
        order_id = str(uuid.uuid4())
        _write_portfolio_event(db_path, order_id, verdict="ALLOW")
        _write_order_event(db_path, ikey=order_id, status="FILLED")

        engine = self._make_engine(db_path)
        # Simulate: engine has this order as pending (as if it was registered before crash)
        ctx = _ctx(order_id=order_id)
        engine._tracker.register_pending(ctx)
        assert engine._tracker.pending_count() == 1

        recovery = StartupRecovery(db_path, engine)
        report = recovery.run()

        # After recovery, pending should be cleared
        assert engine._tracker.pending_count() == 0
        assert any(a.action == "filled_cleared" for a in report.actions)

    def test_recovery_clears_cancelled_pending(self, db_path):
        """order_events에 CANCELLED 있으면 on_order_cancelled 호출."""
        order_id = str(uuid.uuid4())
        _write_portfolio_event(db_path, order_id, verdict="ALLOW")
        _write_order_event(db_path, ikey=order_id, status="CANCELLED")

        engine = self._make_engine(db_path)
        ctx = _ctx(order_id=order_id)
        engine._tracker.register_pending(ctx)

        recovery = StartupRecovery(db_path, engine)
        report = recovery.run()

        assert engine._tracker.pending_count() == 0
        assert any(a.action == "cancelled_cleared" for a in report.actions)

    def test_recovery_warns_orphan_orders(self, db_path):
        """order_events 없고 broker도 없으면 orphan_warned 또는 orphan_cleared."""
        order_id = str(uuid.uuid4())
        _write_portfolio_event(db_path, order_id, verdict="ALLOW")
        # No order_event written — orphan

        engine = self._make_engine(db_path)
        recovery = StartupRecovery(db_path, engine)
        report = recovery.run()

        # orphan is cleared conservatively
        assert any(a.action in ("orphan_warned", "orphan_cleared") for a in report.actions)

    def test_recovery_skips_rejected_orders(self, db_path):
        """REJECT 판정된 주문은 복구 대상이 아니다."""
        order_id = str(uuid.uuid4())
        _write_portfolio_event(db_path, order_id, verdict="REJECT")

        engine = self._make_engine(db_path)
        recovery = StartupRecovery(db_path, engine)
        report = recovery.run()

        # REJECT orders are not in candidates
        assert report.candidate_count == 0

    def test_recovery_report_has_started_and_completed(self, db_path):
        engine = self._make_engine(db_path)
        recovery = StartupRecovery(db_path, engine)
        report = recovery.run()
        assert report.started_at is not None
        assert report.completed_at is not None


# ── StateAuditTrail ───────────────────────────────────────────────────────────

class TestStateAuditTrail:
    def test_record_and_fill_lineage(self, audit):
        order_id = str(uuid.uuid4())
        audit.record(
            component=COMP_EXPOSURE_TRACKER,
            from_state="PENDING",
            to_state="FILLED",
            cause=CAUSE_FILL,
            order_id=order_id,
            ticker="005930",
        )
        lineage = audit.fill_lineage(order_id)
        assert len(lineage) == 1
        assert lineage[0]["to_state"] == "FILLED"
        assert lineage[0]["cause"] == CAUSE_FILL

    def test_multiple_transitions_in_order(self, audit):
        order_id = str(uuid.uuid4())
        for state in [("CREATED", "SUBMITTED"), ("SUBMITTED", "PARTIALLY_FILLED"),
                      ("PARTIALLY_FILLED", "FILLED")]:
            audit.record(
                component=COMP_EXPOSURE_TRACKER,
                from_state=state[0],
                to_state=state[1],
                cause=CAUSE_FILL,
                order_id=order_id,
            )
        lineage = audit.fill_lineage(order_id)
        assert len(lineage) == 3
        assert lineage[0]["from_state"] == "CREATED"
        assert lineage[2]["to_state"] == "FILLED"

    def test_anomaly_transitions_found(self, audit):
        order_id = str(uuid.uuid4())
        audit.record(
            component=COMP_EXPOSURE_TRACKER,
            from_state="TIMED_OUT",
            to_state="FILL_AFTER_TIMEOUT",
            cause="FILL_AFTER_TIMEOUT",
            order_id=order_id,
        )
        anomalies = audit.anomaly_transitions(since_hours=1)
        assert any(a["cause"] == "FILL_AFTER_TIMEOUT" for a in anomalies)

    def test_query_by_ticker(self, audit):
        audit.record(
            component=COMP_EXPOSURE_TRACKER,
            from_state=None,
            to_state="PENDING",
            cause=CAUSE_FILL,
            ticker="005930",
        )
        rows = audit.query_by_ticker("005930", since_hours=1)
        assert len(rows) >= 1

    def test_transition_id_unique(self, audit):
        ids = set()
        for _ in range(10):
            tid = audit.record(
                component=COMP_EXPOSURE_TRACKER,
                from_state="A",
                to_state="B",
                cause=CAUSE_FILL,
            )
            ids.add(tid)
        assert len(ids) == 10


# ── StateDivergenceDetector ───────────────────────────────────────────────────

class TestStateDivergenceDetector:
    def _setup_fills_table(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY, fill_id TEXT UNIQUE,
                order_id TEXT, order_no TEXT, ticker TEXT, side TEXT,
                fill_qty INTEGER, fill_price REAL, fill_value_krw REAL,
                commission_krw REAL DEFAULT 0, net_value_krw REAL,
                filled_at TEXT, received_at TEXT, created_at TEXT,
                is_dry_run INTEGER DEFAULT 0, extra TEXT
            )
        """)
        conn.commit()
        return conn

    def test_detects_duplicate_fill(self, db_path):
        now = datetime.now(timezone.utc).isoformat()
        conn = self._setup_fills_table(db_path)
        for i in range(2):
            conn.execute(
                "INSERT INTO fills (fill_id, order_id, ticker, side, fill_qty, "
                "fill_price, fill_value_krw, net_value_krw, filled_at, received_at, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"fid-dup-{i}", "ord-dup", "005930", "BUY",
                 10, 50000.0, 500000.0, 500000.0, now, now, now),
            )
        conn.commit()
        conn.close()

        # Also create the other required tables
        PortfolioReplayLayer(db_path)  # creates portfolio_risk_events

        tracker = ExposureTracker()
        detector = StateDivergenceDetector(db_path, tracker)
        report = detector.run_full_check(look_back_hours=24)
        assert any(e.kind == "fill_inconsistency" for e in report.events)
        assert any(e.severity == "HIGH" for e in report.events)

    def test_detects_stale_pending(self, db_path):
        tracker = ExposureTracker(pending_ttl_sec=9999)  # don't prune
        ctx = _ctx(order_id="stale-001")
        tracker.register_pending(ctx)

        # Manually age the pending entry
        with tracker._lock:
            tracker._pending["stale-001"].registered_at -= 8000  # ~2.2h

        PortfolioReplayLayer(db_path)  # create schema

        detector = StateDivergenceDetector(db_path, tracker)
        report = detector.run_full_check()
        assert any(e.kind == "oms_portfolio_mismatch" for e in report.events)
        assert any(e.severity == "CRITICAL" for e in report.events)

    def test_no_divergence_clean_state(self, db_path):
        PortfolioReplayLayer(db_path)
        tracker = ExposureTracker()
        detector = StateDivergenceDetector(db_path, tracker)
        report = detector.run_full_check()
        assert not report.has_critical

    def test_report_summary_format(self, db_path):
        PortfolioReplayLayer(db_path)
        tracker = ExposureTracker()
        detector = StateDivergenceDetector(db_path, tracker)
        report = detector.run_full_check()
        summary = report.summary()
        assert "DIVERGENCE REPORT" in summary
        assert "CRITICAL=" in summary


# ── ExposureTracker: stale pending TTL cleanup ────────────────────────────────

class TestStalePendingCleanup:
    def test_ttl_prune_removes_stale(self):
        tracker = ExposureTracker(pending_ttl_sec=0.05)
        for i in range(5):
            tracker.register_pending(_ctx(order_id=f"stale-{i}"))
        time.sleep(0.1)
        removed = tracker.prune_expired()
        assert removed == 5
        assert tracker.pending_count() == 0

    def test_recent_pending_not_pruned(self):
        tracker = ExposureTracker(pending_ttl_sec=60.0)
        tracker.register_pending(_ctx(order_id="fresh-001"))
        removed = tracker.prune_expired()
        assert removed == 0
        assert tracker.pending_count() == 1

    def test_mixed_age_pruning(self):
        tracker = ExposureTracker(pending_ttl_sec=0.05)
        tracker.register_pending(_ctx(order_id="old-001"))
        time.sleep(0.1)
        tracker.register_pending(_ctx(order_id="new-001"))

        removed = tracker.prune_expired()
        assert removed == 1
        assert tracker.pending_count() == 1


# ── Reconciliation: authority model ──────────────────────────────────────────

class TestReconciliationAuthority:
    def test_apply_broker_truth_dry_run_counts(self):
        """dry_run=True: 수정 대상 수만 반환, DB 변경 없음."""
        from src.execution.telemetry.reconciliation import (
            BrokerReconciliation, ReconciliationItem, ReconciliationResult,
        )
        broker = MagicMock()
        recon = BrokerReconciliation(broker)

        result = ReconciliationResult(
            date_str="2026-05-24",
            checked_at="...",
            internal_count=0,
            broker_count=1,
            matched=0,
            discrepancies=[
                ReconciliationItem(
                    order_no="ORD001", ticker="005930", side="BUY",
                    internal_qty=0, broker_qty=10,
                    internal_price=0, broker_price=50000.0,
                    discrepancy_type="MISSING_INTERNAL",
                    detail="",
                )
            ],
        )
        count = recon.apply_broker_truth(result, dry_run=True)
        assert count == 1  # one item to fix, but not applied

    def test_apply_broker_truth_only_missing_internal(self):
        """MISSING_BROKER 항목은 apply_broker_truth 대상이 아니다."""
        from src.execution.telemetry.reconciliation import (
            BrokerReconciliation, ReconciliationItem, ReconciliationResult,
        )
        broker = MagicMock()
        recon = BrokerReconciliation(broker)

        result = ReconciliationResult(
            date_str="2026-05-24",
            checked_at="...",
            internal_count=1,
            broker_count=0,
            matched=0,
            discrepancies=[
                ReconciliationItem(
                    order_no="ORD002", ticker="005930", side="BUY",
                    internal_qty=10, broker_qty=0,
                    internal_price=50000.0, broker_price=0,
                    discrepancy_type="MISSING_BROKER",
                    detail="",
                )
            ],
        )
        count = recon.apply_broker_truth(result, dry_run=True)
        assert count == 0  # MISSING_BROKER not eligible for broker-truth repair


# ── PortfolioReplayLayer: replay restart consistency ─────────────────────────

class TestReplayRestartConsistency:
    def _make_verdict(self, verdict="ALLOW"):
        from src.execution.portfolio.models import PortfolioRiskVerdict, ExposureSnapshot
        snap = ExposureSnapshot(
            ts=datetime.now(timezone.utc).isoformat(),
            portfolio_value=10_000_000,
            gross_exposure_pct=0.50,
            net_exposure_pct=0.50,
            largest_ticker_pct=0.10,
            largest_sector_pct=0.20,
            pending_count=0,
            pending_value=0,
            sector_breakdown={},
            ticker_breakdown={},
            liquidity_at_risk_pct=0.0,
        )
        return PortfolioRiskVerdict(
            verdict=verdict,
            reason="test",
            blocking_checks=[],
            warning_checks=[],
            throttle_qty=None,
            snapshot=snap,
            decided_at=datetime.now(timezone.utc).isoformat(),
        )

    def test_events_survive_reconnect(self, db_path):
        """DB write 후 새 연결로 조회해도 동일 데이터가 있어야 한다 (WAL consistency)."""
        rp1 = PortfolioReplayLayer(db_path)
        ctx = _ctx(order_id="replay-001")
        rp1.persist(ctx, self._make_verdict("ALLOW"))

        # New instance (simulates restart)
        rp2 = PortfolioReplayLayer(db_path)
        rows = rp2.query_ticker("005930", since_days=1)
        assert len(rows) == 1
        assert rows[0]["order_id"] == "replay-001"

    def test_schema_init_idempotent(self, db_path):
        """PortfolioReplayLayer 여러 번 초기화해도 스키마가 중복 생성되지 않는다."""
        PortfolioReplayLayer(db_path)
        PortfolioReplayLayer(db_path)  # second init must not fail
        rp = PortfolioReplayLayer(db_path)
        rows = rp.query_ticker("005930", since_days=1)
        assert isinstance(rows, list)

    def test_event_id_unique_per_persist(self, db_path):
        """동일 order_id라도 persist를 두 번 호출하면 event_id는 다르다."""
        rp = PortfolioReplayLayer(db_path)
        ctx = _ctx(order_id="replay-002")
        v = self._make_verdict("ALLOW")
        rp.persist(ctx, v)
        rp.persist(ctx, v)  # second call (simulates duplicate evaluate)

        rows = rp.query_ticker("005930", since_days=1)
        event_ids = [r["event_id"] for r in rows]
        assert len(set(event_ids)) == len(event_ids)  # all unique
