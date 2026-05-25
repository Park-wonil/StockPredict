"""PortfolioRiskEngine — orchestrates all portfolio-aware pre-execution checks.

Integration:
    engine = PortfolioRiskEngine(db_path=Path("data/trading.db"))
    verdict = engine.evaluate(ctx, portfolio_state, regime="NORMAL")
    if verdict.verdict == "REJECT":
        raise PortfolioBlockedError(verdict.reason)
    # after confirmed submit:
    engine.on_order_submitted(ctx)
    # after fill confirmed:
    engine.on_order_filled(order_id)
    # after cancel:
    engine.on_order_cancelled(order_id)
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from src.execution.portfolio.contention import CrossStrategyContentionGuard
from src.execution.portfolio.correlation import CorrelationExposureMonitor
from src.execution.portfolio.exposure import ExposureTracker
from src.execution.portfolio.kill_switch import PortfolioKillSwitch
from src.execution.portfolio.liquidity_bucket import LiquidityBucketRisk
from src.execution.portfolio.models import (
    ExposureSnapshot,
    PortfolioCheckResult,
    PortfolioOrderContext,
    PortfolioRiskVerdict,
)
from src.execution.portfolio.regime_limits import RegimeAwareExposureLimits
from src.execution.portfolio.replay import PortfolioReplayLayer
from src.execution.portfolio.sector_guard import SectorConcentrationGuard

_log = logging.getLogger("execution.portfolio.engine")

_VERDICT_ORDER = ("REJECT", "THROTTLE", "WARN", "ALLOW")


class PortfolioBlockedError(RuntimeError):
    """Raised when portfolio risk check rejects an order."""
    def __init__(self, verdict: PortfolioRiskVerdict) -> None:
        super().__init__(verdict.reason)
        self.verdict = verdict


def _merge_verdict(checks: List[PortfolioCheckResult]) -> str:
    """Most severe verdict wins."""
    for v in _VERDICT_ORDER:
        if any(c.verdict == v for c in checks):
            return v
    return "ALLOW"


class PortfolioRiskEngine:
    """Pre-execution portfolio-level risk gate.

    Run AFTER per-order AdaptiveExecutionPolicyEngine check.
    Evaluates aggregate exposure, sector/ticker concentration, liquidity,
    correlation clusters, cross-strategy contention, and regime limits.

    State: ExposureTracker maintains in-flight orders across calls.
    Thread-safe: all sub-components are thread-safe.
    """

    def __init__(
        self,
        db_path: Path,
        *,
        max_sector_pct: float = 0.30,
        max_ticker_pct: float = 0.20,
        hard_block_adv_rate: float = 0.25,
        max_gross_exposure: float = 0.95,
        max_daily_loss_pct: float = 0.05,
        persist_decisions: bool = True,
    ) -> None:
        self._tracker        = ExposureTracker()
        self._sector_guard   = SectorConcentrationGuard(
            max_sector_pct=max_sector_pct,
            max_ticker_pct=max_ticker_pct,
        )
        self._liquidity      = LiquidityBucketRisk(hard_block_rate=hard_block_adv_rate)
        self._correlation    = CorrelationExposureMonitor()
        self._contention     = CrossStrategyContentionGuard()
        self._kill_switch    = PortfolioKillSwitch(
            max_gross_exposure=max_gross_exposure,
            max_daily_loss_pct=max_daily_loss_pct,
        )
        self._regime_limits  = RegimeAwareExposureLimits()
        self._replay         = PortfolioReplayLayer(db_path) if persist_decisions else None
        self._persist        = persist_decisions

        _log.info("[PORTFOLIO-ENGINE] initialized db=%s", db_path)

    # ── primary API ───────────────────────────────────────────────────────────

    def evaluate(
        self,
        ctx: PortfolioOrderContext,
        portfolio_state,           # src.risk.models.PortfolioState
        *,
        regime: str = "NORMAL",
        today_pnl_pct: float = 0.0,
    ) -> PortfolioRiskVerdict:
        """Evaluate portfolio risk for a candidate order.

        Returns PortfolioRiskVerdict. Does NOT register the order as pending —
        call on_order_submitted() after the broker submit succeeds.
        """
        positions = getattr(portfolio_state, "positions", {})
        portfolio_value = getattr(portfolio_state, "total_value", 0.0)
        is_existing = ctx.ticker in positions and ctx.side == "BUY"

        snapshot = self._tracker.snapshot(portfolio_value, positions, ctx)

        checks: List[PortfolioCheckResult] = []

        # 1. Portfolio kill switch (fastest check — short-circuit)
        if self._kill_switch.is_active():
            if ctx.side == "BUY":
                verdict = _make_verdict(
                    "REJECT",
                    "포트폴리오 긴급 정지 활성: 모든 매수 차단",
                    ["PORTFOLIO_KILL_SWITCH"],
                    [],
                    None,
                    snapshot,
                )
                self._persist_decision(ctx, verdict, regime)
                return verdict

        # 2. Kill switch evaluation (might trip on this order's snapshot)
        ks_reason = self._kill_switch.evaluate(ctx.side, snapshot, today_pnl_pct)
        if ks_reason:
            self._kill_switch.trip(ks_reason)
            verdict = _make_verdict(
                "REJECT",
                f"포트폴리오 긴급 정지: {ks_reason}",
                ["PORTFOLIO_KILL_SWITCH"],
                [],
                None,
                snapshot,
            )
            self._persist_decision(ctx, verdict, regime)
            return verdict

        # 3. Regime-aware exposure limits
        checks.append(self._regime_limits.check(ctx, snapshot, regime, is_existing))

        # 4. Sector + ticker concentration
        checks.append(self._sector_guard.check(ctx, snapshot, regime))

        # 5. Liquidity bucket (ADV participation)
        pending_same_ticker = self._tracker.pending_buys_for_ticker(ctx.ticker)
        checks.append(self._liquidity.check(ctx, pending_same_ticker))

        # 6. Cross-strategy contention
        checks.append(self._contention.check(ctx, self._tracker))

        # 7. Correlation cluster
        existing_tickers = list(positions.keys())
        checks.append(self._correlation.check(ctx, existing_tickers))

        # Aggregate verdict
        final_verdict = _merge_verdict(checks)
        blocking = [c.check_name for c in checks if c.verdict in ("REJECT", "THROTTLE")]
        warnings = [c.check_name for c in checks if c.verdict == "WARN"]

        throttle_qty: Optional[int] = None
        if final_verdict == "THROTTLE":
            throttle_qty = max(1, ctx.qty // 2)

        primary_reason = next(
            (c.reason for c in checks if c.verdict == final_verdict),
            "OK",
        )

        verdict = PortfolioRiskVerdict(
            verdict=final_verdict,            # type: ignore[arg-type]
            reason=primary_reason,
            blocking_checks=blocking,
            warning_checks=warnings,
            throttle_qty=throttle_qty,
            snapshot=snapshot,
            decided_at=datetime.now(timezone.utc).isoformat(),
            checks=checks,
        )

        _log.info(
            "[PORTFOLIO] %s %s qty=%d verdict=%s regime=%s gross=%.1f%%",
            ctx.ticker, ctx.side, ctx.qty,
            final_verdict, regime,
            snapshot.gross_exposure_pct * 100,
        )
        if blocking:
            _log.warning("[PORTFOLIO] blocking checks: %s", blocking)

        self._persist_decision(ctx, verdict, regime)
        return verdict

    # ── order lifecycle ───────────────────────────────────────────────────────

    def on_order_submitted(self, ctx: PortfolioOrderContext) -> None:
        """Call after broker accept — registers order as in-flight."""
        self._tracker.register_pending(ctx)

    def on_order_filled(self, order_id: str) -> None:
        """Call after confirmed fill — removes from in-flight tracker."""
        self._tracker.confirm_filled(order_id)

    def on_order_cancelled(self, order_id: str) -> None:
        """Call after cancel — removes from in-flight tracker."""
        self._tracker.cancel_pending(order_id)

    # ── correlation data ingestion ────────────────────────────────────────────

    def update_correlation(self, ticker_a: str, ticker_b: str, corr: float) -> None:
        self._correlation.update_correlation(ticker_a, ticker_b, corr)

    def update_correlations_batch(
        self, corr_map: Dict
    ) -> None:
        self._correlation.update_batch(corr_map)

    # ── kill switch control ───────────────────────────────────────────────────

    def reset_kill_switch(self, *, operator: str = "system") -> None:
        self._kill_switch.reset(operator=operator)

    def kill_switch_status(self) -> dict:
        return self._kill_switch.status()

    def trip_kill_switch(self, reason: str) -> None:
        self._kill_switch.trip(reason)

    # ── exposure query ────────────────────────────────────────────────────────

    def current_snapshot(
        self,
        portfolio_value: float,
        positions: Dict,
    ) -> ExposureSnapshot:
        return self._tracker.snapshot(portfolio_value, positions, ctx=None)

    def pending_orders(self):
        return self._tracker.pending_list()

    # ── replay queries ────────────────────────────────────────────────────────

    def replay_ticker(self, ticker: str, *, since_days: int = 7) -> list:
        if self._replay is None:
            return []
        return self._replay.query_ticker(ticker, since_days=since_days)

    def replay_date(self, date_str: Optional[str] = None) -> list:
        if self._replay is None:
            return []
        return self._replay.query_date(date_str)

    def exposure_timeline(self, *, limit: int = 48) -> list:
        if self._replay is None:
            return []
        return self._replay.recent_exposure_snapshots(limit=limit)

    # ── internal ─────────────────────────────────────────────────────────────

    def _persist_decision(
        self,
        ctx: PortfolioOrderContext,
        verdict: PortfolioRiskVerdict,
        regime: str,
    ) -> None:
        if self._replay is None:
            return
        try:
            self._replay.persist(ctx, verdict, regime)
        except Exception as e:
            _log.debug("[PORTFOLIO] persist failed: %s", e)


def _make_verdict(
    verdict: str,
    reason: str,
    blocking: List[str],
    warnings: List[str],
    throttle_qty: Optional[int],
    snapshot: ExposureSnapshot,
) -> PortfolioRiskVerdict:
    return PortfolioRiskVerdict(
        verdict=verdict,        # type: ignore[arg-type]
        reason=reason,
        blocking_checks=blocking,
        warning_checks=warnings,
        throttle_qty=throttle_qty,
        snapshot=snapshot,
        decided_at=datetime.now(timezone.utc).isoformat(),
    )
