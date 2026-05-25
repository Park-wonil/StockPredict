"""Portfolio-aware execution risk control — regression tests.

커버리지:
  - ExposureTracker: pending 등록/확인/취소/TTL 만료/스냅샷 계산
  - SectorConcentrationGuard: 섹터/티커 집중도, 레짐 조정
  - LiquidityBucketRisk: ADV 참여율, 누적 참여율
  - CorrelationExposureMonitor: 클러스터 감지, TTL 만료
  - CrossStrategyContentionGuard: 양방향/동방향/중복 전략
  - PortfolioKillSwitch: trip/reset/evaluate
  - RegimeAwareExposureLimits: 레짐별 한도, VI_HEAVY 신규 포지션 차단
  - PortfolioRiskEngine: 통합 평가, 킬스위치 통합
  - PortfolioReplayLayer: persist/query (in-memory SQLite)
"""
from __future__ import annotations

import time
import sqlite3
import tempfile
import uuid
from pathlib import Path
from dataclasses import dataclass
from typing import Dict, Optional
from unittest.mock import MagicMock

import pytest

from src.execution.portfolio.models import (
    ExposureSnapshot, PortfolioCheckResult, PortfolioOrderContext,
)
from src.execution.portfolio.exposure import ExposureTracker
from src.execution.portfolio.sector_guard import SectorConcentrationGuard
from src.execution.portfolio.liquidity_bucket import LiquidityBucketRisk
from src.execution.portfolio.correlation import CorrelationExposureMonitor
from src.execution.portfolio.contention import CrossStrategyContentionGuard
from src.execution.portfolio.kill_switch import PortfolioKillSwitch
from src.execution.portfolio.regime_limits import RegimeAwareExposureLimits
from src.execution.portfolio.engine import PortfolioRiskEngine, PortfolioBlockedError
from src.execution.portfolio.replay import PortfolioReplayLayer


# ── fixtures ──────────────────────────────────────────────────────────────────

@dataclass
class _FakePosition:
    ticker: str
    quantity: int
    avg_price: float
    current_price: float
    sector: Optional[str] = None

    @property
    def market_value(self) -> float:
        return self.quantity * self.current_price


@dataclass
class _FakePortfolioState:
    total_value: float
    cash: float
    positions: Dict[str, _FakePosition]
    today_pnl_pct: float = 0.0


def _ctx(
    ticker="005930",
    side="BUY",
    qty=10,
    order_value=500_000.0,
    sector="반도체",
    strategy_id="momentum",
    adv_krw=None,
    order_id=None,
) -> PortfolioOrderContext:
    return PortfolioOrderContext(
        order_id=order_id or str(uuid.uuid4()),
        ticker=ticker,
        side=side,
        qty=qty,
        order_value=order_value,
        sector=sector,
        strategy_id=strategy_id,
        adv_krw=adv_krw,
    )


def _state(
    total_value=10_000_000.0,
    cash=5_000_000.0,
    positions=None,
) -> _FakePortfolioState:
    return _FakePortfolioState(
        total_value=total_value,
        cash=cash,
        positions=positions or {},
    )


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "test_trading.db"


# ── ExposureTracker ───────────────────────────────────────────────────────────

