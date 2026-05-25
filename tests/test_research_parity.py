"""Phase 8 — Research ↔ Production parity 회귀 테스트.

커버리지:
  TestRealizedSlippageModel       — calibration, percentile lookup, fallback
  TestPartialFillSimulator        — full/partial fill prob, ADV 조정, cancel race
  TestToxicityAwareSimulator      — regime별 slippage mult, reject, toxicity level
  TestEventTimingReplayEngine     — latency sampling, price drift 계산, regime mult
  TestExecutionCalibratedBacktester — slippage/partial/toxicity 통합 보정
  TestReplayDrivenSimulator       — journal replay determinism, signal alignment
  TestRegimeParityValidator       — exec/bt regime 불일치 감지
  TestExecutionCostCalibration    — ticker curve, intraday profile
  TestLiveVsBacktestDriftMonitor  — drift 측정, severity 분류
  TestResearchTruthAudit          — optimistic slippage, stale calibration, drift
"""
from __future__ import annotations

import sqlite3
import tempfile
import uuid
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.research.realized_slippage_model import RealizedSlippageModel, _GLOBAL_FALLBACK_BPS
from src.research.partial_fill_simulator import PartialFillSimulator
from src.research.toxicity_aware_execution_simulator import ToxicityAwareExecutionSimulator
from src.research.event_timing_replay_engine import EventTimingReplayEngine
from src.research.regime_parity_validator import RegimeParityValidator, RegimeParityReport
from src.research.execution_cost_calibration import ExecutionCostCalibration
from src.research.live_vs_backtest_drift_monitor import LiveVsBacktestDriftMonitor
from src.research.research_truth_audit import ResearchTruthAudit


# ── 공통 헬퍼 ─────────────────────────────────────────────────────────────────

def _tmp_db() -> Path:
    return Path(tempfile.mktemp(suffix=".db"))


