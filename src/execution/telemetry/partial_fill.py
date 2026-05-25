"""부분 체결 상태 머신 — 단계별 fill 누적 및 상태 전이 추적."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


@dataclass
class PartialFillState:
    order_id: str
    requested_qty: int
    side: str
    ticker: str

    filled_qty: int = 0
    fills: list[dict] = field(default_factory=list)  # {qty, price, at}
    status: str = "SUBMITTED"
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def remaining_qty(self) -> int:
        return self.requested_qty - self.filled_qty

    @property
    def is_complete(self) -> bool:
        return self.status in ("FILLED", "CANCELLED", "FAILED")

    @property
    def avg_fill_price(self) -> Optional[float]:
        if not self.fills:
            return None
        total_value = sum(f["qty"] * f["price"] for f in self.fills)
        total_qty = sum(f["qty"] for f in self.fills)
        return round(total_value / total_qty, 2) if total_qty else None

    def apply_fill(self, qty: int, price: float) -> str:
        """체결 적용. 반환값: 새 status.

        Idempotency guard: 동일 (qty, price) 조합이 직전 fill과 동일하면 중복으로 간주하고 무시.
        완전한 멱등성이 아니라 "연속 동일 fill" 방어이므로 broker 재전송 시나리오 커버.
        """
        with self._lock:
            if self.is_complete:
                return self.status
            # Duplicate guard: same qty+price as the immediately preceding fill
            if self.fills:
                last = self.fills[-1]
                if last["qty"] == qty and abs(last["price"] - price) < 1.0:
                    return self.status  # idempotent — skip duplicate
            self.filled_qty += qty
            self.fills.append({
                "qty": qty,
                "price": price,
                "at": datetime.now(timezone.utc).isoformat(),
            })
            if self.filled_qty >= self.requested_qty:
                self.status = "FILLED"
            else:
                self.status = "PARTIALLY_FILLED"
        return self.status

    def apply_cancel(self) -> str:
        with self._lock:
            if self.is_complete:
                return self.status
            self.status = "PARTIALLY_FILLED" if self.filled_qty > 0 else "CANCELLED"
        return self.status

    def apply_fail(self, error: str) -> str:
        with self._lock:
            if self.is_complete:
                return self.status
            self.status = "FAILED"
        return self.status


class PartialFillTracker:
    """order_id별 부분 체결 상태 관리. thread-safe."""

    def __init__(self) -> None:
        self._states: dict[str, PartialFillState] = {}
        self._lock = threading.Lock()

    def start(self, order_id: str, *, ticker: str, side: str, requested_qty: int) -> PartialFillState:
        state = PartialFillState(
            order_id=order_id,
            requested_qty=requested_qty,
            side=side,
            ticker=ticker,
        )
        with self._lock:
            self._states[order_id] = state
        return state

    def get(self, order_id: str) -> Optional[PartialFillState]:
        with self._lock:
            return self._states.get(order_id)

    def apply_fill(self, order_id: str, qty: int, price: float) -> Optional[str]:
        state = self.get(order_id)
        if state is None:
            return None
        return state.apply_fill(qty, price)

    def finalize(self, order_id: str) -> Optional[PartialFillState]:
        """완료된 state 반환 후 제거."""
        with self._lock:
            state = self._states.get(order_id)
            if state and state.is_complete:
                del self._states[order_id]
                return state
        return state
