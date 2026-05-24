"""실행 이벤트 리플레이 — order_events를 시간순으로 재현.

backtest engine에 실전 체결 패턴을 주입하거나,
이벤트 기반 분석(슬리피지 원인 추적 등)에 사용한다.

사용법:
    replayer = ExecutionReplayer()
    for event in replayer.replay_order("order_id_here"):
        process(event)

    for event in replayer.replay_date("2026-05-24"):
        process(event)
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Generator, Optional

from sqlalchemy import text

from src.execution.telemetry.db import get_engine

_log = logging.getLogger("execution.telemetry.replay")


@dataclass(frozen=True)
class ReplayEvent:
    event_id: str
    order_id: str
    ticker: str
    side: str
    order_type: str
    requested_qty: int
    event_type: str
    prev_status: Optional[str]
    new_status: str
    filled_qty: int
    remaining_qty: int
    avg_fill_price: Optional[float]
    limit_price: Optional[float]
    strategy_id: Optional[str]
    latency_ms: Optional[float]
    order_to_fill_ms: Optional[float]
    event_at: str
    is_dry_run: bool
    raw: Optional[dict]

    @property
    def event_dt(self) -> datetime:
        return datetime.fromisoformat(self.event_at)


class ExecutionReplayer:
    """order_events 기반 리플레이 이터레이터."""

    def replay_order(self, order_id: str) -> Generator[ReplayEvent, None, None]:
        """단일 주문의 전체 이벤트 시계열 재현."""
        rows = self._query(
            "WHERE order_id = :order_id ORDER BY id ASC",
            {"order_id": order_id},
        )
        for row in rows:
            yield _to_event(row)

    def replay_date(
        self,
        date_str: str,
        *,
        ticker: Optional[str] = None,
        strategy_id: Optional[str] = None,
        include_dry_run: bool = False,
    ) -> Generator[ReplayEvent, None, None]:
        """날짜별 전체 이벤트 시계열 재현 (시간순)."""
        period_start = f"{date_str}T00:00:00"
        period_end = f"{date_str}T23:59:59"
        conditions = ["event_at >= :start AND event_at <= :end"]
        params: dict[str, Any] = {"start": period_start, "end": period_end}
        if ticker:
            conditions.append("ticker = :ticker")
            params["ticker"] = ticker
        if strategy_id:
            conditions.append("strategy_id = :strategy_id")
            params["strategy_id"] = strategy_id
        if not include_dry_run:
            conditions.append("is_dry_run = 0")
        where = "WHERE " + " AND ".join(conditions) + " ORDER BY id ASC"
        for row in self._query(where, params):
            yield _to_event(row)

    def replay_fills(
        self,
        date_str: str,
        *,
        ticker: Optional[str] = None,
    ) -> Generator[dict, None, None]:
        """날짜별 fills 테이블 재현 — VWAP 계산, 비용 분석용."""
        conditions = ["filled_at >= :start AND filled_at <= :end", "is_dry_run = 0"]
        params: dict[str, Any] = {
            "start": f"{date_str}T00:00:00",
            "end": f"{date_str}T23:59:59",
        }
        if ticker:
            conditions.append("ticker = :ticker")
            params["ticker"] = ticker
        where = " AND ".join(conditions)
        engine = get_engine()
        with engine.connect() as conn:
            rows = conn.execute(
                text(f"SELECT * FROM fills WHERE {where} ORDER BY filled_at ASC"),
                params,
            ).fetchall()
        for row in rows:
            yield dict(row._mapping)

    def _query(self, where_clause: str, params: dict) -> list:
        engine = get_engine()
        with engine.connect() as conn:
            rows = conn.execute(
                text(f"SELECT * FROM order_events {where_clause}"),
                params,
            ).fetchall()
        return rows


def _to_event(row) -> ReplayEvent:
    m = row._mapping
    raw = None
    if m["raw"]:
        try:
            raw = json.loads(m["raw"])
        except (ValueError, TypeError):
            pass
    return ReplayEvent(
        event_id=m["event_id"],
        order_id=m["order_id"],
        ticker=m["ticker"],
        side=m["side"],
        order_type=m["order_type"],
        requested_qty=m["requested_qty"],
        event_type=m["event_type"],
        prev_status=m["prev_status"],
        new_status=m["new_status"],
        filled_qty=m["filled_qty"],
        remaining_qty=m["remaining_qty"],
        avg_fill_price=m["avg_fill_price"],
        limit_price=m["limit_price"],
        strategy_id=m["strategy_id"],
        latency_ms=m["latency_ms"],
        order_to_fill_ms=m["order_to_fill_ms"],
        event_at=m["event_at"],
        is_dry_run=bool(m["is_dry_run"]),
        raw=raw,
    )