class TestExposureTracker:
    def test_register_and_snapshot_includes_pending(self):
        tracker = ExposureTracker()
        ctx = _ctx(ticker="005930", side="BUY", qty=10, order_value=500_000, sector="반도체")
        tracker.register_pending(ctx)

        snap = tracker.snapshot(10_000_000, {}, ctx=None)
        assert snap.pending_count == 1
        assert snap.pending_value == 500_000

    def test_register_idempotent(self):
        tracker = ExposureTracker()
        ctx = _ctx(order_id="dup-001")
        tracker.register_pending(ctx)
        tracker.register_pending(ctx)  # second call must be a no-op
        assert tracker.pending_count() == 1

    def test_confirm_filled_removes_pending(self):
        tracker = ExposureTracker()
        ctx = _ctx(order_id="fill-001")
        tracker.register_pending(ctx)
        tracker.confirm_filled("fill-001")
        assert tracker.pending_count() == 0

    def test_cancel_pending_removes(self):
        tracker = ExposureTracker()
        ctx = _ctx(order_id="cancel-001")
        tracker.register_pending(ctx)
        tracker.cancel_pending("cancel-001")
        assert tracker.pending_count() == 0

    def test_prune_expired_removes_stale(self):
        tracker = ExposureTracker(pending_ttl_sec=0.05)  # 50ms TTL
        ctx = _ctx(order_id="stale-001")
        tracker.register_pending(ctx)
        time.sleep(0.1)
        removed = tracker.prune_expired()
        assert removed == 1
        assert tracker.pending_count() == 0

    def test_snapshot_projects_candidate_order(self):
        tracker = ExposureTracker()
        positions = {
            "000660": _FakePosition("000660", 10, 100_000, 100_000, sector="반도체"),
        }
        ctx = _ctx(ticker="005930", side="BUY", qty=5, order_value=250_000, sector="반도체")
        snap = tracker.snapshot(2_000_000, positions, ctx=ctx)

        # 1_000_000 (position) + 250_000 (new order) = 1_250_000 / 2_000_000 = 62.5%
        assert abs(snap.gross_exposure_pct - 0.625) < 0.001
        assert snap.sector_breakdown.get("반도체", 0) > 0.5

    def test_snapshot_ticker_breakdown_includes_candidate(self):
        tracker = ExposureTracker()
        ctx = _ctx(ticker="005930", order_value=300_000, sector="반도체")
        snap = tracker.snapshot(1_000_000, {}, ctx=ctx)
        assert "005930" in snap.ticker_breakdown
        assert abs(snap.ticker_breakdown["005930"] - 0.30) < 0.001

    def test_pending_buys_for_ticker(self):
        tracker = ExposureTracker()
        ctx1 = _ctx(ticker="005930", order_id="a1", order_value=100_000)
        ctx2 = _ctx(ticker="005930", order_id="a2", order_value=200_000)
        ctx3 = _ctx(ticker="000660", order_id="a3", order_value=500_000)
        tracker.register_pending(ctx1)
        tracker.register_pending(ctx2)
        tracker.register_pending(ctx3)
        assert tracker.pending_buys_for_ticker("005930") == 300_000
        assert tracker.pending_buys_for_ticker("000660") == 500_000


# ── SectorConcentrationGuard ──────────────────────────────────────────────────

class TestSectorConcentrationGuard:
    def _make_snap(self, sector_pct: float, ticker_pct: float, sector="반도체", ticker="005930"):
        return ExposureSnapshot(
            ts="2026-01-01T00:00:00+00:00",
            portfolio_value=10_000_000,
            gross_exposure_pct=sector_pct,
            net_exposure_pct=sector_pct,
            largest_ticker_pct=ticker_pct,
            largest_sector_pct=sector_pct,
            pending_count=0,
            pending_value=0,
            sector_breakdown={sector: sector_pct},
            ticker_breakdown={ticker: ticker_pct},
            liquidity_at_risk_pct=0.0,
        )

    def test_allow_under_limits(self):
        guard = SectorConcentrationGuard()
        snap = self._make_snap(0.20, 0.10)
        result = guard.check(_ctx(), snap, regime="NORMAL")
        assert result.verdict == "ALLOW"

    def test_reject_sector_over_limit(self):
        guard = SectorConcentrationGuard(max_sector_pct=0.30)
        snap = self._make_snap(0.35, 0.10)
        result = guard.check(_ctx(), snap, regime="NORMAL")
        assert result.verdict == "REJECT"
        assert "SECTOR_CONCENTRATION" in result.check_name

    def test_reject_ticker_over_limit(self):
        guard = SectorConcentrationGuard(max_ticker_pct=0.20)
        snap = self._make_snap(0.20, 0.25)
        result = guard.check(_ctx(), snap, regime="NORMAL")
        assert result.verdict == "REJECT"
        assert "TICKER_CONCENTRATION" in result.check_name

    def test_warn_sector_between_thresholds(self):
        guard = SectorConcentrationGuard(max_sector_pct=0.30, warn_sector_pct=0.25)
        snap = self._make_snap(0.27, 0.10)
        result = guard.check(_ctx(), snap, regime="NORMAL")
        assert result.verdict == "WARN"

    def test_vi_heavy_tightens_limits(self):
        guard = SectorConcentrationGuard(max_sector_pct=0.30)
        # 0.30 * 0.50 = 0.15 effective limit in VI_HEAVY
        snap = self._make_snap(0.20, 0.05)
        result = guard.check(_ctx(), snap, regime="VI_HEAVY")
        assert result.verdict == "REJECT"  # 0.20 > 0.15

    def test_volatility_expansion_tightening(self):
        guard = SectorConcentrationGuard(max_sector_pct=0.30)
        snap = self._make_snap(0.23, 0.05)
        result = guard.check(_ctx(), snap, regime="VOLATILITY_EXPANSION")
        # 0.30 * 0.75 = 0.225 → 0.23 > 0.225 → REJECT
        assert result.verdict == "REJECT"


