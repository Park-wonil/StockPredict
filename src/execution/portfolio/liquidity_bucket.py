"""LiquidityBucketRisk — ADV participation + simultaneous liquidity overlap detection."""
from __future__ import annotations

import logging

from src.execution.portfolio.models import PortfolioCheckResult, PortfolioOrderContext

_log = logging.getLogger("execution.portfolio.liquidity_bucket")

# Single-order ADV participation thresholds
_HARD_BLOCK_RATE = 0.25   # >25% of ADV in one order → always reject
_WARN_RATE       = 0.10   # >10% → warn

# Aggregate pending participation for same ticker
_AGG_BLOCK_RATE = 0.35    # total pending + new order > 35% ADV → reject
_AGG_WARN_RATE  = 0.20    # > 20% → warn


class LiquidityBucketRisk:
    """ADV-based order participation check with aggregate overlap detection.

    Prevents accumulation of multiple in-flight orders that together exceed
    safe ADV participation limits for a single ticker (simultaneous exit risk).
    """

    def __init__(
        self,
        hard_block_rate: float = _HARD_BLOCK_RATE,
        warn_rate: float = _WARN_RATE,
        aggregate_block_rate: float = _AGG_BLOCK_RATE,
        aggregate_warn_rate: float = _AGG_WARN_RATE,
    ) -> None:
        self._hard_block = hard_block_rate
        self._warn_rate  = warn_rate
        self._agg_block  = aggregate_block_rate
        self._agg_warn   = aggregate_warn_rate

    def check(
        self,
        ctx: PortfolioOrderContext,
        pending_same_ticker_buy_value: float = 0.0,
    ) -> PortfolioCheckResult:
        if ctx.adv_krw is None or ctx.adv_krw <= 0:
            return PortfolioCheckResult(
                check_name="LIQUIDITY_BUCKET",
                verdict="WARN",
                reason=f"ADV 데이터 없음 ({ctx.ticker}) — 유동성 검사 불가",
                details={"ticker": ctx.ticker, "adv_krw": None},
            )

        participation = ctx.order_value / ctx.adv_krw
        existing_participation = pending_same_ticker_buy_value / ctx.adv_krw
        aggregate = existing_participation + participation

        details = {
            "ticker": ctx.ticker,
            "order_value_krw": ctx.order_value,
            "adv_krw": ctx.adv_krw,
            "order_participation_rate": round(participation, 4),
            "pending_participation_rate": round(existing_participation, 4),
            "aggregate_participation_rate": round(aggregate, 4),
        }

        if participation > self._hard_block:
            return PortfolioCheckResult(
                check_name="LIQUIDITY_BUCKET",
                verdict="REJECT",
                reason=(
                    f"ADV 참여율 초과: {ctx.ticker} "
                    f"{participation:.1%} > 한도 {self._hard_block:.0%}"
                ),
                details=details,
            )

        if aggregate > self._agg_block:
            return PortfolioCheckResult(
                check_name="LIQUIDITY_AGGREGATE",
                verdict="REJECT",
                reason=(
                    f"동시 유동성 초과: {ctx.ticker} 누적 ADV 참여율 "
                    f"{aggregate:.1%} > 한도 {self._agg_block:.0%}"
                ),
                details=details,
            )

        if aggregate > self._agg_warn:
            return PortfolioCheckResult(
                check_name="LIQUIDITY_AGGREGATE",
                verdict="WARN",
                reason=(
                    f"동시 유동성 경고: {ctx.ticker} 누적 "
                    f"{aggregate:.1%}"
                ),
                details=details,
            )

        if participation > self._warn_rate:
            return PortfolioCheckResult(
                check_name="LIQUIDITY_BUCKET",
                verdict="WARN",
                reason=f"ADV 참여율 경고: {ctx.ticker} {participation:.1%}",
                details=details,
            )

        return PortfolioCheckResult(
            check_name="LIQUIDITY_BUCKET",
            verdict="ALLOW",
            reason="OK",
            details=details,
        )
