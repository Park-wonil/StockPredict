"""ExecutionTelemetryService — 체결 이벤트 수집·저장의 단일 진입점.

사용법:
    svc = ExecutionTelemetryService()
    svc.init()                     # 테이블 생성 (멱등)
    order_id = svc.on_order_created(request)
    svc.on_order_submitted(order_id, result)
    svc.on_order_completed(order_id, result, orderbook=ob)
"""
from __future__ import annotations

import json
import logging
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Generator, Optional

from sqlalchemy.exc import IntegrityError

from src.execution.models import OrderRequest, OrderResult
from src.execution.telemetry.db import SessionLocal, init_tables
from src.execution.telemetry.latency import LatencyRecord, LatencyTracker
from src.execution.telemetry.models import Fill, OrderEvent, SpreadSnapshot
from src.execution.telemetry.partial_fill import PartialFillTracker
from src.execution.telemetry.slippage import calculate_slippage, estimate_commission_krw
from src.execution.telemetry.spread import build_spread_snapshot
from src.execution.telemetry import metrics as _m

_log = logging.getLogger("execution.telemetry.service")


class ExecutionTelemetryService:
    """thread-safe. 멀티 스레드 매매 루프에서 공유 인스턴스 사용 가능."""

    def __init__(self) -> None:
        self._latency = LatencyTracker()
        self._partial = PartialFillTracker()

    def init(self) -> None:
        """애플리케이션 시작 시 1회 호출. 테이블 자동 생성."""
        init_tables()
        _log.info("ExecutionTelemetryService initialized")

    # ── order 생명주기 ─────────────────────────────────────────────────────────

    def on_order_created(self, request: OrderRequest) -> str:
        """주문 생성 시 호출. order_id 반환."""
        order_id = str(uuid.uuid4())
        self._latency.start(order_id)
        self._partial.start(
            order_id,
            ticker=request.ticker,
            side=request.side,
            requested_qty=request.quantity,
        )
        self._write_event(
            order_id=order_id,
            request=request,
            event_type="CREATED",
            prev_status=None,
            new_status="PENDING",
            filled_qty=0,
            remaining_qty=request.quantity,
        )
        _m.set_open_orders(request.ticker, 1)
        return order_id

    def on_order_submitted(self, order_id: str, result: OrderResult) -> None:
        """broker에 주문 전송 직후 호출."""
        self._latency.mark_submitted(order_id)
        lat = self._latency.get(order_id)
        self._write_event(
            order_id=order_id,
            request=result.request,
            event_type="SUBMITTED",
            prev_status="PENDING",
            new_status=result.status,
            filled_qty=result.filled_quantity,
            remaining_qty=result.remaining_quantity,
            order_no=result.order_no,
            attempt=result.attempts,
            latency_ms=lat.submit_latency_ms if lat else None,
            raw=result.raw,
        )
        _m.record_order(
            result.request.ticker, result.request.side,
            result.request.strategy_id, result.status,
        )

    def on_order_completed(
        self,
        order_id: str,
        result: OrderResult,
        *,
        orderbook: Optional[dict[str, Any]] = None,
        market_price_at_order: Optional[float] = None,
    ) -> None:
        """주문 완료(체결/취소/실패) 시 호출. fill 기록 + 이벤트 기록."""
        lat_rec = self._latency.mark_completed(order_id)
        self._latency.pop(order_id)

        # 호가 스냅샷
        if orderbook:
            snap = build_spread_snapshot(
                ticker=result.request.ticker,
                orderbook=orderbook,
                order_id=order_id,
            )
            if snap:
                snap_spread_bps = snap.spread_bps  # session 닫기 전에 값 캡처
                self._save_snapshot(snap)
                _m.record_spread(result.request.ticker, snap_spread_bps)

        # 체결 기록
        if result.filled_quantity > 0:
            self._record_fill(
                order_id=order_id,
                result=result,
                lat_rec=lat_rec,
                market_price_at_order=market_price_at_order,
            )

        # 완료 이벤트
        otf_ms = lat_rec.order_to_fill_ms if lat_rec else None
        self._write_event(
            order_id=order_id,
            request=result.request,
            event_type=result.status,
            prev_status="SUBMITTED",
            new_status=result.status,
            filled_qty=result.filled_quantity,
            remaining_qty=result.remaining_quantity,
            order_no=result.order_no,
            avg_fill_price=result.avg_fill_price or None,
            error_msg=result.error,
            attempt=result.attempts,
            order_to_fill_ms=otf_ms,
            raw=result.raw,
            is_dry_run=result.request.order_type == "MARKET" and result.status == "FILLED"
                and result.order_no.startswith("DRYRUN") if result.order_no else False,
        )
        _m.set_open_orders(result.request.ticker, 0)

    def on_partial_fill(
        self,
        order_id: str,
        *,
        fill_qty: int,
        fill_price: float,
        result: OrderResult,
    ) -> None:
        """부분 체결 발생 시 호출 (fill_poll 루프에서)."""
        self._latency.mark_first_fill(order_id)
        new_status = self._partial.apply_fill(order_id, fill_qty, fill_price)
        lat = self._latency.get(order_id)
        self._write_event(
            order_id=order_id,
            request=result.request,
            event_type="PARTIALLY_FILLED",
            prev_status="SUBMITTED",
            new_status=new_status or "PARTIALLY_FILLED",
            filled_qty=result.filled_quantity,
            remaining_qty=result.remaining_quantity,
            order_no=result.order_no,
            avg_fill_price=result.avg_fill_price or None,
            latency_ms=lat.order_to_fill_ms if lat else None,
        )

    # ── 내부 기록 ──────────────────────────────────────────────────────────────

    def _record_fill(
        self,
        order_id: str,
        result: OrderResult,
        lat_rec: Optional[LatencyRecord],
        market_price_at_order: Optional[float],
    ) -> None:
        # Duplicate fill guard: if fills table already has a record for this
        # order_id with matching qty, skip insertion to prevent double-counting.
        if result.filled_quantity > 0 and self._fill_already_recorded(
            order_id, result.filled_quantity
        ):
            _log.warning(
                "[FILL-DEDUP] duplicate fill skipped order_id=%s qty=%d",
                order_id, result.filled_quantity,
            )
            return

        req = result.request
        fill_value = result.avg_fill_price * result.filled_quantity if result.avg_fill_price else 0.0
        commission = estimate_commission_krw(
            fill_value,
            is_buy=req.side == "BUY",
        )
        slip = calculate_slippage(
            fill_price=result.avg_fill_price or 0,
            fill_qty=result.filled_quantity,
            side=req.side,
            intended_price=req.limit_price if req.order_type == "LIMIT" else None,
            market_price_at_order=market_price_at_order,
        )

        now = datetime.now(timezone.utc).isoformat()
        fill = Fill(
            order_id=order_id,
            order_no=result.order_no or None,
            ticker=req.ticker,
            side=req.side,
            fill_qty=result.filled_quantity,
            fill_price=result.avg_fill_price or 0.0,
            fill_value_krw=fill_value,
            commission_krw=commission,
            net_value_krw=fill_value + commission if req.side == "BUY" else fill_value - commission,
            intended_price=req.limit_price if req.limit_price else None,
            market_price_at_order=market_price_at_order,
            slippage_krw=slip.slippage_krw if slip else None,
            slippage_bps=slip.slippage_bps if slip else None,
            strategy_id=req.strategy_id,
            filled_at=result.completed_at.isoformat() if result.completed_at else now,
            received_at=now,
            is_dry_run=bool(result.order_no and result.order_no.startswith("DRYRUN")),
            extra=json.dumps({"raw": result.raw}, ensure_ascii=False) if result.raw else None,
        )

        with self._session() as sess:
            sess.add(fill)

        _m.record_fill(
            req.ticker, req.side, req.strategy_id,
            fill_value_krw=fill_value,
            slippage_bps=slip.slippage_bps if slip else None,
            order_to_fill_ms=lat_rec.order_to_fill_ms if lat_rec else None,
            commission_krw=commission,
        )
        _log.info(
            "[FILL] %s %s %d주 @%.0f | slip=%.1fbps | commission=%.0f원",
            req.side, req.ticker, result.filled_quantity,
            result.avg_fill_price or 0,
            slip.slippage_bps if slip else 0,
            commission,
        )

    def _write_event(
        self,
        *,
        order_id: str,
        request: OrderRequest,
        event_type: str,
        prev_status: Optional[str],
        new_status: str,
        filled_qty: int,
        remaining_qty: int,
        order_no: Optional[str] = None,
        avg_fill_price: Optional[float] = None,
        error_msg: Optional[str] = None,
        attempt: int = 1,
        latency_ms: Optional[float] = None,
        order_to_fill_ms: Optional[float] = None,
        raw: Optional[dict] = None,
        is_dry_run: bool = False,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        event = OrderEvent(
            order_id=order_id,
            order_no=order_no,
            ticker=request.ticker,
            side=request.side,
            order_type=request.order_type,
            requested_qty=request.quantity,
            limit_price=request.limit_price if request.limit_price else None,
            strategy_id=request.strategy_id,
            idempotency_key=request.idempotency_key,
            event_type=event_type,
            prev_status=prev_status,
            new_status=new_status,
            filled_qty=filled_qty,
            remaining_qty=remaining_qty,
            avg_fill_price=avg_fill_price,
            error_msg=error_msg,
            attempt=attempt,
            latency_ms=round(latency_ms, 2) if latency_ms is not None else None,
            order_to_fill_ms=round(order_to_fill_ms, 2) if order_to_fill_ms is not None else None,
            event_at=now,
            is_dry_run=is_dry_run,
            raw=json.dumps(raw, ensure_ascii=False, default=str) if raw else None,
        )
        with self._session() as sess:
            try:
                sess.add(event)
            except IntegrityError:
                # event_id UUID 충돌 (극히 희박) — 로그만 남기고 무시
                _log.warning("[TELEMETRY] event_id duplicate, skipping: %s", event_type)

    def _fill_already_recorded(self, order_id: str, qty: int) -> bool:
        """fills 테이블에 같은 order_id + qty 기록이 존재하는지 확인."""
        try:
            with self._session() as sess:
                from sqlalchemy import text
                row = sess.execute(
                    text(
                        "SELECT COUNT(*) FROM fills "
                        "WHERE order_id = :oid AND fill_qty = :qty AND is_dry_run = 0"
                    ),
                    {"oid": order_id, "qty": qty},
                ).scalar()
                return (row or 0) > 0
        except Exception as e:
            _log.debug("[FILL-DEDUP] dedup check failed: %s", e)
            return False  # on error, allow insertion (safer)

    def _save_snapshot(self, snap: SpreadSnapshot) -> None:
        with self._session() as sess:
            try:
                sess.add(snap)
            except IntegrityError:
                _log.debug("[TELEMETRY] snapshot duplicate, skipping")

    @contextmanager
    def _session(self) -> Generator:
        sess = SessionLocal()
        try:
            yield sess
            sess.commit()
        except Exception:
            sess.rollback()
            raise
        finally:
            sess.close()


# 프로세스당 싱글톤 — trading_bot/main.py 에서 init() 호출
telemetry = ExecutionTelemetryService()