# ── LiquidityBucketRisk ───────────────────────────────────────────────────────

class TestLiquidityBucketRisk:
    def test_allow_low_participation(self):
        liq = LiquidityBucketRisk()
        ctx = _ctx(order_value=100_000, adv_krw=5_000_000)  # 2% participation
        result = liq.check(ctx)
        assert result.verdict == "ALLOW"

    def test_warn_medium_participation(self):
        liq = LiquidityBucketRisk(warn_rate=0.10, hard_block_rate=0.25)
        ctx = _ctx(order_value=600_000, adv_krw=5_000_000)  # 12%
        result = liq.check(ctx)
        assert result.verdict == "WARN"

    def test_reject_hard_block_rate(self):
        liq = LiquidityBucketRisk(hard_block_rate=0.25)
        ctx = _ctx(order_value=1_500_000, adv_krw=5_000_000)  # 30%
        result = liq.check(ctx)
        assert result.verdict == "REJECT"
        assert "LIQUIDITY_BUCKET" in result.check_name

    def test_reject_aggregate_block(self):
        liq = LiquidityBucketRisk(hard_block_rate=0.25, aggregate_block_rate=0.35)
        # new order 10%, existing 30% = 40% > 35% aggregate limit
        ctx = _ctx(order_value=500_000, adv_krw=5_000_000)
        pending_same = 1_500_000  # 30% already pending
        result = liq.check(ctx, pending_same_ticker_buy_value=pending_same)
        assert result.verdict == "REJECT"
        assert "AGGREGATE" in result.check_name

    def test_warn_no_adv_data(self):
        liq = LiquidityBucketRisk()
        ctx = _ctx(adv_krw=None)
        result = liq.check(ctx)
        assert result.verdict == "WARN"
        assert "ADV 데이터 없음" in result.reason


# ── CorrelationExposureMonitor ────────────────────────────────────────────────

class TestCorrelationExposureMonitor:
    def test_allow_when_no_corr_data(self):
        mon = CorrelationExposureMonitor()
        ctx = _ctx(ticker="005930")
        result = mon.check(ctx, existing_tickers=["000660", "035720"])
        assert result.verdict == "WARN"  # data gap → WARN
        assert "데이터 없음" in result.reason

    def test_allow_below_thresholds(self):
        mon = CorrelationExposureMonitor(high_corr_threshold=0.75)
        mon.update_correlation("005930", "000660", 0.40)
        ctx = _ctx(ticker="005930")
        result = mon.check(ctx, existing_tickers=["000660"])
        assert result.verdict == "ALLOW"

    def test_warn_moderate_correlation(self):
        mon = CorrelationExposureMonitor(high_corr_threshold=0.75, warn_corr_threshold=0.60)
        mon.update_correlation("005930", "000660", 0.65)
        ctx = _ctx(ticker="005930")
        result = mon.check(ctx, existing_tickers=["000660"])
        assert result.verdict == "WARN"

    def test_reject_large_high_corr_cluster(self):
        mon = CorrelationExposureMonitor(
            high_corr_threshold=0.75, cluster_reject_size=4
        )
        for t in ["A", "B", "C"]:
            mon.update_correlation("005930", t, 0.80)
        ctx = _ctx(ticker="005930")
        result = mon.check(ctx, existing_tickers=["A", "B", "C"])
        # cluster_size = 3 existing + 1 new = 4 → REJECT
        assert result.verdict == "REJECT"

    def test_corr_cache_ttl_expiry(self):
        mon = CorrelationExposureMonitor()
        mon._corr[frozenset({"005930", "000660"})] = (0.9, time.monotonic() - 7200)
        corr = mon.get_correlation("005930", "000660")
        assert corr is None  # expired

    def test_sell_exempt_from_cluster_check(self):
        mon = CorrelationExposureMonitor()
        for t in ["A", "B", "C"]:
            mon.update_correlation("005930", t, 0.95)
        ctx = _ctx(ticker="005930", side="SELL")
        result = mon.check(ctx, existing_tickers=["A", "B", "C"])
        assert result.verdict == "ALLOW"

    def test_batch_update(self):
        mon = CorrelationExposureMonitor()
        mon.update_batch({("005930", "000660"): 0.8, ("005930", "035720"): 0.5})
        assert mon.get_correlation("005930", "000660") == 0.8
        assert mon.get_correlation("005930", "035720") == 0.5
        assert mon.cache_size() == 2


