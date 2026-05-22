"""RiskEngine — pre-trade risk gate.

The engine is intentionally deterministic: it receives a fully populated
RiskContext, runs every configured check, and returns one RiskAssessment.  It
does not fetch market data or place orders.
"""
from __future__ import annotations

from typing import Iterable, Type

from src.core import get_logger
from src.risk.calculator import compute_risk_metrics
from src.risk.checks import ALL_CHECKS
from src.risk.checks.base import AbstractRiskCheck
from src.risk.config import RiskConfig, risk_config
from src.risk.models import RiskAssessment, RiskCheckResult, RiskContext

_log = get_logger("risk.engine")


class RiskEngine:
    """Runs all pre-trade risk checks and sizes the approved quantity."""

    def __init__(
        self,
        config: RiskConfig = risk_config,
        checks: Iterable[Type[AbstractRiskCheck]] = ALL_CHECKS,
    ) -> None:
        self.config = config
        self.checks = [check(config) for check in checks]

    def evaluate(self, ctx: RiskContext) -> RiskAssessment:
        metrics = compute_risk_metrics(
            price_history=ctx.price_history,
            order_value=ctx.request.order_value,
            avg_daily_volume=ctx.avg_daily_volume,
            avg_daily_volume_krw=ctx.avg_daily_volume_krw,
            current_price=ctx.request.price,
            prev_close=ctx.prev_close,
            config=self.config,
        )

        results = [check.safe_evaluate(ctx) for check in self.checks]
        metric_result = self._metric_warning(ctx, metrics.slippage_est_pct)
        if metric_result:
            results.append(metric_result)

        blocking = [r.check_name for r in results if r.severity == "BLOCK"]
        warnings = [r.check_name for r in results if r.severity == "WARN"]
        emergencies = [r.check_name for r in results if r.severity == "EMERGENCY"]

        requested_qty = ctx.request.quantity
        max_allowed_qty = self._max_allowed_quantity(ctx, results)
        recommended_qty = min(requested_qty, max_allowed_qty)

        if emergencies:
            verdict = "EMERGENCY_STOP"
            allowed = False
            recommended_qty = 0
        elif blocking or recommended_qty <= 0:
            verdict = "BLOCKED"
            allowed = False
            recommended_qty = 0
        elif warnings:
            verdict = "WARNED"
            allowed = True
            recommended_qty = max(1, int(recommended_qty * 0.5))
        else:
            verdict = "APPROVED"
            allowed = True

        assessment = RiskAssessment(
            ticker=ctx.request.ticker,
            action=ctx.request.action,
            is_allowed=allowed,
            final_verdict=verdict,
            requested_quantity=requested_qty,
            max_allowed_quantity=max_allowed_qty,
            recommended_quantity=recommended_qty,
            checks=results,
            blocking_checks=blocking + emergencies,
            warning_checks=warnings,
            metrics=metrics,
        )
        _log.info(assessment.summary())
        return assessment

    def _metric_warning(
        self,
        ctx: RiskContext,
        slippage_pct: float | None,
    ) -> RiskCheckResult | None:
        if slippage_pct is None:
            return None
        if slippage_pct <= self.config.max_slippage_warn_pct:
            return None
        return RiskCheckResult(
            check_name="slippage_estimate",
            severity="WARN",
            reason=(
                f"예상 슬리피지 {slippage_pct:.2f}% "
                f"(경고 기준: {self.config.max_slippage_warn_pct:.2f}%)"
            ),
            details={
                "ticker": ctx.request.ticker,
                "slippage_est_pct": slippage_pct,
                "warn_pct": self.config.max_slippage_warn_pct,
            },
        )

    def _max_allowed_quantity(
        self,
        ctx: RiskContext,
        results: list[RiskCheckResult],
    ) -> int:
        caps = [
            int(r.details["max_allowed_quantity"])
            for r in results
            if "max_allowed_quantity" in r.details
        ]
        return min(caps) if caps else ctx.request.quantity
