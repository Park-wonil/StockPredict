"""Portfolio state helpers."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from src.core import get_logger
from src.risk import PortfolioState, Position as RiskPosition

_log = get_logger("portfolio.manager")


@dataclass
class PortfolioSnapshot:
    state: PortfolioState
    as_of: datetime = field(default_factory=datetime.now)


class PortfolioManager:
    """Builds a risk-model-compatible portfolio snapshot."""

    def __init__(self) -> None:
        self._log = _log

    def build_state(
        self,
        *,
        balance: dict | None = None,
        open_positions: Iterable = (),
        fallback_total_value: float = 0.0,
        today_pnl_krw: float = 0.0,
        consecutive_losses: int = 0,
    ) -> PortfolioState:
        open_positions = list(open_positions)
        positions: dict[str, RiskPosition] = {}
        cash = 0.0
        total_value = 0.0

        if balance:
            cash = float(balance.get("cash", 0) or 0)
            total_value = float(balance.get("total_eval", 0) or 0)
            for item in balance.get("positions", []):
                ticker = item.get("ticker")
                if not ticker:
                    continue
                positions[ticker] = RiskPosition(
                    ticker=ticker,
                    quantity=int(item.get("qty", 0) or 0),
                    avg_price=float(item.get("avg_price", 0) or 0),
                    current_price=float(item.get("current_price", 0) or 0),
                )

        for pos in open_positions:
            if not getattr(pos, "is_open", False):
                continue
            ticker = getattr(pos, "ticker", "")
            if not ticker:
                continue
            current_price = float(getattr(pos, "buy_price", 0) or 0)
            positions[ticker] = RiskPosition(
                ticker=ticker,
                quantity=int(getattr(pos, "qty", 0) or 0),
                avg_price=float(getattr(pos, "buy_price", 0) or 0),
                current_price=current_price,
            )

        invested = sum(p.market_value for p in positions.values())
        if total_value <= 0:
            total_value = cash + invested
        if total_value <= 0:
            total_value = fallback_total_value
        if total_value <= 0:
            total_value = max(invested, 1.0)

        peak_value = max(total_value, invested)
        today_pnl_pct = (today_pnl_krw / total_value * 100) if total_value > 0 else 0.0

        return PortfolioState(
            total_value=total_value,
            cash=cash,
            positions=positions,
            today_pnl_krw=today_pnl_krw,
            today_pnl_pct=today_pnl_pct,
            consecutive_losses=consecutive_losses,
            total_trades_today=sum(
                1 for p in open_positions
                if getattr(p, "buy_time", None) and p.buy_time.date() == datetime.now().date()
            ),
            peak_value=peak_value,
        )
