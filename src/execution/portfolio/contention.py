"""CrossStrategyContentionGuard — detects cross-strategy conflicts on the same ticker."""
from __future__ import annotations

import logging

from src.execution.portfolio.exposure import ExposureTracker
from src.execution.portfolio.models import PortfolioCheckResult, PortfolioOrderContext

_log = logging.getLogger("execution.portfolio.contention")


class CrossStrategyContentionGuard:
    """Detects three contention patterns for pending orders on the same ticker:

    1. Opposite-side cross-strategy conflict (BUY vs SELL different strategies)
       → REJECT: wash-trade / position conflict risk.
    2. Same-side cross-strategy contention (BUY + BUY different strategies)
       → WARN: capital competition, aggregate ADV exceeded separately.
    3. Same-side same-strategy duplicate (BUY + BUY same strategy)
       → WARN: possible double-fire of signal.
    """

    def check(
        self,
        ctx: PortfolioOrderContext,
        tracker: ExposureTracker,
    ) -> PortfolioCheckResult:
        pending = tracker.pending_list()
        same_ticker = [e for e in pending if e.ticker == ctx.ticker]

        opposite_cross = [
            e for e in same_ticker
            if e.side != ctx.side and e.strategy_id != ctx.strategy_id
        ]
        same_cross = [
            e for e in same_ticker
            if e.side == ctx.side and e.strategy_id != ctx.strategy_id
        ]
        same_duplicate = [
            e for e in same_ticker
            if e.side == ctx.side and e.strategy_id == ctx.strategy_id
        ]

        if opposite_cross:
            conflicting_strategies = {e.strategy_id for e in opposite_cross}
            return PortfolioCheckResult(
                check_name="CROSS_STRATEGY_CONFLICT",
                verdict="REJECT",
                reason=(
                    f"양방향 포지션 충돌: {ctx.ticker} "
                    f"{ctx.side} ↔ {opposite_cross[0].side} "
                    f"전략: {conflicting_strategies}"
                ),
                details={
                    "ticker": ctx.ticker,
                    "requesting_strategy": ctx.strategy_id,
                    "requesting_side": ctx.side,
                    "conflicting": [
                        {"order_id": e.order_id, "strategy": e.strategy_id,
                         "side": e.side, "qty": e.qty}
                        for e in opposite_cross
                    ],
                },
            )

        if same_cross:
            competing_strategies = {e.strategy_id for e in same_cross}
            return PortfolioCheckResult(
                check_name="CROSS_STRATEGY_CONTENTION",
                verdict="WARN",
                reason=(
                    f"자본 경합: {ctx.ticker} {ctx.side} "
                    f"전략 {competing_strategies} 진행 중"
                ),
                details={
                    "ticker": ctx.ticker,
                    "requesting_strategy": ctx.strategy_id,
                    "competing": [
                        {"order_id": e.order_id, "strategy": e.strategy_id,
                         "qty": e.qty, "value": e.order_value}
                        for e in same_cross
                    ],
                },
            )

        if same_duplicate:
            return PortfolioCheckResult(
                check_name="DUPLICATE_STRATEGY_ORDER",
                verdict="WARN",
                reason=(
                    f"동일 전략 중복 주문: {ctx.ticker} "
                    f"{ctx.strategy_id} {len(same_duplicate)}개 진행 중"
                ),
                details={
                    "ticker": ctx.ticker,
                    "strategy": ctx.strategy_id,
                    "pending_count": len(same_duplicate),
                    "pending_orders": [e.order_id for e in same_duplicate],
                },
            )

        return PortfolioCheckResult(
            check_name="CROSS_STRATEGY_CONFLICT",
            verdict="ALLOW",
            reason="OK",
        )
