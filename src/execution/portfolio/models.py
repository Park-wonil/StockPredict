"""Portfolio-aware execution risk control — shared data models."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional


PortfolioVerdict = Literal["ALLOW", "WARN", "THROTTLE", "REJECT"]
CheckVerdict = Literal["ALLOW", "WARN", "THROTTLE", "REJECT"]


@dataclass(frozen=True)
class PortfolioOrderContext:
    """Execution-layer context for portfolio risk evaluation."""
    order_id: str
    ticker: str
    side: Literal["BUY", "SELL"]
    qty: int
    order_value: float          # qty × estimated price (KRW)
    sector: Optional[str]
    strategy_id: str
    adv_krw: Optional[float] = None   # 20d avg daily volume KRW (for ADV check)


@dataclass
class ExposureSnapshot:
    """Point-in-time portfolio exposure — projected after pending order executes."""
    ts: str                              # UTC ISO
    portfolio_value: float
    gross_exposure_pct: float            # total invested / portfolio_value
    net_exposure_pct: float              # (long - short) / portfolio_value
    largest_ticker_pct: float            # top single-ticker weight
    largest_sector_pct: float            # top sector weight
    pending_count: int                   # in-flight orders not yet confirmed
    pending_value: float                 # sum of pending buy values (KRW)
    sector_breakdown: Dict[str, float]   # sector → projected pct
    ticker_breakdown: Dict[str, float]   # ticker → projected pct
    liquidity_at_risk_pct: float         # low-ADV exposure / portfolio_value


@dataclass
class PortfolioCheckResult:
    check_name: str
    verdict: CheckVerdict
    reason: str
    details: Dict = field(default_factory=dict)

    @property
    def is_blocking(self) -> bool:
        return self.verdict in ("REJECT", "THROTTLE")

    @property
    def is_warning(self) -> bool:
        return self.verdict == "WARN"


@dataclass
class PortfolioRiskVerdict:
    verdict: PortfolioVerdict
    reason: str
    blocking_checks: List[str]
    warning_checks: List[str]
    throttle_qty: Optional[int]   # suggested qty if THROTTLE
    snapshot: ExposureSnapshot
    decided_at: str               # UTC ISO
    checks: List[PortfolioCheckResult] = field(default_factory=list)
