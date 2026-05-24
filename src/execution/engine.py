"""ExecutionEngine — order submission boundary.

This layer keeps duplicate prevention, dry-run behavior, retry policy, and
basic fill polling out of strategy code.
"""
from __future__ import annotations

import time
import os
from datetime import datetime, timedelta
from typing import Any, Optional

from src.core import get_logger
from src.execution.audit import ExecutionAuditLogger
from src.execution.models import OrderRequest, OrderResult

_log = get_logger("execution.engine")

try:
    from src.execution.telemetry.service import telemetry as _telemetry
    _TELEMETRY_ENABLED = True
except ImportError:
    _telemetry = None  # type: ignore[assignment]
    _TELEMETRY_ENABLED = False


class ExecutionEngine:
    def __init__(
        self,
        broker,
        *,
        dry_run: bool = False,
        max_retries: int = 2,
        retry_delay_sec: float = 0.5,
        duplicate_window_sec: int = 30,
        fill_poll_attempts: int = 2,
        fill_poll_delay_sec: float = 0.5,
        cancel_unfilled: bool = True,
        audit_logger: ExecutionAuditLogger | None = None,
        enable_telemetry: bool = True,
    ) -> None:
        self.broker = broker
        self.dry_run = dry_run
        self.max_retries = max_retries
        self.retry_delay_sec = retry_delay_sec
        self.duplicate_window_sec = duplicate_window_sec
        self.fill_poll_attempts = fill_poll_attempts
        self.fill_poll_delay_sec = fill_poll_delay_sec
        self.cancel_unfilled = cancel_unfilled
        self.audit = audit_logger or ExecutionAuditLogger()
        self._recent: dict[str, datetime] = {}
        self._telemetry_enabled = enable_telemetry and _TELEMETRY_ENABLED
        self._order_context: dict[str, dict] = {}  # order_id → {orderbook, market_price}

    def submit_order(
        self,
        request: OrderRequest,
        *,
        orderbook: Optional[dict[str, Any]] = None,
        market_price: Optional[float] = None,
    ) -> OrderResult:
        key = self._idempotency_key(request)
        now = datetime.now()
        self._prune_recent(now)

        # 텔레메트리: 주문 생성 이벤트
        order_id: Optional[str] = None
        if self._telemetry_enabled and _telemetry:
            try:
                order_id = _telemetry.on_order_created(request)
                self._order_context[order_id] = {
                    "orderbook": orderbook,
                    "market_price": market_price,
                }
            except Exception as _te:
                _log.debug("[TELEMETRY] on_order_created failed: %s", _te)

        if key in self._recent:
            _log.error("[DUPLICATE] %s %s %s주", request.side, request.ticker, request.quantity)
            result = OrderResult(
                request=request,
                status="DUPLICATE_REJECTED",
                completed_at=now,
                remaining_quantity=request.quantity,
                error="duplicate order rejected",
            )
            self.audit.log(result)
            self._emit_completed(order_id, result)
            return result
        self._recent[key] = now

        prod_guard = self._prod_guard(request)
        if prod_guard is not None:
            self.audit.log(prod_guard)
            self._emit_completed(order_id, prod_guard)
            return prod_guard

        affordability = self._check_buyable(request)
        if affordability is not None:
            self.audit.log(affordability)
            self._emit_completed(order_id, affordability)
            return affordability

        if self.dry_run:
            order_no = f"DRYRUN-{now.strftime('%Y%m%d%H%M%S')}"
            _log.info("[DRY-RUN] %s %s %s주", request.side, request.ticker, request.quantity)
            result = OrderResult(
                request=request,
                status="FILLED",
                order_no=order_no,
                submitted_at=now,
                completed_at=now,
                filled_quantity=request.quantity,
                remaining_quantity=0,
                avg_fill_price=float(request.limit_price or 0),
                attempts=1,
            )
            self.audit.log(result)
            self._emit_submitted(order_id, result)
            self._emit_completed(order_id, result)
            return result

        last_error = None
        for attempt in range(1, self.max_retries + 2):
            try:
                raw = self.broker.place_order(
                    request.ticker,
                    request.quantity,
                    price=request.kis_price,
                    is_buy=request.side == "BUY",
                )
                order_no = str(raw.get("ODNO") or raw.get("odno") or "")
                result = OrderResult(
                    request=request,
                    status="SUBMITTED",
                    order_no=order_no,
                    submitted_at=datetime.now(),
                    attempts=attempt,
                    remaining_quantity=request.quantity,
                    raw=raw,
                )
                self._emit_submitted(order_id, result)
                self._refresh_fill_status(result)
                self._cancel_unfilled_if_needed(result)
                _log.info(
                    "[ORDER] %s %s %s주 | %s | 주문번호=%s",
                    request.side, request.ticker, request.quantity,
                    result.status, order_no or "?",
                )
                self.audit.log(result)
                self._emit_completed(order_id, result)
                return result
            except Exception as e:
                last_error = e
                _log.warning(
                    "[ORDER RETRY] %s %s %s주 | attempt=%d | %s",
                    request.side, request.ticker, request.quantity, attempt, e,
                )
                if attempt <= self.max_retries:
                    time.sleep(self.retry_delay_sec)

        result = OrderResult(
            request=request,
            status="FAILED",
            completed_at=datetime.now(),
            remaining_quantity=request.quantity,
            attempts=self.max_retries + 1,
            error=str(last_error) if last_error else "order failed",
        )
        self.audit.log(result)
        self._emit_completed(order_id, result)
        return result

    def _check_buyable(self, request: OrderRequest) -> OrderResult | None:
        if request.side != "BUY" or self.dry_run or not hasattr(self.broker, "get_buyable"):
            return None
        try:
            data = self.broker.get_buyable(
                request.ticker,
                price=request.kis_price,
                order_type="01" if request.order_type == "MARKET" else "00",
            )
        except Exception as e:
            _log.warning("[BUYABLE] 조회 실패 — 주문 전 검사 생략 | %s", e)
            return None

        max_qty = int(data.get("cash_buy_qty") or data.get("max_buy_qty") or 0)
        if max_qty > 0 and request.quantity > max_qty:
            return OrderResult(
                request=request,
                status="FAILED",
                completed_at=datetime.now(),
                remaining_quantity=request.quantity,
                error=f"buyable quantity exceeded: requested={request.quantity}, max={max_qty}",
                raw={"buyable": data},
            )
        return None

    def _prod_guard(self, request: OrderRequest) -> OrderResult | None:
        is_paper = bool(getattr(self.broker, "is_paper", True))
        if is_paper:
            return None
        if os.getenv("KIS_ALLOW_REAL_TRADING", "false").lower() == "true":
            return None
        return OrderResult(
            request=request,
            status="FAILED",
            completed_at=datetime.now(),
            remaining_quantity=request.quantity,
            error=(
                "real trading blocked: set KIS_ALLOW_REAL_TRADING=true only after "
                "manual review of ticker, quantity, and expected amount"
            ),
        )

    def _refresh_fill_status(self, result: OrderResult) -> None:
        if not result.order_no or not hasattr(self.broker, "get_order_executions"):
            return

        for idx in range(self.fill_poll_attempts):
            if idx > 0:
                time.sleep(self.fill_poll_delay_sec)
            try:
                data = self.broker.get_order_executions(
                    result.order_no,
                    ticker=result.request.ticker,
                    side=result.request.side,
                )
            except Exception as e:
                _log.warning("[FILL POLL] 조회 실패 | order_no=%s | %s", result.order_no, e)
                return

            result.filled_quantity = int(data.get("filled_qty", 0) or 0)
            result.remaining_quantity = int(
                data.get("remaining_qty", result.request.quantity - result.filled_quantity) or 0
            )
            result.avg_fill_price = float(data.get("avg_fill_price", 0) or 0)
            result.status = self._normalize_fill_status(
                data.get("status", result.status),
                result.filled_quantity,
                result.remaining_quantity,
                result.request.quantity,
            )
            result.raw = {**result.raw, "execution": data}
            if result.status == "FILLED":
                result.completed_at = datetime.now()
                return

    def _cancel_unfilled_if_needed(self, result: OrderResult) -> None:
        if not self.cancel_unfilled:
            return
        if result.status == "FILLED" or result.remaining_quantity <= 0:
            return
        if not result.order_no or not hasattr(self.broker, "cancel_order"):
            return

        try:
            cancel_raw = self.broker.cancel_order(
                result.order_no,
                result.request.ticker,
                qty=result.remaining_quantity,
            )
            result.raw = {**result.raw, "cancel": cancel_raw}
            result.completed_at = datetime.now()
            if result.filled_quantity > 0:
                result.status = "PARTIALLY_FILLED"
                result.remaining_quantity = 0
                _log.warning(
                    "[PARTIAL] %s %s | filled=%d, unfilled cancelled",
                    result.request.side,
                    result.request.ticker,
                    result.filled_quantity,
                )
            else:
                result.status = "CANCELLED"
                _log.warning(
                    "[UNFILLED CANCELLED] %s %s | qty=%d",
                    result.request.side,
                    result.request.ticker,
                    result.request.quantity,
                )
        except Exception as e:
            result.error = f"unfilled cancel failed: {e}"
            _log.error(
                "[CANCEL FAIL] %s %s | order_no=%s | remaining=%d | %s",
                result.request.side,
                result.request.ticker,
                result.order_no,
                result.remaining_quantity,
                e,
            )

    @staticmethod
    def _normalize_fill_status(
        status: str,
        filled_qty: int,
        remaining_qty: int,
        requested_qty: int,
    ) -> str:
        status = str(status or "").upper()
        if filled_qty >= requested_qty and requested_qty > 0:
            return "FILLED"
        if filled_qty > 0 and remaining_qty > 0:
            return "PARTIALLY_FILLED"
        if status in {"FILLED", "PARTIALLY_FILLED", "CANCELLED", "FAILED"}:
            return status
        return "SUBMITTED"

    def _idempotency_key(self, request: OrderRequest) -> str:
        if request.idempotency_key:
            return request.idempotency_key
        price = request.kis_price
        return f"{request.strategy_id}:{request.side}:{request.ticker}:{request.quantity}:{price}"

    def _prune_recent(self, now: datetime) -> None:
        cutoff = now - timedelta(seconds=self.duplicate_window_sec)
        self._recent = {k: v for k, v in self._recent.items() if v >= cutoff}

    # ── telemetry helpers (절대 예외 전파 금지) ────────────────────────────────

    def _emit_submitted(self, order_id: Optional[str], result: OrderResult) -> None:
        if not self._telemetry_enabled or not _telemetry or order_id is None:
            return
        try:
            _telemetry.on_order_submitted(order_id, result)
        except Exception as e:
            _log.debug("[TELEMETRY] on_order_submitted failed: %s", e)

    def _emit_completed(self, order_id: Optional[str], result: OrderResult) -> None:
        if not self._telemetry_enabled or not _telemetry or order_id is None:
            return
        try:
            ctx = self._order_context.pop(order_id, {})
            _telemetry.on_order_completed(
                order_id, result,
                orderbook=ctx.get("orderbook"),
                market_price_at_order=ctx.get("market_price"),
            )
        except Exception as e:
            _log.debug("[TELEMETRY] on_order_completed failed: %s", e)
