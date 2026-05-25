"""CorrelationExposureMonitor — hidden concentration via correlated position clusters."""
from __future__ import annotations

import logging
import threading
import time
from typing import Dict, FrozenSet, List, Optional, Tuple

from src.execution.portfolio.models import PortfolioCheckResult, PortfolioOrderContext

_log = logging.getLogger("execution.portfolio.correlation")

_CORR_HIGH   = 0.75    # highly correlated — cluster risk
_CORR_WARN   = 0.60    # moderately correlated — warn
_CACHE_TTL   = 3600.0  # 1h correlation cache TTL

_CLUSTER_REJECT_SIZE = 4   # 4+ highly correlated positions in cluster → reject new add
_CLUSTER_WARN_SIZE   = 3   # 3 → warn


class CorrelationExposureMonitor:
    """Detects hidden portfolio concentration via pairwise price correlations.

    Correlation data must be fed externally via update_correlation().
    Typical integration: run daily from market_data job, correlate 20d returns.
    When no correlation data is available, the check passes silently (data gap → WARN).
    """

    def __init__(
        self,
        high_corr_threshold: float = _CORR_HIGH,
        warn_corr_threshold: float = _CORR_WARN,
        cluster_reject_size: int = _CLUSTER_REJECT_SIZE,
        cluster_warn_size: int = _CLUSTER_WARN_SIZE,
    ) -> None:
        self._lock = threading.Lock()
        # frozenset({tickerA, tickerB}) → (correlation, monotonic_ts)
        self._corr: Dict[FrozenSet[str], Tuple[float, float]] = {}
        self._high_thresh = high_corr_threshold
        self._warn_thresh = warn_corr_threshold
        self._reject_size = cluster_reject_size
        self._warn_size   = cluster_warn_size

    # ── data ingestion ────────────────────────────────────────────────────────

    def update_correlation(self, ticker_a: str, ticker_b: str, corr: float) -> None:
        if ticker_a == ticker_b:
            return
        key: FrozenSet[str] = frozenset({ticker_a, ticker_b})
        with self._lock:
            self._corr[key] = (float(corr), time.monotonic())

    def update_batch(self, corr_map: Dict[Tuple[str, str], float]) -> None:
        now = time.monotonic()
        with self._lock:
            for (a, b), corr in corr_map.items():
                if a != b:
                    self._corr[frozenset({a, b})] = (float(corr), now)

    def get_correlation(self, ticker_a: str, ticker_b: str) -> Optional[float]:
        key: FrozenSet[str] = frozenset({ticker_a, ticker_b})
        with self._lock:
            entry = self._corr.get(key)
        if entry is None:
            return None
        corr, ts = entry
        if time.monotonic() - ts > _CACHE_TTL:
            return None
        return corr

    # ── check ─────────────────────────────────────────────────────────────────

    def check(
        self,
        ctx: PortfolioOrderContext,
        existing_tickers: List[str],
    ) -> PortfolioCheckResult:
        """Check if adding this BUY order creates dangerous correlated cluster."""
        if ctx.side != "BUY":
            return PortfolioCheckResult(
                check_name="CORRELATION_EXPOSURE",
                verdict="ALLOW",
                reason="SELL — 상관관계 클러스터 검사 제외",
            )

        have_any_data = False
        high_corr: List[str] = []
        warn_corr: List[str] = []

        for existing in existing_tickers:
            if existing == ctx.ticker:
                continue
            corr = self.get_correlation(ctx.ticker, existing)
            if corr is None:
                continue
            have_any_data = True
            if corr >= self._high_thresh:
                high_corr.append(existing)
            elif corr >= self._warn_thresh:
                warn_corr.append(existing)

        if not have_any_data and existing_tickers:
            return PortfolioCheckResult(
                check_name="CORRELATION_EXPOSURE",
                verdict="WARN",
                reason=f"상관관계 데이터 없음 ({ctx.ticker}) — 클러스터 검사 불가",
                details={"ticker": ctx.ticker, "existing_count": len(existing_tickers)},
            )

        cluster_size = len(high_corr) + 1  # +1 for the candidate order
        details = {
            "ticker": ctx.ticker,
            "high_corr_positions": high_corr,
            "warn_corr_positions": warn_corr,
            "cluster_size": cluster_size,
            "threshold_high": self._high_thresh,
        }

        if cluster_size >= self._reject_size:
            return PortfolioCheckResult(
                check_name="CORRELATION_EXPOSURE",
                verdict="REJECT",
                reason=(
                    f"상관관계 클러스터 초과: {ctx.ticker} 포함 {cluster_size}개 종목 "
                    f"상관계수 ≥{self._high_thresh:.0%}"
                ),
                details=details,
            )

        if cluster_size >= self._warn_size:
            return PortfolioCheckResult(
                check_name="CORRELATION_EXPOSURE",
                verdict="WARN",
                reason=f"상관관계 집중 경고: {cluster_size}개 클러스터",
                details=details,
            )

        if warn_corr:
            return PortfolioCheckResult(
                check_name="CORRELATION_EXPOSURE",
                verdict="WARN",
                reason=f"중간 상관관계 포지션 {len(warn_corr)}개",
                details=details,
            )

        return PortfolioCheckResult(
            check_name="CORRELATION_EXPOSURE",
            verdict="ALLOW",
            reason="OK",
            details=details,
        )

    # ── maintenance ───────────────────────────────────────────────────────────

    def prune_cache(self) -> int:
        now = time.monotonic()
        with self._lock:
            stale = [k for k, (_, ts) in self._corr.items()
                     if now - ts > _CACHE_TTL]
            for k in stale:
                del self._corr[k]
        return len(stale)

    def cache_size(self) -> int:
        with self._lock:
            return len(self._corr)