# ── CrossStrategyContentionGuard ─────────────────────────────────────────────

class TestCrossStrategyContentionGuard:
    def test_allow_no_pending(self):
        guard = CrossStrategyContentionGuard()
        tracker = ExposureTracker()
        result = guard.check(_ctx(), tracker)
        assert result.verdict == "ALLOW"

    def test_reject_opposite_side_cross_strategy(self):
        guard = CrossStrategyContentionGuard()
        tracker = ExposureTracker()
        # Strategy A placed a SELL, now Strategy B wants to BUY same ticker
        sell_ctx = _ctx(ticker="005930", side="SELL", strategy_id="stratA", order_id="s1")
        tracker.register_pending(sell_ctx)

        buy_ctx = _ctx(ticker="005930", side="BUY", strategy_id="stratB", order_id="b1")
        result = guard.check(buy_ctx, tracker)
        assert result.verdict == "REJECT"
        assert "양방향" in result.reason

    def test_warn_same_side_cross_strategy(self):
        guard = CrossStrategyContentionGuard()
        tracker = ExposureTracker()
        existing = _ctx(ticker="005930", side="BUY", strategy_id="stratA", order_id="e1")
        tracker.register_pending(existing)

        new = _ctx(ticker="005930", side="BUY", strategy_id="stratB", order_id="n1")
        result = guard.check(new, tracker)
        assert result.verdict == "WARN"
        assert "경합" in result.reason

    def test_warn_same_strategy_duplicate(self):
        guard = CrossStrategyContentionGuard()
        tracker = ExposureTracker()
        existing = _ctx(ticker="005930", side="BUY", strategy_id="momentum", order_id="e2")
        tracker.register_pending(existing)

        new = _ctx(ticker="005930", side="BUY", strategy_id="momentum", order_id="n2")
        result = guard.check(new, tracker)
        assert result.verdict == "WARN"
        assert "중복" in result.reason

    def test_no_contention_different_ticker(self):
        guard = CrossStrategyContentionGuard()
        tracker = ExposureTracker()
        existing = _ctx(ticker="000660", side="BUY", strategy_id="stratA", order_id="e3")
        tracker.register_pending(existing)

        new = _ctx(ticker="005930", side="BUY", strategy_id="stratB", order_id="n3")
        result = guard.check(new, tracker)
        assert result.verdict == "ALLOW"


# ── PortfolioKillSwitch ───────────────────────────────────────────────────────

