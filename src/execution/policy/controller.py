"""AdaptiveExecutionController — 정책 평가 + execution engine 연결 오케스트레이터.

흐름:
  request → policy.evaluate() → verdict 적용 → engine.submit_order() → PF 핸들러 등록

verdict별 동작:
  ALLOW        → 원본 주문 그대로 제출
  WARN         → 주문 제출 + 모니터링 강화 로그
  THROTTLE     → qty 50% 축소 후 LIMIT 주문으로 제출
  LIMIT_ONLY   → MARKET → LIMIT 강제 전환 후 제출
  REJECT       → 주문 차단, ExecutionBlockedError raise
  SHADOW_REJECT → 실제 주문 허용, audit 기록만

audit 로그는 append-only (실패해도 주문 흐름에 영향 없음).
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from src.execution.policy.engine import (
    AdaptiveExecutionPolicyEngine,
    OrderRequest,
    PolicyDecisionResult,
    VERDICT_ALLOW,
    VERDICT_WARN,
    VERDICT_THROTTLE,
    VERDICT_LIMIT_ONLY,
    VERDICT_REJECT,
    VERDICT_SHADOW_REJECT,
)
from src.execution.policy.metrics import (
    record_blocked,
    record_warned,
    record_shadow_blocked,
    record_ticker_score,
    record_toxicity,
    policy_decision_timer,
)
from src.execution.policy.partial_fill import PartialFillTimeoutHandler
from src.execution.policy.tick import normalize_limit_price

_log = logging.getLogger("execution.policy.controller")

# 시장가 → 지정가 전환 시 discount (BUY: 현재가 × (1 - 할인), SELL: 반대)
_LIMIT_DISCOUNT_PCT = 0.001   # 0.1% (KIS 지정가 통상 슬리피지 최소화)


class ExecutionBlockedError(RuntimeError):
    """정책이 REJECT를 반환했을 때 raise."""
    def __init__(self, decision: PolicyDecisionResult) -> None:
        super().__init__(f"[BLOCKED] {decision.ticker} verdict={decision.verdict} reason={decision.reason}")
        self.decision = decision


@dataclass
class ControllerResult:
    """AdaptiveExecutionController.submit() 반환값."""
    order_id: str
    decision: PolicyDecisionResult
    execution_result: Any                    # src.execution.models.OrderResult
    policy_latency_ms: float
    was_modified: bool = False               # qty 또는 order_type이 변경됐는지
    modification_detail: Optional[str] = None


class AdaptiveExecutionController:
    """execution engine 앞에 서는 policy 게이트웨이. Thread-safe.

    사용 예::

        ctrl = AdaptiveExecutionController(
            policy_engine=policy,
            execution_engine=engine,
            db_path=Path("data/trading.db"),
        )
        try:
            result = ctrl.submit(order_req, orderbook=ob)
        except ExecutionBlockedError as e:
            log.warning("주문 차단: %s", e)
    """

    def __init__(
        self,
        policy_engine: AdaptiveExecutionPolicyEngine,
        execution_engine,              # src.execution.engine.ExecutionEngine
        db_path: Path,
        *,
        cancel_callback: Optional[Callable[[str, int], None]] = None,
        pf_timeout_sec: float = 30.0,
    ) -> None:
        self._policy  = policy_engine
        self._engine  = execution_engine
        self._pf      = PartialFillTimeoutHandler(
            timeout_sec=pf_timeout_sec,
            cancel_callback=cancel_callback or self._default_cancel,
        )

    # ── 공개 API ───────────────────────────────────────────────────────────────

    def submit(
        self,
        request: OrderRequest,
        *,
        orderbook: Optional[dict[str, Any]] = None,
        vi_active: bool = False,
        market_price: Optional[float] = None,
    ) -> ControllerResult:
        t0 = time.monotonic()

        with policy_decision_timer():
            decision = self._policy.evaluate(
                request, orderbook=orderbook, vi_active=vi_active
            )

        policy_ms = (time.monotonic() - t0) * 1000

        # _emit_metrics 내부에서 REJECT/SHADOW_REJECT 모두 처리 — 별도 호출 금지
        self._emit_metrics(decision)

        # ── REJECT: 차단
        if decision.verdict == VERDICT_REJECT:
            _log.warning(
                "[CTRL] REJECT %s %s qty=%d reason=%s",
                request.ticker, request.side, request.qty, decision.reason,
            )
            raise ExecutionBlockedError(decision)

        # ── SHADOW_REJECT: 감사 기록만, 실제 주문은 허용
        if decision.verdict == VERDICT_SHADOW_REJECT:
            _log.info("[CTRL] SHADOW_REJECT %s — proceeding anyway (shadow mode)", request.ticker)

        # ── 주문 수정 (THROTTLE / LIMIT_ONLY)
        effective_request, was_modified, mod_detail = self._apply_verdict_modifications(
            request, decision, orderbook, market_price
        )

        # ── 실제 체결
        exec_result = self._engine.submit_order(
            effective_request,
            orderbook=orderbook,
            market_price=market_price,
        )

        # ── Partial fill 추적 등록
        order_id = getattr(exec_result, "order_id", None) or str(uuid.uuid4())
        if exec_result and not getattr(exec_result, "dry_run", False):
            self._pf.register(
                order_id=order_id,
                ticker=request.ticker,
                requested_qty=effective_request.qty,
                side=request.side,
            )

        _log.info(
            "[CTRL] %s %s qty=%d→%d verdict=%s regime=%s tox=%.1f latency=%.1fms",
            request.ticker, request.side,
            request.qty, effective_request.qty,
            decision.verdict, decision.regime,
            decision.toxicity_score or 0, policy_ms,
        )

        return ControllerResult(
            order_id=order_id,
            decision=decision,
            execution_result=exec_result,
            policy_latency_ms=round(policy_ms, 2),
            was_modified=was_modified,
            modification_detail=mod_detail,
        )

    def scan_partial_fill_timeouts(self) -> list:
        """스케줄러에서 주기적으로 호출 — 타임아웃 부분체결 처리."""
        return self._pf.scan_timeouts()

    # ── 내부 ──────────────────────────────────────────────────────────────────

    def _apply_verdict_modifications(
        self,
        request: OrderRequest,
        decision: PolicyDecisionResult,
        orderbook: Optional[dict],
        market_price: Optional[float],
    ) -> tuple[OrderRequest, bool, Optional[str]]:
        """verdict에 따라 주문을 수정. 원본 변경 없이 새 객체 반환."""
        import dataclasses

        if decision.verdict == VERDICT_THROTTLE:
            new_qty = max(1, request.qty // 2)
            if request.order_type == "LIMIT":
                # 이미 LIMIT — qty만 축소, 의도한 limit price 보존
                new_req = dataclasses.replace(request, qty=new_qty)
                detail = f"THROTTLE: qty {request.qty}→{new_qty} (LIMIT@{request.intended_price} preserved)"
            else:
                raw_price = self._compute_limit_price(request, orderbook, market_price)
                tick_price = (
                    normalize_limit_price(raw_price, request.side)
                    if raw_price else int(request.intended_price or 0)
                )
                new_req = dataclasses.replace(
                    request, qty=new_qty, order_type="LIMIT", intended_price=float(tick_price)
                )
                detail = f"THROTTLE: qty {request.qty}→{new_qty}, MARKET→LIMIT@{tick_price}"
            _log.info("[CTRL] throttle %s: %s", request.ticker, detail)
            return new_req, True, detail

        if decision.verdict in (VERDICT_LIMIT_ONLY, VERDICT_SHADOW_REJECT):
            if request.order_type == "MARKET":
                raw_price = self._compute_limit_price(request, orderbook, market_price)
                tick_price = (
                    normalize_limit_price(raw_price, request.side)
                    if raw_price else int(request.intended_price or 0)
                )
                new_req = dataclasses.replace(
                    request, order_type="LIMIT", intended_price=float(tick_price)
                )
                detail = f"LIMIT_ONLY: MARKET→LIMIT@{tick_price}"
                _log.info("[CTRL] limit_only %s: %s", request.ticker, detail)
                return new_req, True, detail

        return request, False, None

    def _compute_limit_price(
        self,
        request: OrderRequest,
        orderbook: Optional[dict],
        market_price: Optional[float],
    ) -> Optional[float]:
        """슬리피지 최소화를 위한 지정가 계산.

        BUY:  best_ask × (1 - discount) — 호가 기준 약간 낮게
        SELL: best_bid × (1 + discount) — 호가 기준 약간 높게
        """
        if orderbook:
            if request.side == "BUY":
                ref = _safe_float(orderbook.get("best_ask"))
                if ref:
                    return round(ref * (1 - _LIMIT_DISCOUNT_PCT), 0)
            else:
                ref = _safe_float(orderbook.get("best_bid"))
                if ref:
                    return round(ref * (1 + _LIMIT_DISCOUNT_PCT), 0)
        if market_price:
            factor = (1 - _LIMIT_DISCOUNT_PCT) if request.side == "BUY" else (1 + _LIMIT_DISCOUNT_PCT)
            return round(market_price * factor, 0)
        return None

    def _emit_metrics(self, decision: PolicyDecisionResult) -> None:
        if decision.toxicity_score is not None:
            level = "HIGH" if decision.toxicity_score >= 50 else "MEDIUM"
            record_toxicity(decision.ticker, decision.toxicity_score, level)
        if decision.ticker_score is not None:
            record_ticker_score(decision.ticker, decision.ticker_score)
        # verdict별 단일 카운터 — 중복 호출 없음
        if decision.verdict == VERDICT_REJECT:
            reason_label = _normalize_reason_label(decision.reason)
            record_blocked(decision.ticker, reason_label, self._policy._policy_mode)
        elif decision.verdict == VERDICT_SHADOW_REJECT:
            reason_label = _normalize_reason_label(decision.reason)
            record_blocked(decision.ticker, reason_label, self._policy._policy_mode)
            record_shadow_blocked(decision.ticker)
        elif decision.verdict == VERDICT_WARN:
            reason_label = _normalize_reason_label(decision.reason)
            record_warned(decision.ticker, reason_label)

    def _default_cancel(self, order_id: str, remaining_qty: int) -> None:
        _log.warning(
            "[CTRL] partial fill timeout: order_id=%s remaining=%d — cancel not wired",
            order_id, remaining_qty,
        )


# ── 유틸 ───────────────────────────────────────────────────────────────────────

def _safe_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _normalize_reason_label(reason: str) -> str:
    """Prometheus label cardinality guard — 숫자 suffix 제거.

    "SPREAD_BLOCK:120.5bps" → "SPREAD_BLOCK"
    "TOXICITY_HIGH:67"      → "TOXICITY_HIGH"
    "TICKER_WARN_THROTTLE"  → "TICKER_WARN_THROTTLE"
    """
    if not reason:
        return "UNKNOWN"
    # 첫 번째 룰만 추출 (세미콜론으로 복수 룰 구분)
    first_rule = reason.split(";")[0].strip()
    # 콜론 이후 숫자 제거
    label = first_rule.split(":")[0].strip()
    return label[:40] or "UNKNOWN"
