"""호가 스냅샷 수집 — 주문 시점 시장 상태 기록."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from src.execution.telemetry.models import SpreadSnapshot


def build_spread_snapshot(
    *,
    ticker: str,
    orderbook: Optional[dict[str, Any]],
    order_id: Optional[str] = None,
    source: str = "orderbook",
) -> Optional[SpreadSnapshot]:
    """
    orderbook dict에서 SpreadSnapshot ORM 객체를 생성한다.
    orderbook이 None이거나 유효한 호가 정보가 없으면 None 반환.

    orderbook 키 규격 (KIS 기준):
      best_bid, best_ask, bid_sizes (list), ask_sizes (list),
      spread_pct, depth_ratio
    """
    if not orderbook:
        return None

    best_bid = _pos(orderbook.get("best_bid"))
    best_ask = _pos(orderbook.get("best_ask"))
    if best_bid is None and best_ask is None:
        return None

    mid = None
    spread_krw = None
    spread_bps = None
    if best_bid and best_ask:
        mid = (best_bid + best_ask) / 2
        spread_krw = best_ask - best_bid
        if mid > 0:
            spread_bps = (spread_krw / mid) * 10_000

    bid_sizes: list = orderbook.get("bid_sizes") or []
    ask_sizes: list = orderbook.get("ask_sizes") or []
    bid_depth_qty = _safe_sum(bid_sizes)
    ask_depth_qty = _safe_sum(ask_sizes)
    bid_depth_value = (bid_depth_qty * best_bid) if bid_depth_qty and best_bid else None
    ask_depth_value = (ask_depth_qty * best_ask) if ask_depth_qty and best_ask else None

    depth_ratio = None
    if ask_depth_qty and ask_depth_qty > 0:
        depth_ratio = orderbook.get("depth_ratio") or (
            (bid_depth_qty / ask_depth_qty) if bid_depth_qty else None
        )

    return SpreadSnapshot(
        order_id=order_id,
        ticker=ticker,
        best_bid=best_bid,
        best_ask=best_ask,
        mid_price=round(mid, 2) if mid else None,
        spread_krw=round(spread_krw, 2) if spread_krw else None,
        spread_bps=round(spread_bps, 4) if spread_bps else None,
        bid_depth_qty=bid_depth_qty,
        ask_depth_qty=ask_depth_qty,
        bid_depth_value=round(bid_depth_value, 0) if bid_depth_value else None,
        ask_depth_value=round(ask_depth_value, 0) if ask_depth_value else None,
        depth_ratio=round(depth_ratio, 4) if depth_ratio else None,
        total_bid_levels=len(bid_sizes),
        total_ask_levels=len(ask_sizes),
        snapshot_at=datetime.now(timezone.utc).isoformat(),
        source=source,
    )


def _pos(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _safe_sum(lst: list) -> Optional[int]:
    try:
        total = sum(int(v) for v in lst if v)
        return total if total > 0 else None
    except (TypeError, ValueError):
        return None