class TestPortfolioKillSwitch:
    def _dummy_snap(self, gross=0.50, liq_at_risk=0.05):
        return ExposureSnapshot(
            ts="t", portfolio_value=10_000_000,
            gross_exposure_pct=gross, net_exposure_pct=gross,
            largest_ticker_pct=0.1, largest_sector_pct=0.2,
            pending_count=0, pending_value=0,
            sector_breakdown={}, ticker_breakdown={},
            liquidity_at_risk_pct=liq_at_risk,
        )

    def test_not_active_by_default(self):
        ks = PortfolioKillSwitch()
        assert not ks.is_active()

    def test_trip_and_active(self):
        ks = PortfolioKillSwitch()
        ks.trip("test reason")
        assert ks.is_active()
        assert ks.status()["reason"] == "test reason"

    def test_trip_idempotent(self):
        ks = PortfolioKillSwitch()
        ks.trip("first")
        ks.trip("second")
        # reason should be from first trip
        assert ks.status()["reason"] == "first"

    def test_reset_clears_state(self):
        ks = PortfolioKillSwitch()
        ks.trip("test")
        ks.reset(operator="ops")
        assert not ks.is_active()
        assert ks.status()["reason"] is None

    def test_evaluate_gross_exposure_trip(self):
        ks = PortfolioKillSwitch(max_gross_exposure=0.95)
        snap = self._dummy_snap(gross=0.97)
        reason = ks.evaluate("BUY", snap, today_pnl_pct=0.0)
        assert reason is not None
        assert "노출도" in reason

    def test_evaluate_daily_loss_trip(self):
        ks = PortfolioKillSwitch(max_daily_loss_pct=0.05)
        snap = self._dummy_snap(gross=0.50)
        reason = ks.evaluate("BUY", snap, today_pnl_pct=-0.06)
        assert reason is not None
        assert "손실" in reason

    def test_evaluate_liquidity_at_risk_trip(self):
        ks = PortfolioKillSwitch(max_liquidity_at_risk=0.25)
        snap = self._dummy_snap(gross=0.50, liq_at_risk=0.30)
        reason = ks.evaluate("BUY", snap, today_pnl_pct=0.0)
        assert reason is not None
        assert "유동성" in reason

    def test_sell_always_allowed(self):
        ks = PortfolioKillSwitch(max_gross_exposure=0.10)  # very tight
        snap = self._dummy_snap(gross=0.99)
        reason = ks.evaluate("SELL", snap, today_pnl_pct=-0.99)
        assert reason is None  # SELL always passes

    def test_no_trip_under_normal_conditions(self):
        ks = PortfolioKillSwitch()
        snap = self._dummy_snap(gross=0.50)
        reason = ks.evaluate("BUY", snap, today_pnl_pct=0.01)
        assert reason is None


# ── RegimeAwareExposureLimits ─────────────────────────────────────────────────

class TestRegimeAwareExposureLimits:
    def _snap(self, gross):
        return ExposureSnapshot(
            ts="t", portfolio_value=10_000_000,
            gross_exposure_pct=gross, net_exposure_pct=gross,
            largest_ticker_pct=0.05, largest_sector_pct=0.10,
            pending_count=0, pending_value=0,
            sector_breakdown={}, ticker_breakdown={},
            liquidity_at_risk_pct=0.0,
        )

    def test_normal_allow(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.70)
        result = lim.check(_ctx(), snap, "NORMAL")
        assert result.verdict == "ALLOW"

    def test_normal_warn(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.85)
        result = lim.check(_ctx(), snap, "NORMAL")
        assert result.verdict == "WARN"

    def test_normal_reject(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.92)
        result = lim.check(_ctx(), snap, "NORMAL")
        assert result.verdict == "REJECT"

    def test_opening_auction_lower_cap(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.55)  # over 50% OPENING cap
        result = lim.check(_ctx(), snap, "OPENING_AUCTION")
        assert result.verdict == "REJECT"

    def test_vi_heavy_blocks_new_position(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.20)  # under all limits
        ctx = _ctx(ticker="005930")
        result = lim.check(ctx, snap, "VI_HEAVY", is_existing_position=False)
        assert result.verdict == "REJECT"
        assert "신규 포지션" in result.reason

    def test_vi_heavy_allows_existing_position_add(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.25)  # under VI_HEAVY 40% cap
        result = lim.check(_ctx(), snap, "VI_HEAVY", is_existing_position=True)
        assert result.verdict == "ALLOW"

    def test_vi_heavy_sell_always_allowed(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.20)
        ctx = _ctx(side="SELL")
        result = lim.check(ctx, snap, "VI_HEAVY", is_existing_position=False)
        # block_new_positions only applies to BUY
        assert result.verdict == "ALLOW"

    def test_unknown_regime_uses_normal(self):
        lim = RegimeAwareExposureLimits()
        snap = self._snap(0.70)
        result = lim.check(_ctx(), snap, "UNKNOWN_REGIME")
        assert result.verdict == "ALLOW"