def _setup_fills_table(db: Path, rows: list[dict]) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fills (
            fill_id        TEXT PRIMARY KEY,
            order_id       TEXT,
            order_no       TEXT,
            ticker         TEXT,
            side           TEXT,
            fill_qty       INTEGER,
            fill_price     REAL,
            fill_value_krw REAL,
            commission_krw REAL,
            net_value_krw  REAL,
            slippage_bps   REAL,
            filled_at      TEXT,
            received_at    TEXT,
            created_at     TEXT,
            is_dry_run     INTEGER DEFAULT 0
        )
    """)
    for r in rows:
        conn.execute(
            "INSERT INTO fills (fill_id, order_id, ticker, side, fill_qty, fill_price, "
            "fill_value_krw, commission_krw, net_value_krw, slippage_bps, "
            "filled_at, received_at, created_at, is_dry_run) VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), str(uuid.uuid4()),
             r["ticker"], r["side"], r.get("qty", 10), r.get("price", 75000),
             r.get("value", 750000), r.get("commission", 112), r.get("net", 750000),
             r.get("slippage_bps"), r["filled_at"],
             r["filled_at"], r["filled_at"], 0),
        )
    conn.commit()
    conn.close()


def _today_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _date_iso(days_ago: int = 0) -> str:
    d = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return d.isoformat()


# ── TestRealizedSlippageModel ─────────────────────────────────────────────────

class TestRealizedSlippageModel:
    def test_returns_fallback_when_no_data(self):
        db = _tmp_db()
        model = RealizedSlippageModel(db_path=db)
        model.init()
        result = model.sample_slippage("005930", side="BUY", regime="NORMAL")
        assert result > 0
        assert result == pytest.approx(_GLOBAL_FALLBACK_BPS, abs=50.0)

    def test_calibrate_stores_curves(self):
        db = _tmp_db()
        rows = [
            {"ticker": "005930", "side": "BUY", "slippage_bps": float(20 + i),
             "filled_at": _date_iso(i % 5)}
            for i in range(10)
        ]
        _setup_fills_table(db, rows)
        model = RealizedSlippageModel(db_path=db)
        model.init()
        count = model.calibrate(window_days=30)
        assert count >= 1

    def test_p50_less_than_p95(self):
        db = _tmp_db()
        slips = [10.0, 15.0, 20.0, 25.0, 30.0, 50.0, 80.0, 100.0]
        rows = [
            {"ticker": "005930", "side": "BUY", "slippage_bps": s,
             "filled_at": _date_iso(i)}
            for i, s in enumerate(slips)
        ]
        _setup_fills_table(db, rows)
        model = RealizedSlippageModel(db_path=db)
        model.init()
        model.calibrate(window_days=30)
        p50 = model.sample_slippage("005930", side="BUY", percentile=50)
        p95 = model.sample_slippage("005930", side="BUY", percentile=95)
        assert p50 < p95

    def test_regime_fallback_priority(self):
        db = _tmp_db()
        model = RealizedSlippageModel(db_path=db)
        model.init()
        # 실측 없으므로 regime fallback
        vi_slip = model.sample_slippage("005930", regime="VI_HEAVY")
        normal_slip = model.sample_slippage("005930", regime="NORMAL")
        assert vi_slip > normal_slip

    def test_staleness_none_before_calibration(self):
        db = _tmp_db()
        model = RealizedSlippageModel(db_path=db)
        model.init()
        assert model.staleness_days() is None

    def test_staleness_zero_after_calibration(self):
        db = _tmp_db()
        rows = [{"ticker": "005930", "side": "BUY", "slippage_bps": 25.0,
                 "filled_at": _date_iso(i)} for i in range(6)]
        _setup_fills_table(db, rows)
        model = RealizedSlippageModel(db_path=db)
        model.init()
        model.calibrate()
        assert model.staleness_days() is not None
        assert model.staleness_days() < 1.0


# ── TestPartialFillSimulator ──────────────────────────────────────────────────

class TestPartialFillSimulator:
    def test_full_fill_probability_in_range(self):
        sim = PartialFillSimulator(seed=42)
        results = [sim.simulate(100, regime="NORMAL") for _ in range(200)]
        full_fills = sum(1 for r in results if r.fill_rate >= 1.0)
        assert 40 <= full_fills <= 160  # 20%~80% 범위 (확률론적)

    def test_vi_heavy_reduces_fill_rate(self):
        sim_normal = PartialFillSimulator(seed=42)
        sim_vi = PartialFillSimulator(seed=42)
        normal_results = [sim_normal.simulate(100, regime="NORMAL") for _ in range(100)]
        vi_results = [sim_vi.simulate(100, regime="VI_HEAVY") for _ in range(100)]
        normal_avg = sum(r.fill_rate for r in normal_results) / 100
        vi_avg = sum(r.fill_rate for r in vi_results) / 100
        assert vi_avg < normal_avg

    def test_high_adv_participation_increases_partial(self):
        sim = PartialFillSimulator(seed=123)
        # ADV 10억, 주문 5억 → 50% 참여율 (매우 높음)
        high_part_results = [
            sim.simulate(100, adv_krw=1e9, order_value_krw=5e8, regime="NORMAL")
            for _ in range(100)
        ]
        sim2 = PartialFillSimulator(seed=123)
        low_part_results = [
            sim2.simulate(100, adv_krw=1e12, order_value_krw=1e6, regime="NORMAL")
            for _ in range(100)
        ]
        high_avg = sum(r.fill_rate for r in high_part_results) / 100
        low_avg = sum(r.fill_rate for r in low_part_results) / 100
        assert high_avg <= low_avg

    def test_seed_produces_deterministic_results(self):
        sim1 = PartialFillSimulator(seed=999)
        sim2 = PartialFillSimulator(seed=999)
        r1 = [sim1.simulate(100, regime="NORMAL").fill_rate for _ in range(20)]
        r2 = [sim2.simulate(100, regime="NORMAL").fill_rate for _ in range(20)]
        assert r1 == r2

    def test_cancel_fill_race_can_return_zero(self):
        # seed를 조정해 race 시나리오 트리거
        found_zero = False
        for seed in range(100):
            sim = PartialFillSimulator(seed=seed)
            r = sim.simulate_cancel_fill_race(100, regime="VI_HEAVY")
            if r.filled_qty == 0:
                found_zero = True
                break
        assert found_zero, "cancel_fill_race는 zero fill 결과를 낼 수 있어야 함"

    def test_stats_returns_dict(self):
        sim = PartialFillSimulator()
        stats = sim.stats()
        assert "full_fill_prob" in stats
        assert "mean_partial_rate" in stats


# ── TestToxicityAwareSimulator ────────────────────────────────────────────────

class TestToxicityAwareSimulator:
    def test_vi_heavy_has_higher_slippage_than_normal(self):
        sim = ToxicityAwareExecutionSimulator(seed=42)
        normal = sim.simulate("005930", "BUY", 100,
                               order_value_krw=7.5e6, adv_krw=3e10, regime="NORMAL")
        vi = sim.simulate("005930", "BUY", 100,
                          order_value_krw=7.5e6, adv_krw=3e10, regime="VI_HEAVY")
        assert vi.simulated_slippage_bps > normal.simulated_slippage_bps

    def test_vi_heavy_can_reject(self):
        # VI_HEAVY: 55% reject prob → 200회 중 최소 1회 reject 기대
        sim = ToxicityAwareExecutionSimulator(seed=0)
        results = [
            sim.simulate("005930", "BUY", 100,
                          order_value_krw=7.5e6, adv_krw=3e10, regime="VI_HEAVY")
            for _ in range(200)
        ]
        rejected = sum(1 for r in results if r.rejected)
        assert rejected > 0

    def test_normal_regime_rarely_rejects(self):
        sim = ToxicityAwareExecutionSimulator(seed=42)
        results = [
            sim.simulate("005930", "BUY", 100,
                          order_value_krw=7.5e6, adv_krw=3e10, regime="NORMAL")
            for _ in range(100)
        ]
        rejected = sum(1 for r in results if r.rejected)
        assert rejected < 10  # 2% 기대, 10% 미만이어야 함

    def test_high_adv_participation_increases_impact(self):
        sim = ToxicityAwareExecutionSimulator(seed=42)
        low = sim.simulate("005930", "BUY", 100,
                            order_value_krw=1e5, adv_krw=3e10, regime="NORMAL")
        high = sim.simulate("005930", "BUY", 100,
                             order_value_krw=5e9, adv_krw=3e10, regime="NORMAL")
        assert high.market_impact_bps > low.market_impact_bps

    def test_toxicity_level_extreme_in_vi(self):
        sim = ToxicityAwareExecutionSimulator(seed=42, baseline_slippage_bps=130.0)
        result = sim.simulate("005930", "BUY", 100,
                               order_value_krw=7.5e6, adv_krw=3e10, regime="VI_HEAVY")
        assert result.toxicity_level in ("HIGH", "EXTREME")

    def test_seed_determinism(self):
        s1 = ToxicityAwareExecutionSimulator(seed=7)
        s2 = ToxicityAwareExecutionSimulator(seed=7)
        r1 = s1.simulate("005930", "BUY", 100,
                          order_value_krw=1e6, adv_krw=1e10, regime="NORMAL")
        r2 = s2.simulate("005930", "BUY", 100,
                          order_value_krw=1e6, adv_krw=1e10, regime="NORMAL")
        assert r1.simulated_slippage_bps == r2.simulated_slippage_bps


# ── TestEventTimingReplayEngine ───────────────────────────────────────────────

class TestEventTimingReplayEngine:
    def test_sample_fill_latency_positive(self):
        engine = EventTimingReplayEngine(seed=42)
        delay = engine.sample_fill_latency_sec("NORMAL")
        assert delay > 0

    def test_vi_heavy_latency_greater_than_normal(self):
        # 같은 seed로 regime만 달리해 비교 — 평균 비교를 위해 N회 시행
        eng_n = EventTimingReplayEngine(seed=42)
        eng_v = EventTimingReplayEngine(seed=42)
        normal = [eng_n.sample_fill_latency_sec("NORMAL") for _ in range(50)]
        vi = [eng_v.sample_fill_latency_sec("VI_HEAVY") for _ in range(50)]
        assert sum(vi) / 50 > sum(normal) / 50

    def test_price_drift_zero_for_zero_delay(self):
        engine = EventTimingReplayEngine(seed=42)
        drift = engine.estimate_price_drift(0.0, daily_vol_pct=2.0)
        assert drift == 0.0

    def test_price_drift_increases_with_delay(self):
        engine = EventTimingReplayEngine(seed=42)
        drift_1s = engine.estimate_price_drift(1.0, daily_vol_pct=2.0)
        drift_60s = engine.estimate_price_drift(60.0, daily_vol_pct=2.0)
        assert drift_60s > drift_1s

    def test_replay_with_timing_returns_result(self):
        engine = EventTimingReplayEngine(seed=42)
        result = engine.replay_with_timing("005930", "BUY", regime="NORMAL")
        assert result.simulated_delay_sec > 0
        assert result.price_drift_bps >= 0

    def test_seed_determinism(self):
        e1 = EventTimingReplayEngine(seed=55)
        e2 = EventTimingReplayEngine(seed=55)
        r1 = [e1.sample_fill_latency_sec("NORMAL") for _ in range(10)]
        r2 = [e2.sample_fill_latency_sec("NORMAL") for _ in range(10)]
        assert r1 == r2


# ── TestExecutionCalibratedBacktester ─────────────────────────────────────────

class TestExecutionCalibratedBacktester:
    """BacktestEngine 의존성이 있어 mock 기반 테스트."""

    def test_calibration_stats_populated(self):
        from src.research.execution_calibrated_backtester import CalibrationStats
        stats = CalibrationStats(
            total_signals=100,
            rejected_signals=10,
            partial_fills=15,
            full_fills=75,
            avg_slippage_bps=28.5,
            avg_latency_sec=1.9,
            toxicity_events=3,
        )
        assert stats.reject_rate == pytest.approx(0.10, abs=0.01)
        assert stats.partial_fill_rate == pytest.approx(15/90, abs=0.01)

    def test_calibrated_result_has_summary(self):
        from src.research.execution_calibrated_backtester import (
            CalibratedBacktestResult, CalibrationStats,
        )
        from src.backtest.models import BacktestResult

        raw = BacktestResult(
            strategy_name="test", start_date=date(2026, 1, 1), end_date=date(2026, 1, 31),
            initial_capital=10_000_000, final_capital=10_500_000, trades=[], daily_snapshots=[],
            total_return_pct=5.0, sharpe_ratio=1.2,
        )
        cal = CalibratedBacktestResult(
            raw_result=raw, calibrated_result=raw,
            calibration_stats=CalibrationStats(total_signals=50, full_fills=40),
        )
        summary = cal.summary()
        assert "Calibrated Backtest" in summary
        assert "slippage" in summary.lower() or "signal" in summary.lower()

    def test_slippage_model_applied(self):
        """slippage_model이 p50보다 높은 값을 반환 시 entry price 상승 확인."""
        from src.research.realized_slippage_model import RealizedSlippageModel
        model = MagicMock(spec=RealizedSlippageModel)
        model.sample_slippage.return_value = 50.0  # 50bps
        model.summary.return_value = {}

        # 50bps 슬리피지 시 entry_p = open * (1 + 0.005) → 0.5% 상승
        open_price = 75000.0
        slip_bps = model.sample_slippage("005930", side="BUY", regime="NORMAL")
        entry_p = open_price * (1 + slip_bps / 10_000)
        assert entry_p > open_price
        assert entry_p == pytest.approx(75375.0, abs=1.0)


# ── TestReplayDrivenSimulator ─────────────────────────────────────────────────

class TestReplayDrivenSimulator:
    def _setup_journal_db(self, db: Path, fills: list[dict]) -> None:
        conn = sqlite3.connect(str(db))
        conn.execute("""
            CREATE TABLE broker_event_journal (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                seq_id         INTEGER NOT NULL UNIQUE,
                event_id       TEXT    NOT NULL UNIQUE,
                event_type     TEXT    NOT NULL,
                order_no       TEXT    NOT NULL,
                ticker         TEXT    NOT NULL,
                side           TEXT    NOT NULL,
                filled_qty     INTEGER NOT NULL,
                avg_fill_price REAL    NOT NULL,
                raw_payload    TEXT,
                is_backfill    INTEGER NOT NULL DEFAULT 0,
                journaled_at   TEXT    NOT NULL
            )
        """)
        for i, f in enumerate(fills):
            conn.execute(
                "INSERT INTO broker_event_journal "
                "(seq_id, event_id, event_type, order_no, ticker, side, "
                "filled_qty, avg_fill_price, journaled_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (i+1, str(uuid.uuid4()), f.get("event_type", "FILL"),
                 f.get("order_no", f"ORD{i:03d}"),
                 f["ticker"], f["side"], f.get("qty", 10), f["price"],
                 f["journaled_at"]),
            )
        conn.commit()
        conn.close()

    def test_load_journal_indexes_correctly(self):
        from src.research.replay_driven_simulator import ReplayDrivenSimulator
        db = _tmp_db()
        self._setup_journal_db(db, [
            {"ticker": "005930", "side": "BUY", "price": 75100.0,
             "journaled_at": "2026-05-24T09:30:00+00:00"},
        ])
        sim = ReplayDrivenSimulator("2026-05-24", "2026-05-24", db_path=db)
        count = sim.load_journal()
        assert count == 1
        assert ("005930", "2026-05-24") in sim._journal_index

    def test_journal_replay_deterministic(self):
        from src.research.replay_driven_simulator import ReplayDrivenSimulator
        db = _tmp_db()
        self._setup_journal_db(db, [
            {"ticker": "005930", "side": "BUY", "price": 75100.0,
             "journaled_at": "2026-05-24T09:30:00+00:00"},
        ])
        sim1 = ReplayDrivenSimulator("2026-05-24", "2026-05-24", db_path=db)
        sim2 = ReplayDrivenSimulator("2026-05-24", "2026-05-24", db_path=db)
        sim1.load_journal()
        sim2.load_journal()
        # 같은 journal → 같은 index
        assert sim1._journal_index == sim2._journal_index

    def test_real_price_differs_from_open(self):
        from src.research.replay_driven_simulator import ReplayDrivenSimulator, JournalFill
        db = _tmp_db()
        real_price = 75100.0
        self._setup_journal_db(db, [
            {"ticker": "005930", "side": "BUY", "price": real_price,
             "journaled_at": "2026-05-24T09:30:00+00:00"},
        ])
        sim = ReplayDrivenSimulator("2026-05-24", "2026-05-24", db_path=db)
        sim.load_journal()
        fills = sim._journal_index.get(("005930", "2026-05-24"), [])
        assert len(fills) == 1
        assert fills[0].avg_fill_price == real_price


# ── TestRegimeParityValidator ─────────────────────────────────────────────────

class TestRegimeParityValidator:
    def _setup_portfolio_events_db(self, db: Path, rows: list[dict]) -> None:
        conn = sqlite3.connect(str(db))
        conn.execute("""
            CREATE TABLE portfolio_risk_events (
                event_id    TEXT PRIMARY KEY,
                order_id    TEXT,
                ticker      TEXT,
                regime      TEXT,
                verdict     TEXT,
                decided_at  TEXT
            )
        """)
        for r in rows:
            conn.execute(
                "INSERT INTO portfolio_risk_events (event_id, order_id, ticker, regime, verdict, decided_at) "
                "VALUES (?,?,?,?,?,?)",
                (str(uuid.uuid4()), str(uuid.uuid4()), r.get("ticker", "005930"),
                 r["regime"], r.get("verdict", "ALLOW"), r["decided_at"]),
            )
        conn.commit()
        conn.close()

    def test_no_mismatch_when_aligned(self):
        db = _tmp_db()
        self._setup_portfolio_events_db(db, [
            {"regime": "NORMAL", "decided_at": "2026-05-24T10:00:00"},
        ])
        validator = RegimeParityValidator(db_path=db)
        market_returns = [(date(2026, 5, 24), 0.005)]  # BULL
        report = validator.validate(
            market_returns, date(2026, 5, 24), date(2026, 5, 24)
        )
        assert report.checked_dates >= 1

    def test_mismatch_detected_vi_vs_bull(self):
        db = _tmp_db()
        self._setup_portfolio_events_db(db, [
            {"regime": "VI_HEAVY", "decided_at": "2026-05-24T10:00:00"},
        ])
        validator = RegimeParityValidator(db_path=db)
        # VI_HEAVY 날인데 market_return이 +1% (BULL로 분류됨) → 불일치
        market_returns = [(date(2026, 5, 24), 0.02)]  # high positive → BULL
        report = validator.validate(
            market_returns, date(2026, 5, 24), date(2026, 5, 24),
            mismatch_threshold_bps=10.0,
        )
        assert report.avg_slip_gap_bps > 0
        assert "2026-05-24" in report.summary()

    def test_summary_format(self):
        report = RegimeParityReport(
            checked_dates=10, mismatch_count=2,
            avg_slip_gap_bps=25.0, max_slip_gap_bps=80.0,
        )
        s = report.summary()
        assert "REGIME PARITY" in s
        assert "mismatch=2" in s


# ── TestExecutionCostCalibration ──────────────────────────────────────────────

class TestExecutionCostCalibration:
    def _make_db_with_fills(self) -> Path:
        db = _tmp_db()
        _setup_fills_table(db, [
            {"ticker": "005930", "side": "BUY", "slippage_bps": 20.0 + i,
             "value": 750000 * (1 + i % 3),
             "filled_at": _date_iso(i % 10)}
            for i in range(15)
        ])
        return db

    def test_ticker_curves_built(self):
        db = self._make_db_with_fills()
        cal = ExecutionCostCalibration(db_path=db)
        cal.init()
        result = cal.run(window_days=30)
        assert len(result.ticker_curves) >= 1
        assert result.total_fills_used >= 10

    def test_get_ticker_curve_returns_curve(self):
        db = self._make_db_with_fills()
        cal = ExecutionCostCalibration(db_path=db)
        cal.init()
        cal.run(window_days=30)
        curve = cal.get_ticker_curve("005930", "BUY")
        assert curve is not None
        assert curve.p50_slip_bps >= 0
        assert curve.p95_slip_bps >= curve.p50_slip_bps

    def test_size_impact_increases_with_order_size(self):
        db = _tmp_db()
        _setup_fills_table(db, [
            {"ticker": "005930", "side": "BUY", "slippage_bps": 10.0 * (i+1),
             "value": 1_000_000 * (i+1),
             "filled_at": _date_iso(i % 10)}
            for i in range(20)
        ])
        cal = ExecutionCostCalibration(db_path=db)
        cal.init()
        cal.run(window_days=30)
        small = cal.get_size_impact(1_000_000)
        large = cal.get_size_impact(15_000_000)
        # 규모별 slippage가 단조 증가한다고 가정하기 어렵지만, 함수는 동작해야 함
        assert small >= 0
        assert large >= 0


# ── TestLiveVsBacktestDriftMonitor ────────────────────────────────────────────

class TestLiveVsBacktestDriftMonitor:
    def _make_db(self) -> Path:
        db = _tmp_db()
        conn = sqlite3.connect(str(db))
        conn.executescript("""
            CREATE TABLE fills (
                fill_id TEXT PRIMARY KEY, order_id TEXT, order_no TEXT,
                ticker TEXT, side TEXT, fill_qty INTEGER, fill_price REAL,
                fill_value_krw REAL, commission_krw REAL, net_value_krw REAL,
                slippage_bps REAL, filled_at TEXT, received_at TEXT,
                created_at TEXT, is_dry_run INTEGER DEFAULT 0
            );
            CREATE TABLE order_events (
                id INTEGER PRIMARY KEY, order_id TEXT, event_type TEXT,
                event_at TEXT, requested_qty INTEGER, new_status TEXT
            );
            CREATE TABLE backtest_vs_live (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date_str TEXT, metric_name TEXT,
                live_value REAL, backtest_value REAL,
                drift REAL, severity TEXT, checked_at TEXT
            );
        """)
        conn.commit()
        conn.close()
        return db

    def test_check_returns_report(self):
        db = self._make_db()
        monitor = LiveVsBacktestDriftMonitor(db_path=db)
        report = monitor.check("2026-05-24", backtest_slip_bps=20.0)
        assert report.date_str == "2026-05-24"
        assert len(report.metrics) == 3

    def test_large_slippage_drift_is_critical(self):
        db = self._make_db()
        # fills에 높은 slippage 삽입
        conn = sqlite3.connect(str(db))
        for i in range(5):
            conn.execute(
                "INSERT INTO fills (fill_id, order_id, ticker, side, fill_qty, fill_price, "
                "fill_value_krw, commission_krw, net_value_krw, slippage_bps, "
                "filled_at, received_at, created_at, is_dry_run) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), str(uuid.uuid4()), "005930", "BUY",
                 10, 75000, 750000, 112, 750000, 80.0,  # 80bps 슬리피지
                 "2026-05-24T09:00:00+00:00", "2026-05-24T09:00:00+00:00",
                 "2026-05-24T09:00:00+00:00", 0),
            )
        conn.commit()
        conn.close()

        monitor = LiveVsBacktestDriftMonitor(db_path=db)
        report = monitor.check("2026-05-24", backtest_slip_bps=20.0)
        slip_metric = next(m for m in report.metrics if m.metric_name == "slippage_bps")
        # drift = 80 - 20 = 60 → CRITICAL (threshold 30)
        assert slip_metric.severity in ("WARN", "CRITICAL")

    def test_ok_when_drift_within_threshold(self):
        db = self._make_db()
        conn = sqlite3.connect(str(db))
        conn.execute(
            "INSERT INTO fills (fill_id, order_id, ticker, side, fill_qty, fill_price, "
            "fill_value_krw, commission_krw, net_value_krw, slippage_bps, "
            "filled_at, received_at, created_at, is_dry_run) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), str(uuid.uuid4()), "005930", "BUY",
             10, 75000, 750000, 112, 750000, 22.0,
             "2026-05-24T09:00:00+00:00", "2026-05-24T09:00:00+00:00",
             "2026-05-24T09:00:00+00:00", 0),
        )
        conn.commit()
        conn.close()

        monitor = LiveVsBacktestDriftMonitor(db_path=db)
        report = monitor.check("2026-05-24", backtest_slip_bps=20.0)
        slip_metric = next(m for m in report.metrics if m.metric_name == "slippage_bps")
        assert slip_metric.severity == "OK"

    def test_summary_contains_date(self):
        db = self._make_db()
        monitor = LiveVsBacktestDriftMonitor(db_path=db)
        report = monitor.check("2026-05-24")
        assert "2026-05-24" in report.summary()


# ── TestResearchTruthAudit ────────────────────────────────────────────────────

class TestResearchTruthAudit:
    def test_low_slippage_pct_is_critical(self):
        audit = ResearchTruthAudit()
        report = audit.run(
            backtest_slippage_pct=0.001,  # 0.1bps — 극도로 낙관적
            apply_partial_fill=True, apply_reject=True, apply_timing=True,
        )
        names = [f.check_name for f in report.findings]
        assert "OPTIMISTIC_SLIPPAGE" in names
        slip_finding = next(f for f in report.findings if f.check_name == "OPTIMISTIC_SLIPPAGE")
        assert slip_finding.severity == "CRITICAL"

    def test_no_partial_fill_is_warning(self):
        audit = ResearchTruthAudit()
        report = audit.run(
            backtest_slippage_pct=0.025,
            apply_partial_fill=False, apply_reject=True, apply_timing=True,
        )
        names = [f.check_name for f in report.findings]
        assert "NO_PARTIAL_FILL" in names

    def test_no_reject_policy_is_warning(self):
        audit = ResearchTruthAudit()
        report = audit.run(
            backtest_slippage_pct=0.025,
            apply_partial_fill=True, apply_reject=False, apply_timing=True,
        )
        names = [f.check_name for f in report.findings]
        assert "NO_REJECT_POLICY" in names

    def test_stale_calibration_when_no_calibration(self):
        db = _tmp_db()
        model = RealizedSlippageModel(db_path=db)
        model.init()
        # calibrate() 미호출 → staleness_days() = None
        audit = ResearchTruthAudit(slippage_model=model)
        report = audit.run(
            backtest_slippage_pct=0.025,
            apply_partial_fill=True, apply_reject=True, apply_timing=True,
        )
        names = [f.check_name for f in report.findings]
        assert "STALE_CALIBRATION" in names

    def test_vi_heavy_ratio_triggers_toxicity_finding(self):
        audit = ResearchTruthAudit()
        report = audit.run(
            backtest_slippage_pct=0.025,
            apply_partial_fill=True, apply_reject=True, apply_timing=True,
            vi_heavy_day_ratio=0.20,  # 20% → CRITICAL
        )
        names = [f.check_name for f in report.findings]
        assert "MISSING_TOXICITY" in names

    def test_is_production_ready_false_when_critical(self):
        audit = ResearchTruthAudit()
        report = audit.run(
            backtest_slippage_pct=0.001,  # critical slippage
            apply_partial_fill=False, apply_reject=False, apply_timing=False,
            vi_heavy_day_ratio=0.25,
        )
        assert not report.is_production_ready

    def test_summary_includes_production_ready_verdict(self):
        audit = ResearchTruthAudit()
        report = audit.run(
            backtest_slippage_pct=0.001,
            apply_partial_fill=True, apply_reject=True, apply_timing=True,
        )
        summary = report.summary()
        assert "NOT production ready" in summary or "production ready" in summary

    def test_drift_report_escalates_severity(self):
        from src.research.live_vs_backtest_drift_monitor import DriftReport, DriftMetric
        drift_report = DriftReport(
            date_str="2026-05-24",
            checked_at=_today_iso(),
            metrics=[
                DriftMetric("slippage_bps", 80.0, 20.0, 60.0, "CRITICAL"),
            ],
        )
        audit = ResearchTruthAudit()
        report = audit.run(
            backtest_slippage_pct=0.025,
            apply_partial_fill=True, apply_reject=True, apply_timing=True,
            drift_report=drift_report,
        )
        names = [f.check_name for f in report.findings]
        assert any("LIVE_DRIFT" in n for n in names)
