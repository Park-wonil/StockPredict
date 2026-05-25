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
    from src.execution.policy.engine import (
        AdaptiveExecutionPolicyEngine as _PolicyEngine,
        OrderRequest as _PolicyOrderRequest,
        VERDICT_REJECT,
        VERDICT_SHADOW_REJECT,
        VERDICT_THROTTLE,
        VERDICT_LIMIT_ONLY,
    )
    from src.execution.policy.controller import ExecutionBlockedError
    from src.execution.policy.partial_fill import PartialFillTimeoutHandler as _PFHandler
    from src.execution.policy.tick import normalize_limit_price as _normalize_tick
    _POLICY_AVAIL = True
except ImportError:
    _POLICY_AVAIL = False

try:
    from src.execution.telemetry.service import telemetry as _telemetry
    _TELEMETRY_ENABLED = True
except ImportError:
    _telemetry = None  # type: ignore[assignment]
    _TELEMETRY_ENABLED = False

try:
    from src.execution.portfolio.engine import (
        PortfolioRiskEngine as _PortfolioEngine,
        PortfolioBlockedError as _PortfolioBlockedError,
    )
    from src.execution.portfolio.models import PortfolioOrderContext as _PortfolioCtx
    _PORTFOLIO_AVAIL = True
except ImportError:
    _PORTFOLIO_AVAIL = False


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
        policy_engine: Optional[Any] = None,   # AdaptiveExecutionPolicyEngine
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
        self._policy_engine = policy_engine if _POLICY_AVAIL else None
        self._pf_handler: Optional[Any] = None  # PartialFillTimeoutHandler — 외부 주입
        self._portfolio_engine: Optional[Any] = None  # PortfolioRiskEngine — 외부 주입

    def set_pf_handler(self, handler: Any) -> None:
        """PartialFillTimeoutHandler 주입 (컨트롤러 없이 엔진 직접 경로에서 PF 추적 활성화)."""
        self._pf_handler = handler

    def set_portfolio_engine(self, engine: Any) -> None:
        """PortfolioRiskEngine 주입 — 포트폴리오 레벨 리스크 게이트 활성화."""
        self._portfolio_engine = engine if _PORTFOLIO_AVAIL else None

    def submit_order(
        self,
        request: OrderRequest,
        *,
        orderbook: Optional[dict[str, Any]] = None,
        market_price: Optional[float] = None,
        portfolio_state: Optional[Any] = None,   # src.risk.models.PortfolioState
        adv_krw: Optional[float] = None,         # avg daily volume KRW (for portfolio ADV check)
        regime: str = "NORMAL",                  # current market regime
        today_pnl_pct: float = 0.0,              # portfolio daily PnL % (for kill switch)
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

        # Policy gate: per-order execution policy check (toxicity, regime, spread)
        if self._policy_engine is not None:
            try:
                request = self._policy_gate(
                    request, orderbook=orderbook, market_price=market_price
                )
            except ExecutionBlockedError as e:
                _log.warning("[POLICY-BLOCKED] %s", e)
                result = OrderResult(
                    request=request,
                    status="FAILED",
                    completed_at=now,
                    remaining_quantity=request.quantity,
                    error=f"policy blocked: {e}",
                )
                self.audit.log(result)
                self._emit_completed(order_id, result)
                return result

        # Portfolio gate: aggregate exposure / concentration / kill switch
        portfolio_ctx: Optional[Any] = None
        if self._portfolio_engine is not None and portfolio_state is not None:
            try:
                request, portfolio_ctx = self._portfolio_gate(
                    request,
                    portfolio_state=portfolio_state,
                    adv_krw=adv_krw,
                    regime=regime,
                    today_pnl_pct=today_pnl_pct,
                    market_price=market_price,
                )
            except Exception as e:
                _log.warning("[PORTFOLIO-BLOCKED] %s", e)
                result = OrderResult(
                    request=request,
                    status="FAILED",
                    completed_at=now,
                    remaining_quantity=request.quantity,
                    error=f"portfolio blocked: {e}",
                )
                self.audit.log(result)
                self._emit_completed(order_id, result)
                return result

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
                # ── Partial fill 추적 등록 (엔진 직접 경로)
                self._register_pf(result)
                # ── Portfolio exposure 추적 등록
                self._register_portfolio_pending(portfolio_ctx, result)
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

    def _policy_gate(
        self,
        request: OrderRequest,
        *,
        orderbook: Optional[dict[str, Any]] = None,
        market_price: Optional[float] = None,
    ) -> OrderRequest:
        """Evaluate execution policy. Returns (possibly modified) request. Raises ExecutionBlockedError on REJECT."""
        if not _POLICY_AVAIL or self._policy_engine is None:
            return request

        policy_req = _PolicyOrderRequest(
            ticker=request.ticker,
            side=request.side,
            qty=request.quantity,
            order_type=request.order_type,
            intended_price=float(request.limit_price or 0),
            strategy_id=request.strategy_id,
            order_id=request.idempotency_key,
        )

        decision = self._policy_engine.evaluate(policy_req, orderbook=orderbook)

        _log.info(
            "[POLICY] %s %s qty=%d verdict=%s regime=%s tox=%.1f",
            request.ticker, request.side, request.quantity,
            decision.verdict, decision.regime,
            decision.toxicity_score or 0,
        )

        if decision.verdict == VERDICT_REJECT:
            raise ExecutionBlockedError(decision)

        import dataclasses

        if decision.verdict == VERDICT_THROTTLE:
            new_qty = max(1, request.quantity // 2)
            if request.order_type == "LIMIT":
                # 이미 LIMIT — qty만 축소, 의도한 limit_price 보존
                _log.info("[POLICY] THROTTLE %s qty %d→%d (LIMIT@%d preserved)",
                          request.ticker, request.quantity, new_qty, request.limit_price)
                return dataclasses.replace(request, quantity=new_qty)
            limit_px = self._gate_limit_price(request.side, orderbook, market_price)
            _log.info("[POLICY] THROTTLE %s qty %d→%d MARKET→LIMIT@%s",
                      request.ticker, request.quantity, new_qty, limit_px)
            return dataclasses.replace(
                request,
                quantity=new_qty,
                order_type="LIMIT",
                limit_price=int(limit_px) if limit_px else request.limit_price,
            )

        if decision.verdict == VERDICT_LIMIT_ONLY and request.order_type == "MARKET":
            limit_px = self._gate_limit_price(request.side, orderbook, market_price)
            if limit_px:
                _log.info("[POLICY] LIMIT_ONLY %s MARKET→LIMIT@%d",
                          request.ticker, int(limit_px))
                return dataclasses.replace(
                    request,
                    order_type="LIMIT",
                    limit_price=int(limit_px),
                )

        return request

    def _gate_limit_price(
        self,
        side: str,
        orderbook: Optional[dict[str, Any]],
        market_price: Optional[float],
    ) -> Optional[float]:
        """KRX 호가단위 적용 완료된 지정가 반환."""
        _D = 0.001
        raw: Optional[float] = None
        if orderbook:
            if side == "BUY":
                ref = float(orderbook.get("best_ask") or 0)
                if ref > 0:
                    raw = ref * (1 - _D)
            else:
                ref = float(orderbook.get("best_bid") or 0)
                if ref > 0:
                    raw = ref * (1 + _D)
        if raw is None and market_price and market_price > 0:
            raw = market_price * ((1 - _D) if side == "BUY" else (1 + _D))
        if raw is None or not _POLICY_AVAIL:
            return raw
        return float(_normalize_tick(raw, side))

    def _register_pf(self, result: "OrderResult") -> None:
        """PartialFill handler 등록 — dry_run 및 즉시 체결 제외."""
        if not _POLICY_AVAIL or self._pf_handler is None:
            return
        if result.status in ("FILLED", "CANCELLED", "FAILED", "DUPLICATE_REJECTED"):
            return
        if not result.order_no:
            return
        try:
            # duplicate guard: 이미 등록된 order_no는 스킵
            existing = self._pf_handler.get_state(result.order_no)
            if existing is not None:
                return
            self._pf_handler.register(
                order_id=result.order_no,
                ticker=result.request.ticker,
                requested_qty=result.request.quantity,
                side=result.request.side,
            )
        except Exception as e:
            _log.debug("[PF] register failed %s: %s", result.order_no, e)

    def _portfolio_gate(
        self,
        request: OrderRequest,
        *,
        portfolio_state: Any,
        adv_krw: Optional[float],
        regime: str,
        today_pnl_pct: float,
        market_price: Optional[float],
    ):
        """Portfolio-level risk gate. Returns (request, PortfolioOrderContext) or raises."""
        if not _PORTFOLIO_AVAIL or self._portfolio_engine is None:
            return request, None

        ref_price = float(request.limit_price or market_price or 0)
        order_value = request.quantity * ref_price if ref_price > 0 else 0.0

        # Look up sector from existing positions
        positions = getattr(portfolio_state, "positions", {})
        existing_pos = positions.get(request.ticker)
        sector = getattr(existing_pos, "sector", None) if existing_pos else None

        ctx = _PortfolioCtx(
            order_id=request.idempotency_key or f"{request.ticker}:{request.side}:{id(request)}",
            ticker=request.ticker,
            side=request.side,
            qty=request.quantity,
            order_value=order_value,
            sector=sector,
            strategy_id=request.strategy_id,
            adv_krw=adv_krw,
        )

        verdict = self._portfolio_engine.evaluate(
            ctx,
            portfolio_state,
            regime=regime,
            today_pnl_pct=today_pnl_pct,
        )

        _log.info(
            "[PORTFOLIO] %s %s qty=%d verdict=%s gross=%.1f%%",
            request.ticker, request.side, request.quantity,
            verdict.verdict,
            verdict.snapshot.gross_exposure_pct * 100,
        )

        if verdict.verdict == "REJECT":
            raise _PortfolioBlockedError(verdict)

        if verdict.verdict == "THROTTLE" and verdict.throttle_qty is not None:
            import dataclasses
            new_qty = max(1, verdict.throttle_qty)
            _log.info(
                "[PORTFOLIO] THROTTLE %s qty %d→%d reason=%s",
                request.ticker, request.quantity, new_qty, verdict.reason,
            )
            request = dataclasses.replace(request, quantity=new_qty)
            ctx = _PortfolioCtx(
                order_id=ctx.order_id,
                ticker=ctx.ticker,
                side=ctx.side,
                qty=new_qty,
                order_value=new_qty * ref_price if ref_price > 0 else 0.0,
                sector=ctx.sector,
                strategy_id=ctx.strategy_id,
                adv_krw=ctx.adv_krw,
            )

        return request, ctx

    def _register_portfolio_pending(self, ctx: Optional[Any], result: "OrderResult") -> None:
        """Register submitted order as in-flight in the portfolio exposure tracker."""
        if not _PORTFOLIO_AVAIL or self._portfolio_engine is None or ctx is None:
            return
        if result.status in ("FAILED", "DUPLICATE_REJECTED", "CANCELLED"):
            return
        try:
            self._portfolio_engine.on_order_submitted(ctx)
        except Exception as e:
            _log.debug("[PORTFOLIO] on_order_submitted failed: %s", e)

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
