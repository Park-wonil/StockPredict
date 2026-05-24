"""SQLAlchemy ORM models — execution telemetry tables."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.execution.telemetry.db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class Fill(Base):
    """체결 건별 기록. 부분 체결 포함 — 1 fill = broker가 보고한 1회 체결."""

    __tablename__ = "fills"
    __table_args__ = (
        Index("ix_fills_order_id", "order_id"),
        Index("ix_fills_ticker_filled_at", "ticker", "filled_at"),
        Index("ix_fills_strategy_id", "strategy_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fill_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default=_uuid)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    order_no: Mapped[Optional[str]] = mapped_column(String(32))
    ticker: Mapped[str] = mapped_column(String(12), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)

    # 체결 수량/가격
    fill_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    fill_price: Mapped[float] = mapped_column(Float, nullable=False)
    fill_value_krw: Mapped[float] = mapped_column(Float, nullable=False)
    commission_krw: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    net_value_krw: Mapped[float] = mapped_column(Float, nullable=False)

    # 슬리피지 추적
    intended_price: Mapped[Optional[float]] = mapped_column(Float)
    market_price_at_order: Mapped[Optional[float]] = mapped_column(Float)
    slippage_krw: Mapped[Optional[float]] = mapped_column(Float)
    slippage_bps: Mapped[Optional[float]] = mapped_column(Float)

    strategy_id: Mapped[Optional[str]] = mapped_column(String(64))
    broker_fill_id: Mapped[Optional[str]] = mapped_column(String(64))

    filled_at: Mapped[str] = mapped_column(String(32), nullable=False)
    received_at: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utcnow)
    is_dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    extra: Mapped[Optional[str]] = mapped_column(Text)  # JSON


class OrderEvent(Base):
    """주문 이벤트 append-only 로그. 절대 UPDATE/DELETE 금지.

    order_id 당 여러 이벤트가 쌓인다:
      CREATED → SUBMITTED → PARTIALLY_FILLED* → FILLED|CANCELLED|FAILED
    """

    __tablename__ = "order_events"
    __table_args__ = (
        Index("ix_oe_order_id", "order_id"),
        Index("ix_oe_ticker_event_at", "ticker", "event_at"),
        Index("ix_oe_strategy_event_type", "strategy_id", "event_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default=_uuid)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    order_no: Mapped[Optional[str]] = mapped_column(String(32))
    ticker: Mapped[str] = mapped_column(String(12), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    order_type: Mapped[str] = mapped_column(String(12), nullable=False)
    requested_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_price: Mapped[Optional[float]] = mapped_column(Float)
    strategy_id: Mapped[Optional[str]] = mapped_column(String(64))
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128))

    # 상태 전이
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    prev_status: Mapped[Optional[str]] = mapped_column(String(24))
    new_status: Mapped[str] = mapped_column(String(24), nullable=False)

    # 체결 현황
    filled_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    remaining_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    avg_fill_price: Mapped[Optional[float]] = mapped_column(Float)
    error_msg: Mapped[Optional[str]] = mapped_column(Text)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # 레이턴시
    latency_ms: Mapped[Optional[float]] = mapped_column(Float)
    order_to_fill_ms: Mapped[Optional[float]] = mapped_column(Float)

    event_at: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utcnow)
    is_dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    raw: Mapped[Optional[str]] = mapped_column(Text)  # JSON


class SpreadSnapshot(Base):
    """호가 스냅샷 — 주문 시점 시장 상태. 슬리피지 사후 분석에 사용."""

    __tablename__ = "spread_snapshots"
    __table_args__ = (
        Index("ix_ss_order_id", "order_id"),
        Index("ix_ss_ticker_at", "ticker", "snapshot_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default=_uuid)
    order_id: Mapped[Optional[str]] = mapped_column(String(64))
    ticker: Mapped[str] = mapped_column(String(12), nullable=False)

    best_bid: Mapped[Optional[float]] = mapped_column(Float)
    best_ask: Mapped[Optional[float]] = mapped_column(Float)
    mid_price: Mapped[Optional[float]] = mapped_column(Float)
    spread_krw: Mapped[Optional[float]] = mapped_column(Float)
    spread_bps: Mapped[Optional[float]] = mapped_column(Float)
    bid_depth_qty: Mapped[Optional[int]] = mapped_column(Integer)
    ask_depth_qty: Mapped[Optional[int]] = mapped_column(Integer)
    bid_depth_value: Mapped[Optional[float]] = mapped_column(Float)
    ask_depth_value: Mapped[Optional[float]] = mapped_column(Float)
    depth_ratio: Mapped[Optional[float]] = mapped_column(Float)
    total_bid_levels: Mapped[Optional[int]] = mapped_column(Integer)
    total_ask_levels: Mapped[Optional[int]] = mapped_column(Integer)

    snapshot_at: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_utcnow)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="orderbook")


class ExecutionAnalytic(Base):
    """일별/시간별 체결 집계 — analytics aggregation job이 UPSERT한다."""

    __tablename__ = "execution_analytics"
    __table_args__ = (
        UniqueConstraint(
            "period_type", "period_start", "ticker", "strategy_id",
            name="uq_exec_analytics_period",
        ),
        Index("ix_ea_period_start", "period_start"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    period_type: Mapped[str] = mapped_column(String(8), nullable=False)
    period_start: Mapped[str] = mapped_column(String(32), nullable=False)
    ticker: Mapped[Optional[str]] = mapped_column(String(12))
    strategy_id: Mapped[Optional[str]] = mapped_column(String(64))

    total_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    filled_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    partial_fills: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cancelled_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fill_rate: Mapped[Optional[float]] = mapped_column(Float)

    total_fill_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_fill_value: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    avg_fill_price: Mapped[Optional[float]] = mapped_column(Float)
    avg_slippage_bps: Mapped[Optional[float]] = mapped_column(Float)
    max_slippage_bps: Mapped[Optional[float]] = mapped_column(Float)
    p95_slippage_bps: Mapped[Optional[float]] = mapped_column(Float)
    avg_order_to_fill_ms: Mapped[Optional[float]] = mapped_column(Float)
    p95_order_to_fill_ms: Mapped[Optional[float]] = mapped_column(Float)
    avg_spread_bps: Mapped[Optional[float]] = mapped_column(Float)
    commission_total: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    computed_at: Mapped[str] = mapped_column(String(32), nullable=False)