# ── PortfolioRiskEngine (integration) ─────────────────────────────────────────

class TestPortfolioRiskEngine:
    def _make_engine(self, db_path):
        return PortfolioRiskEngine(
            db_path=db_path,
            max_sector_pct=0.30,
            max_ticker_pct=0.20,
            hard_block_adv_rate=0.25,
            max_gross_exposure=0.95,
            max_daily_loss_pct=0.05,
        )

    def test_allow_safe_order(self, db_path):
        engine = self._make_engine(db_path)
        ctx = _ctx(order_value=200_000, adv_krw=10_000_000)
        state = _state(total_value=10_000_000)
        verdict = engine.evaluate(ctx, state, regime="NORMAL")
        assert verdict.verdict in ("ALLOW", "WARN")

    def test_reject_kill_switch_active(self, db_path):
        engine = self._make_engine(db_path)
        engine.trip_kill_switch("manual test trip")
        ctx = _ctx(side="BUY")
        state = _state()
        verdict = engine.evaluate(ctx, state)
        assert verdict.verdict == "REJECT"
        assert "PORTFOLIO_KILL_SWITCH" in verdict.blocking_checks

    def test_sell_passes_kill_switch(self, db_path):
        engine = self._make_engine(db_path)
        engine.trip_kill_switch("test")
        ctx = _ctx(side="SELL")
        state = _state()
        verdict = engine.evaluate(ctx, state)
        # SELL bypasses kill switch
        assert verdict.verdict in ("ALLOW", "WARN")

    def test_reject_sector_overconcentration(self, db_path):
        engine = self._make_engine(db_path)
        # Portfolio: 반도체 already 28% of 10M = 2.8M
        positions = {
            "000660": _FakePosition("000660", 28, 100_000, 100_000, sector="반도체"),
        }
        state = _state(total_value=10_000_000, positions=positions)
        # New order: 반도체 500K → projected 33% > 30% cap
        ctx = _ctx(ticker="005930", order_value=500_000, sector="반도체")
        verdict = engine.evaluate(ctx, state)
        assert verdict.verdict == "REJECT"

    def test_reject_high_adv_participation(self, db_path):
        engine = self._make_engine(db_path)
        state = _state()
        ctx = _ctx(order_value=1_500_000, adv_krw=5_000_000)  # 30% > 25% hard block
        verdict = engine.evaluate(ctx, state)
        assert verdict.verdict == "REJECT"

    def test_on_order_submitted_registers_pending(self, db_path):
        engine = self._make_engine(db_path)
        ctx = _ctx(order_id="submit-001")
        engine.on_order_submitted(ctx)
        assert engine._tracker.pending_count() == 1

    def test_on_order_filled_clears_pending(self, db_path):
        engine = self._make_engine(db_path)
        ctx = _ctx(order_id="fill-002")
        engine.on_order_submitted(ctx)
        engine.on_order_filled("fill-002")
        assert engine._tracker.pending_count() == 0

    def test_on_order_cancelled_clears_pending(self, db_path):
        engine = self._make_engine(db_path)
        ctx = _ctx(order_id="cancel-002")
        engine.on_order_submitted(ctx)
        engine.on_order_cancelled("cancel-002")
        assert engine._tracker.pending_count() == 0

    def test_kill_switch_trips_on_gross_breach(self, db_path):
        engine = PortfolioRiskEngine(
            db_path=db_path,
            max_gross_exposure=0.50,  # very tight for test
        )
        # Portfolio 60% invested
        positions = {
            "005930": _FakePosition("005930", 60, 100_000, 100_000, sector="반도체"),
        }
        state = _state(total_value=10_000_000, positions=positions)
        ctx = _ctx(order_value=100_000, sector="반도체")
        verdict = engine.evaluate(ctx, state)
        assert verdict.verdict == "REJECT"
        assert engine._kill_switch.is_active()

    def test_reset_kill_switch(self, db_path):
        engine = self._make_engine(db_path)
        engine.trip_kill_switch("test")
        assert engine._kill_switch.is_active()
        engine.reset_kill_switch(operator="ops")
        assert not engine._kill_switch.is_active()

    def test_correlation_update_and_check(self, db_path):
        engine = self._make_engine(db_path)
        # Seed high correlations: 005930 ↔ A, B, C → cluster of 4 → REJECT
        for t in ["A", "B", "C"]:
            engine.update_correlation("005930", t, 0.90)
        positions = {
            "A": _FakePosition("A", 1, 100_000, 100_000, sector="반도체"),
            "B": _FakePosition("B", 1, 100_000, 100_000, sector="반도체"),
            "C": _FakePosition("C", 1, 100_000, 100_000, sector="반도체"),
        }
        state = _state(total_value=10_000_000, positions=positions)
        ctx = _ctx(ticker="005930", order_value=100_000)
        verdict = engine.evaluate(ctx, state)
        assert verdict.verdict == "REJECT"
        assert "CORRELATION_EXPOSURE" in verdict.blocking_checks

    def test_decisions_persisted_to_db(self, db_path):
        engine = self._make_engine(db_path)
        ctx = _ctx(ticker="005930", order_value=100_000)
        state = _state()
        engine.evaluate(ctx, state)
        rows = engine.replay_ticker("005930", since_days=1)
        assert len(rows) >= 1
        assert rows[0]["ticker"] == "005930"

    def test_vi_heavy_blocks_new_buy(self, db_path):
        engine = self._make_engine(db_path)
        state = _state()  # no existing 005930 position
        ctx = _ctx(ticker="005930", side="BUY", order_value=100_000)
        verdict = engine.evaluate(ctx, state, regime="VI_HEAVY")
        assert verdict.verdict == "REJECT"
        assert "REGIME_NEW_POSITION_BLOCK" in verdict.blocking_checks


