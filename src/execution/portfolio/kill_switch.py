"""PortfolioKillSwitch — aggregate exposure/loss breach halt."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Optional

from src.execution.portfolio.models import ExposureSnapshot

_log = logging.getLogger("execution.portfolio.kill_switch")

_MAX_GROSS_EXPOSURE    = 0.95   # 95% portfolio invested → trip
_MAX_DAILY_LOSS_PCT    = 0.05   # 5% portfolio loss today → trip
_MAX_LIQUIDITY_AT_RISK = 0.25   # 25% in low-ADV positions → trip


class PortfolioKillSwitch:
    """Portfolio-level emergency halt distinct from per-order ExecutionPolicy kill switch.

    Trips when aggregate metrics breach emergency thresholds:
      - gross exposure too high (over-invested, no dry powder)
      - daily loss limit reached (protection against strategy failure)
      - too much capital in low-liquidity positions (exit risk)

    Once tripped, ALL new BUY orders are rejected until operator resets.
    SELL orders always pass (facilitate de-risking).
    """

    def __init__(
        self,
        max_gross_exposure: float = _MAX_GROSS_EXPOSURE,
        max_daily_loss_pct: float = _MAX_DAILY_LOSS_PCT,
        max_liquidity_at_risk: float = _MAX_LIQUIDITY_AT_RISK,
    ) -> None:
        self._lock = threading.Lock()
        self._active = False
        self._tripped_reason: Optional[str] = None
        self._tripped_at: Optional[str] = None
        self._max_gross = max_gross_exposure
        self._max_loss  = max_daily_loss_pct
        self._max_liq   = max_liquidity_at_risk

    # ── state ─────────────────────────────────────────────────────────────────

    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def status(self) -> dict:
        with self._lock:
            return {
                "active": self._active,
                "reason": self._tripped_reason,
                "tripped_at": self._tripped_at,
                "thresholds": {
                    "max_gross_exposure": self._max_gross,
                    "max_daily_loss_pct": self._max_loss,
                    "max_liquidity_at_risk": self._max_liq,
                },
            }

    # ── operations ────────────────────────────────────────────────────────────

    def trip(self, reason: str) -> None:
        with self._lock:
            if self._active:
                return
            self._active = True
            self._tripped_reason = reason
            self._tripped_at = datetime.now(timezone.utc).isoformat()
        _log.critical(
            "[PORTFOLIO-KILL-SWITCH] *** TRIPPED *** reason=%s ts=%s",
            reason, self._tripped_at,
        )

    def reset(self, *, operator: str = "system") -> None:
        with self._lock:
            was_active = self._active
            self._active = False
            prev_reason = self._tripped_reason
            self._tripped_reason = None
            self._tripped_at = None
        if was_active:
            _log.critical(
                "[PORTFOLIO-KILL-SWITCH] RESET by operator=%s prev_reason=%s ts=%s",
                operator, prev_reason, datetime.now(timezone.utc).isoformat(),
            )

    # ── evaluation (called before register_pending) ───────────────────────────

    def evaluate(
        self,
        ctx_side: str,
        snapshot: ExposureSnapshot,
        today_pnl_pct: float = 0.0,
    ) -> Optional[str]:
        """Return trip reason if kill switch should activate, None otherwise.

        SELL orders are always allowed (de-risking path).
        """
        if ctx_side == "SELL":
            return None

        if snapshot.gross_exposure_pct > self._max_gross:
            return (
                f"총 노출도 한계 초과: {snapshot.gross_exposure_pct:.1%} "
                f"> {self._max_gross:.0%}"
            )
        if today_pnl_pct < -self._max_loss:
            return (
                f"당일 손실 한계 초과: {today_pnl_pct:.2%} "
                f"< -{self._max_loss:.0%}"
            )
        if snapshot.liquidity_at_risk_pct > self._max_liq:
            return (
                f"저유동성 노출 한계 초과: {snapshot.liquidity_at_risk_pct:.1%} "
                f"> {self._max_liq:.0%}"
            )
        return None
