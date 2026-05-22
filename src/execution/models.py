"""Execution models for order lifecycle tracking."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Optional

OrderSide = Literal["BUY", "SELL"]
OrderType = Literal["MARKET", "LIMIT"]
OrderStatus = Literal[
    "PENDING",
    "SUBMITTED",
    "PARTIALLY_FILLED",
    "FILLED",
    "FAILED",
    "CANCELLED",
    "DUPLICATE_REJECTED",
]


@dataclass(frozen=True)
class OrderRequest:
    ticker: str
    side: OrderSide
    quantity: int
    order_type: OrderType = "MARKET"
    limit_price: int = 0
    strategy_id: str = "default"
    idempotency_key: Optional[str] = None

    @property
    def kis_price(self) -> int:
        return 0 if self.order_type == "MARKET" else self.limit_price


@dataclass
class OrderResult:
    request: OrderRequest
    status: OrderStatus
    order_no: str = ""
    requested_at: datetime = field(default_factory=datetime.now)
    submitted_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    filled_quantity: int = 0
    remaining_quantity: int = 0
    avg_fill_price: float = 0.0
    attempts: int = 0
    error: Optional[str] = None
    raw: dict = field(default_factory=dict)

    @property
    def is_accepted(self) -> bool:
        return self.status in ("SUBMITTED", "PARTIALLY_FILLED", "FILLED")

    @property
    def is_filled(self) -> bool:
        return self.status == "FILLED"

    @property
    def has_fill(self) -> bool:
        return self.filled_quantity > 0
