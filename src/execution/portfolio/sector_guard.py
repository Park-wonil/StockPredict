"""SectorConcentrationGuard — sector + ticker concentration with regime tightening."""
from __future__ import annotations

import logging
from typing import Dict

from src.execution.portfolio.models import (
    ExposureSnapshot, PortfolioCheckResult, PortfolioOrderContext,
)

_log = logging.getLogger("execution.portfolio.sector_guard")

# Tightening multipliers per regime (applied to both sector and ticker caps)
_REGIME_TIGHTENING: Dict[str, float] = {
    "VI_HEAVY":             0.50,
    "VOLATILITY_EXPANSION": 0.75,
    "OPENING_AUCTION":      0.70,
    "NORMAL":               1.00,
}

_DEFAULT_MAX_SECTOR  = 0.30
_DEFAULT_WARN_SECTOR = 0.25
_DEFAULT_MAX_TICKER  = 0.20
_DEFAULT_WARN_TICKER = 0.15


class SectorConcentrationGuard:
    """Enforces sector and single-ticker concentration limits.

    Limits are tightened proportionally in volatile regimes.
    All checks operate on the projected snapshot (post-order state).
    """

    def __init__(
        self,
        max_sector_pct: float = _DEFAULT_MAX_SECTOR,
        warn_sector_pct: float = _DEFAULT_WARN_SECTOR,
        max_ticker_pct: float = _DEFAULT_MAX_TICKER,
        warn_ticker_pct: float = _DEFAULT_WARN_TICKER,
    ) -> None:
        self._max_sector  = max_sector_pct
        self._warn_sector = warn_sector_pct
        self._max_ticker  = max_ticker_pct
        self._warn_ticker = warn_ticker_pct

    def check(
        self,
        ctx: PortfolioOrderContext,
        snapshot: ExposureSnapshot,
        regime: str = "NORMAL",
    ) -> PortfolioCheckResult:
        tighten = _REGIME_TIGHTENING.get(regime, 1.0)
        max_sector  = self._max_sector  * tighten
        warn_sector = self._warn_sector * tighten
        max_ticker  = self._max_ticker  * tighten
        warn_ticker = self._warn_ticker * tighten

        sector = ctx.sector or "unknown"
        projected_sector = snapshot.sector_breakdown.get(sector, 0.0)
        projected_ticker = snapshot.ticker_breakdown.get(ctx.ticker, 0.0)

        details = {
            "ticker": ctx.ticker,
            "sector": sector,
            "projected_sector_pct": round(projected_sector * 100, 2),
            "projected_ticker_pct": round(projected_ticker * 100, 2),
            "regime": regime,
            "effective_max_sector_pct": round(max_sector * 100, 1),
            "effective_max_ticker_pct": round(max_ticker * 100, 1),
        }

        if projected_ticker > max_ticker:
            return PortfolioCheckResult(
                check_name="TICKER_CONCENTRATION",
                verdict="REJECT",
                reason=(
                    f"티커 집중도 초과: {ctx.ticker} "
                    f"{projected_ticker:.1%} > 한도 {max_ticker:.1%} [{regime}]"
                ),
                details=details,
            )

        if projected_sector > max_sector:
            return PortfolioCheckResult(
                check_name="SECTOR_CONCENTRATION",
                verdict="REJECT",
                reason=(
                    f"섹터 집중도 초과: {sector} "
                    f"{projected_sector:.1%} > 한도 {max_sector:.1%} [{regime}]"
                ),
                details=details,
            )

        if projected_ticker > warn_ticker:
            return PortfolioCheckResult(
                check_name="TICKER_CONCENTRATION",
                verdict="WARN",
                reason=(
                    f"티커 집중도 경고: {ctx.ticker} "
                    f"{projected_ticker:.1%} [{regime}]"
                ),
                details=details,
            )

        if projected_sector > warn_sector:
            return PortfolioCheckResult(
                check_name="SECTOR_CONCENTRATION",
                verdict="WARN",
                reason=(
                    f"섹터 집중도 경고: {sector} "
                    f"{projected_sector:.1%} [{regime}]"
                ),
                details=details,
            )

        return PortfolioCheckResult(
            check_name="SECTOR_CONCENTRATION",
            verdict="ALLOW",
            reason="OK",
            details=details,
        )
