"""ExposureTracker — thread-safe in-flight order + portfolio exposure calculator."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from src.execution.portfolio.models import ExposureSnapshot, PortfolioOrderContext

_log = logging.getLogger("execution.portfolio.exposure")

_PENDING_TTL_SEC = 120.0   # stale pending orders pruned after 2 min


@dataclass
class _PendingEntry:
    order_id: str
    ticker: str
    side: Literal["BUY", "SELL"]
    qty: int
    order_value: float
    sector: Optional[str]
    strategy_id: str
    adv_krw: Optional[float]
    registered_at: float = field(default_factory=time.monotonic)


class ExposureTracker:
    """Tracks in-flight (submitted but not confirmed) orders and computes projected exposure.

    Thread-safe. All exposure calculations are projected — they include:
      1. Current portfolio positions (from PortfolioState passed to snapshot())
      2. All pending in-flight orders (registered via register_pending)
      3. The candidate new order (passed as ctx to snapshot())
    """

    def __init__(self, pending_ttl_sec: float = _PENDING_TTL_SEC) -> None:
        self._lock = threading.RLock()
        self._pending: Dict[str, _PendingEntry] = {}
        self._ttl = pending_ttl_sec

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def register_pending(self, ctx: PortfolioOrderContext) -> None:
        with self._lock:
            if ctx.order_id in self._pending:
                return
            self._pending[ctx.order_id] = _PendingEntry(
                order_id=ctx.order_id,
                ticker=ctx.ticker,
                side=ctx.side,
                qty=ctx.qty,
                order_value=ctx.order_value,
                sector=ctx.sector,
                strategy_id=ctx.strategy_id,
                adv_krw=ctx.adv_krw,
            )
            _log.debug("[EXPOSURE] pending registered %s %s %d",
                       ctx.order_id, ctx.ticker, ctx.qty)

    def confirm_filled(self, order_id: str) -> None:
        with self._lock:
            self._pending.pop(order_id, None)
        _log.debug("[EXPOSURE] pending cleared (filled) %s", order_id)

    def cancel_pending(self, order_id: str) -> None:
        with self._lock:
            self._pending.pop(order_id, None)
        _log.debug("[EXPOSURE] pending cleared (cancelled) %s", order_id)

    def prune_expired(self) -> int:
        now = time.monotonic()
        with self._lock:
            expired = [oid for oid, e in self._pending.items()
                       if now - e.registered_at > self._ttl]
            for oid in expired:
                del self._pending[oid]
        if expired:
            _log.debug("[EXPOSURE] pruned %d stale pending entries", len(expired))
        return len(expired)

    # ── aggregation ───────────────────────────────────────────────────────────

    def pending_buys_for_ticker(self, ticker: str) -> float:
        with self._lock:
            return sum(e.order_value for e in self._pending.values()
                       if e.ticker == ticker and e.side == "BUY")

    def pending_sells_for_ticker(self, ticker: str) -> float:
        with self._lock:
            return sum(e.order_value for e in self._pending.values()
                       if e.ticker == ticker and e.side == "SELL")

    def pending_for_sector(self, sector: Optional[str]) -> float:
        if not sector:
            return 0.0
        with self._lock:
            return sum(e.order_value for e in self._pending.values()
                       if e.sector == sector and e.side == "BUY")

    def pending_for_strategy(self, strategy_id: str) -> float:
        with self._lock:
            return sum(e.order_value for e in self._pending.values()
                       if e.strategy_id == strategy_id)

    def pending_list(self) -> List[_PendingEntry]:
        with self._lock:
            return list(self._pending.values())

    def _prune_expired_locked(self, now: float) -> int:
        expired = [
            oid for oid, entry in self._pending.items()
            if now - entry.registered_at > self._ttl
        ]
        for oid in expired:
            del self._pending[oid]
        return len(expired)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def total_pending_buy_value(self) -> float:
        with self._lock:
            return sum(e.order_value for e in self._pending.values()
                       if e.side == "BUY")

    # ── snapshot ──────────────────────────────────────────────────────────────

    def snapshot(
        self,
        portfolio_value: float,
        positions: Dict[str, Any],             # ticker → Position (src.risk.models.Position)
        ctx: Optional[PortfolioOrderContext] = None,
    ) -> ExposureSnapshot:
        """Compute projected exposure snapshot.

        Includes: existing positions + pending orders + candidate order (ctx).
        If ctx is None, returns current state without the candidate order.
        """
        ticker_vals: Dict[str, float] = {}
        sector_vals: Dict[str, float] = {}

        # Existing portfolio positions
        for ticker, pos in positions.items():
            mv = pos.market_value
            ticker_vals[ticker] = ticker_vals.get(ticker, 0.0) + mv
            sec = pos.sector or "unknown"
            sector_vals[sec] = sector_vals.get(sec, 0.0) + mv

        # In-flight buy orders (already past policy gate, not yet confirmed)
        with self._lock:
            self._prune_expired_locked(time.monotonic())
            pending_entries = list(self._pending.values())
        pending_buy_value = 0.0
        for e in pending_entries:
            if e.side == "BUY":
                ticker_vals[e.ticker] = ticker_vals.get(e.ticker, 0.0) + e.order_value
                sec = e.sector or "unknown"
                sector_vals[sec] = sector_vals.get(sec, 0.0) + e.order_value
                pending_buy_value += e.order_value

        # Candidate order
        if ctx is not None and ctx.side == "BUY":
            ticker_vals[ctx.ticker] = ticker_vals.get(ctx.ticker, 0.0) + ctx.order_value
            sec = ctx.sector or "unknown"
            sector_vals[sec] = sector_vals.get(sec, 0.0) + ctx.order_value

        total = portfolio_value if portfolio_value > 0 else 1.0
        gross = sum(ticker_vals.values()) / total
        net = gross  # long-only; net == gross

        ticker_pcts = {t: v / total for t, v in ticker_vals.items()}
        sector_pcts = {s: v / total for s, v in sector_vals.items()}
        largest_ticker = max(ticker_pcts.values(), default=0.0)
        largest_sector = max(sector_pcts.values(), default=0.0)

        # Liquidity at risk: exposure in positions/orders where ADV participation > 15%
        liq_at_risk = 0.0
        for e in pending_entries:
            if e.adv_krw and e.adv_krw > 0:
                if e.order_value / e.adv_krw > 0.15:
                    liq_at_risk += e.order_value
        if ctx and ctx.side == "BUY" and ctx.adv_krw and ctx.adv_krw > 0:
            if ctx.order_value / ctx.adv_krw > 0.15:
                liq_at_risk += ctx.order_value

        return ExposureSnapshot(
            ts=datetime.now(timezone.utc).isoformat(),
            portfolio_value=portfolio_value,
            gross_exposure_pct=round(gross, 4),
            net_exposure_pct=round(net, 4),
            largest_ticker_pct=round(largest_ticker, 4),
            largest_sector_pct=round(largest_sector, 4),
            pending_count=len(pending_entries),
            pending_value=round(pending_buy_value, 0),
            sector_breakdown={s: round(v, 4) for s, v in sector_pcts.items()},
            ticker_breakdown={t: round(v, 4) for t, v in ticker_pcts.items()},
            liquidity_at_risk_pct=round(liq_at_risk / total, 4),
        )