# ── PortfolioReplayLayer ──────────────────────────────────────────────────────

class TestPortfolioReplayLayer:
    def _make_verdict(self, verdict="ALLOW", ticker="005930"):
        from src.execution.portfolio.models import PortfolioRiskVerdict
        from datetime import datetime, timezone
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

    def test_persist_and_query_ticker(self, db_path):
        replay = PortfolioReplayLayer(db_path)
        ctx = _ctx(ticker="005930")
        verdict = self._make_verdict("ALLOW", "005930")
        replay.persist(ctx, verdict)
        rows = replay.query_ticker("005930", since_days=1)
        assert len(rows) == 1
        assert rows[0]["ticker"] == "005930"
        assert rows[0]["verdict"] == "ALLOW"

    def test_persist_and_query_date(self, db_path):
        replay = PortfolioReplayLayer(db_path)
        ctx = _ctx(ticker="000660")
        verdict = self._make_verdict("REJECT", "000660")
        replay.persist(ctx, verdict)
        from datetime import datetime
        import pytz
        kst = pytz.timezone("Asia/Seoul")
        today = datetime.now(kst).strftime("%Y-%m-%d")
        rows = replay.query_date(today)
        assert any(r["ticker"] == "000660" for r in rows)

    def test_multiple_persists_all_queryable(self, db_path):
        replay = PortfolioReplayLayer(db_path)
        for i in range(5):
            ctx = _ctx(ticker="005930", order_id=f"order-{i}")
            verdict = self._make_verdict("ALLOW")
            replay.persist(ctx, verdict)
        rows = replay.query_ticker("005930", since_days=1)
        assert len(rows) == 5

    def test_exposure_timeline(self, db_path):
        replay = PortfolioReplayLayer(db_path)
        ctx = _ctx()
        verdict = self._make_verdict()
        replay.persist(ctx, verdict)
        timeline = replay.recent_exposure_snapshots(limit=10)
        assert len(timeline) >= 1
        assert "gross_exposure_pct" in timeline[0]

    def test_query_with_verdict_filter(self, db_path):
        replay = PortfolioReplayLayer(db_path)
        for v in ["ALLOW", "REJECT", "WARN"]:
            ctx = _ctx(order_id=f"ord-{v}")
            replay.persist(ctx, self._make_verdict(v))
        rows = replay.query_ticker("005930", since_days=1, verdict_filter="REJECT")
        assert all(r["verdict"] == "REJECT" for r in rows)
        assert len(rows) == 1
