"""RegimeAwareExposureLimits — regime-specific portfolio exposure caps."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, Optional

from src.execution.portfolio.models import (
    ExposureSnapshot, PortfolioCheckResult, PortfolioOrderContext,
)

_log = logging.getLogger("execution.portfolio.regime_limits")


@dataclass(frozen=True)
class RegimeLimits:
    max_gross: float             # hard cap on total gross exposure
    warn_gross: float            # soft warning level
    max_sector: float            # hard cap per sector
    max_ticker: float            # hard cap per ticker
    block_new_positions: bool = False   # if True, only allow adds to existing positions


_REGIME_LIMITS: Dict[str, RegimeLimits] = {
    "OPENING_AUCTION": RegimeLimits(
        max_gross=0.50, warn_gross=0.40,
        max_sector=0.20, max_ticker=0.10,
    ),
    "VOLATILITY_EXPANSION": RegimeLimits(
        max_gross=0.65, warn_gross=0.55,
        max_sector=0.25, max_ticker=0.12,
    ),
    "VI_HEAVY": RegimeLimits(
        max_gross=0.40, warn_gross=0.30,
        max_sector=0.15, max_ticker=0.08,
        block_new_positions=True,
    ),
    "NORMAL": RegimeLimits(
        max_gross=0.90, warn_gross=0.80,
        max_sector=0.30, max_ticker=0.20,
    ),
}

_DEFAULT_LIMITS = _REGIME_LIMITS["NORMAL"]


class RegimeAwareExposureLimits:
    """Enforces regime-specific portfolio exposure caps.

    VI_HEAVY: blocks all new position opens, allows only adds to existing.
    Other regimes: tighter caps without outright new-position block.
    """

    def get_limits(self, regime: str) -> RegimeLimits:
        return _REGIME_LIMITS.get(regime, _DEFAULT_LIMITS)

    def check(
        self,
        ctx: PortfolioOrderContext,
        snapshot: ExposureSnapshot,
        regime: str,
        is_existing_position: bool = False,
    ) -> PortfolioCheckResult:
        limits = self.get_limits(regime)

        details: Dict = {
            "regime": regime,
            "gross_exposure_pct": round(snapshot.gross_exposure_pct * 100, 2),
            "max_gross_pct": round(limits.max_gross * 100, 1),
            "warn_gross_pct": round(limits.warn_gross * 100, 1),
            "block_new_positions": limits.block_new_positions,
            "is_existing_position": is_existing_position,
        }

        # VI_HEAVY: no new position opens
        if limits.block_new_positions and ctx.side == "BUY" and not is_existing_position:
            return PortfolioCheckResult(
                check_name="REGIME_NEW_POSITION_BLOCK",
                verdict="REJECT",
                reason=(
                    f"VI_HEAVY 레짐: 신규 포지션 진입 금지 "
                    f"({ctx.ticker})"
                ),
                details=details,
            )

        # Hard gross exposure cap
        if snapshot.gross_exposure_pct > limits.max_gross:
            return PortfolioCheckResult(
                check_name="REGIME_GROSS_EXPOSURE",
                verdict="REJECT",
                reason=(
                    f"{regime} 레짐 노출도 한도 초과: "
                    f"{snapshot.gross_exposure_pct:.1%} > {limits.max_gross:.0%}"
                ),
                details=details,
            )

        # Soft warning
        if snapshot.gross_exposure_pct > limits.warn_gross:
            return PortfolioCheckResult(
                check_name="REGIME_GROSS_EXPOSURE",
                verdict="WARN",
                reason=(
                    f"{regime} 레짐 노출도 경고: "
                    f"{snapshot.gross_exposure_pct:.1%}"
                ),
                details=details,
            )

        return PortfolioCheckResult(
            check_name="REGIME_GROSS_EXPOSURE",
            verdict="ALLOW",
            reason="OK",
            details=details,
        )
