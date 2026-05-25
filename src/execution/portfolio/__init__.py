"""Portfolio-aware execution risk control layer."""
from src.execution.portfolio.models import (
    ExposureSnapshot,
    PortfolioCheckResult,
    PortfolioOrderContext,
    PortfolioRiskVerdict,
)
from src.execution.portfolio.engine import PortfolioRiskEngine, PortfolioBlockedError
from src.execution.portfolio.exposure import ExposureTracker
from src.execution.portfolio.kill_switch import PortfolioKillSwitch
from src.execution.portfolio.correlation import CorrelationExposureMonitor
from src.execution.portfolio.dashboard import make_portfolio_bp

__all__ = [
    "PortfolioRiskEngine",
    "PortfolioBlockedError",
    "PortfolioOrderContext",
    "ExposureSnapshot",
    "PortfolioRiskVerdict",
    "PortfolioCheckResult",
    "ExposureTracker",
    "PortfolioKillSwitch",
    "CorrelationExposureMonitor",
    "make_portfolio_bp",
]
