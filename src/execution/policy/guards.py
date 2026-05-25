"""OpeningAuctionGuard + LiquidityCollapseDetector.

OpeningAuctionGuard  — 개장 직후(09:00-09:05) 시장가 주문 차단,
                       스프레드·VI 근접·호가 유동성 검사.
LiquidityCollapseDetector — 호가 잔량 급감 + 스프레드 급확대 탐지.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

_log = logging.getLogger("execution.policy.guards")
_KST = timezone(timedelta(hours=9))

# 개장 경계 (09:00~09:05 KST)
_OPENING_END_HM = (9, 5)

# 유동성 붕괴 탐지 기준
_COLLAPSE_SPREAD_MULT  = 3.0   # 기준 대비 3배
_COLLAPSE_DEPTH_MIN    = 0.3   # depth_ratio < 0.3
_COLLAPSE_WINDOW_SEC   = 60    # 최근 60초 스냅샷 기준


@dataclass(frozen=True)
class GuardResult:
    allowed: bool
    reason: str
    detail: Optional[str] = None


@dataclass(frozen=True)
class CollapseEvent:
    ticker: str
    spread_bps: float
    spread_baseline_bps: float
    depth_ratio: float
    detected_at: str


class OpeningAuctionGuard:
    """개장 직후 고독성 주문 패턴 차단. Thread-safe."""

    def __init__(
        self,
        *,
        spread_block_bps: float = 82.2,
        min_depth_ratio: float = 0.5,
    ) -> None:
        self._spread_block = spread_block_bps
        self._min_depth    = min_depth_ratio

    def check(
        self,
        *,
        order_type: str,                     # "MARKET" / "LIMIT"
        side: str,
        orderbook: Optional[dict[str, Any]] = None,
        regime: str = "NORMAL",              # engine.py에서 classify 후 전달
        vi_active: bool = False,
    ) -> GuardResult:
        now_kst = datetime.now(_KST)
        hm = (now_kst.hour, now_kst.minute)

        # ── VI 발동 중 (regime 체크 먼저 — vi_active 플래그보다 넓은 커버리지)
        if vi_active or regime == "VI_HEAVY":
            return GuardResult(
                allowed=False,
                reason="VI_ACTIVE_BLOCKED",
                detail=f"VI 발동 중 (regime={regime}) — 체결 불확실성 높음",
            )

        # ── 변동성 확대 regime 시 시장가 차단
        if regime == "VOLATILITY_EXPANSION" and order_type == "MARKET":
            return GuardResult(
                allowed=False,
                reason="VOLATILITY_EXPANSION_MARKET_BLOCKED",
                detail=f"변동성 확대 구간 시장가 주문 차단 (regime={regime})",
            )

        # ── 개장 직후 시장가 차단
        if hm < _OPENING_END_HM and order_type == "MARKET":
            return GuardResult(
                allowed=False,
                reason="OPENING_MARKET_ORDER_BLOCKED",
                detail=f"시장가 주문 개장 직후({now_kst.strftime('%H:%M')} KST) 차단 — 동시호가 직후 슬리피지 위험",
            )

        # ── 호가 기반 검사
        if orderbook:
            spread_bps = _compute_spread_bps(orderbook)
            if spread_bps is not None and spread_bps >= self._spread_block:
                return GuardResult(
                    allowed=False,
                    reason="SPREAD_TOO_WIDE",
                    detail=f"스프레드 {spread_bps:.1f}bps ≥ block={self._spread_block:.1f}bps",
                )

            depth_ratio = _safe_float(orderbook.get("depth_ratio"))
            if depth_ratio is not None and depth_ratio < self._min_depth:
                return GuardResult(
                    allowed=False,
                    reason="DEPTH_INSUFFICIENT",
                    detail=f"depth_ratio={depth_ratio:.2f} < min={self._min_depth:.2f}",
                )

        return GuardResult(allowed=True, reason="OK")


class LiquidityCollapseDetector:
    """스프레드 급확대 + 호가 잔량 급감 감지. Thread-safe."""

    def __init__(self, db_path: Path, baseline_window_days: int = 5) -> None:
        self._db = db_path
        self._window_days = baseline_window_days
        self._lock = threading.Lock()
        self._baseline: dict[str, float] = {}    # ticker → median spread bps
        self._last_baseline_load = 0.0
        self._baseline_ttl = 900.0               # 15분

    def detect(
        self,
        ticker: str,
        *,
        current_spread_bps: Optional[float],
        depth_ratio: Optional[float] = None,
    ) -> Optional[CollapseEvent]:
        self._maybe_refresh()
        if current_spread_bps is None:
            return None

        baseline = self._baseline.get(ticker, 30.0)
        spread_collapsed = current_spread_bps > baseline * _COLLAPSE_SPREAD_MULT
        depth_collapsed  = depth_ratio is not None and depth_ratio < _COLLAPSE_DEPTH_MIN

        if spread_collapsed or depth_collapsed:
            ev = CollapseEvent(
                ticker=ticker,
                spread_bps=current_spread_bps,
                spread_baseline_bps=baseline,
                depth_ratio=depth_ratio if depth_ratio is not None else -1.0,
                detected_at=datetime.now(timezone.utc).isoformat(),
            )
            _log.warning(
                "[LCD] collapse %s spread=%.1fbps (base=%.1f) depth_ratio=%.2f",
                ticker, current_spread_bps, baseline,
                depth_ratio if depth_ratio is not None else float("nan"),
            )
            return ev
        return None

    def _maybe_refresh(self) -> None:
        if time.monotonic() - self._last_baseline_load < self._baseline_ttl:
            return
        try:
            self._reload_baseline()
        except Exception as e:
            _log.debug("[LCD] baseline reload failed: %s", e)
        self._last_baseline_load = time.monotonic()

    def _reload_baseline(self) -> None:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=self._window_days)
        ).isoformat()
        with self._db_conn() as conn:
            rows = conn.execute(
                """SELECT ticker, AVG(spread_bps) as med
                   FROM spread_snapshots
                   WHERE snapshot_at > ? AND spread_bps IS NOT NULL
                   GROUP BY ticker""",
                (cutoff,),
            ).fetchall()
        with self._lock:
            for ticker, med in rows:
                if med and med > 0:
                    self._baseline[ticker] = float(med)
        _log.debug("[LCD] baseline refreshed: %d tickers", len(rows))

    @contextmanager
    def _db_conn(self):
        conn = sqlite3.connect(self._db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


# ── 유틸 ───────────────────────────────────────────────────────────────────────

def _compute_spread_bps(ob: dict) -> Optional[float]:
    explicit = _safe_float(ob.get("spread_bps") or ob.get("spread_pct"))
    if explicit:
        return explicit
    bid = _safe_float(ob.get("best_bid"))
    ask = _safe_float(ob.get("best_ask"))
    if bid and ask and bid > 0:
        return (ask - bid) / bid * 10_000
    return None


def _safe_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None
