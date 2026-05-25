"""Policy persistence ORM models."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.execution.telemetry.db import Base


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PolicyDecision(Base):
    """주문별 policy 결정 기록 — append-only."""
    __tablename__ = "policy_decisions"
    __table_args__ = (
        Index("ix_pd_ticker_decided_at", "ticker", "decided_at"),
        Index("ix_pd_verdict", "verdict"),
        Index("ix_pd_order_id", "order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    decision_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default=_uid)
    order_id: Mapped[Optional[str]] = mapped_column(String(64))
    ticker: Mapped[str] = mapped_column(String(12), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    requested_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    order_type: Mapped[str] = mapped_column(String(12), nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text)
    regime: Mapped[str] = mapped_column(String(32), nullable=False)
    toxicity_score: Mapped[Optional[float]] = mapped_column(Float)
    ticker_score: Mapped[Optional[float]] = mapped_column(Float)
    spread_bps: Mapped[Optional[float]] = mapped_column(Float)
    slippage_bps_recent: Mapped[Optional[float]] = mapped_column(Float)
    blocking_rules: Mapped[Optional[str]] = mapped_column(Text)  # JSON
    warning_rules: Mapped[Optional[str]] = mapped_column(Text)   # JSON
    policy_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy_id: Mapped[Optional[str]] = mapped_column(String(64))
    decided_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_now)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_now)
    # ── 재현 가능 replay를 위한 스냅샷 컬럼 (nullable — 기존 레코드 호환)
    threshold_snapshot: Mapped[Optional[str]] = mapped_column(Text)        # JSON ThresholdSet
    best_bid_at_decision: Mapped[Optional[float]] = mapped_column(Float)   # 결정 시점 최우선 매수호가
    best_ask_at_decision: Mapped[Optional[float]] = mapped_column(Float)   # 결정 시점 최우선 매도호가
    depth_ratio_at_decision: Mapped[Optional[float]] = mapped_column(Float)


class ToxicityEvent(Base):
    """toxicity 탐지 이벤트 — append-only."""
    __tablename__ = "toxicity_events"
    __table_args__ = (
        Index("ix_te_ticker_detected_at", "ticker", "detected_at"),
        Index("ix_te_severity", "severity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default=_uid)
    ticker: Mapped[str] = mapped_column(String(12), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(12), nullable=False)
    component: Mapped[Optional[str]] = mapped_column(String(32))
    current_value: Mapped[Optional[float]] = mapped_column(Float)
    threshold_value: Mapped[Optional[float]] = mapped_column(Float)
    regime: Mapped[Optional[str]] = mapped_column(String(32))
    detected_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_now)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_now)


class RegimeEvent(Base):
    """레짐 전환 이벤트 — append-only."""
    __tablename__ = "regime_events"
    __table_args__ = (Index("ix_re_detected_at", "detected_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default=_uid)
    from_regime: Mapped[Optional[str]] = mapped_column(String(32))
    to_regime: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger: Mapped[str] = mapped_column(String(32), nullable=False)
    ticker: Mapped[Optional[str]] = mapped_column(String(12))
    trigger_value: Mapped[Optional[float]] = mapped_column(Float)
    detected_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_now)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_now)


class PolicyConfig(Base):
    """정책 설정 — key-value JSON store."""
    __tablename__ = "policy_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=_now)
