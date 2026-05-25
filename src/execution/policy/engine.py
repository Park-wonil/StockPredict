"""AdaptiveExecutionPolicyEngine — 메인 정책 결정 엔진.

입력:  OrderRequest + 실시간 orderbook + vi_active 플래그
출력:  PolicyDecisionResult

Verdict 계층 (낮을수록 제한 강함):
  ALLOW       — 정상 체결
  WARN        — 진행하되 모니터링 강화
  THROTTLE    — qty 50% 축소 후 진행
  LIMIT_ONLY  — 시장가 → 지정가 강제 전환
  REJECT      — 완전 차단 (shadow 모드에서는 SHADOW_REJECT)

결정 흐름:
  1. OpeningAuctionGuard  (개장 직후 시장가 / VI / 스프레드 / depth)
  2. ExecutionRegimeClassifier  (레짐 분류)
  3. LiquidityCollapseDetector  (호가 붕괴 감지)
  4. ExecutionTickerScoring  (ticker 품질 점수)
  5. ToxicityDetector  (5차원 toxicity 측정)
  6. 스프레드 기반 LIMIT_ONLY 룰
  7. 룰 조합 → 최종 verdict
  8. DB 저장 (append-only)
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.execution.policy.guards import LiquidityCollapseDetector, OpeningAuctionGuard
from src.execution.policy.regime import RegimeClassifier, REGIME_TRADEABLE
from src.execution.policy.thresholds import DynamicThresholdEngine
from src.execution.policy.ticker_scoring import ExecutionTickerScoring
from src.execution.policy.toxicity import ToxicityDetector, ToxicityResult
from src.execution.telemetry.db import SessionLocal
from src.execution.policy.models import PolicyDecision, ToxicityEvent, RegimeEvent

_log = logging.getLogger("execution.policy.engine")


@dataclass
class OrderRequest:
    ticker: str
    side: str                 # "BUY" / "SELL"
    qty: int
    order_type: str           # "MARKET" / "LIMIT"
    intended_price: float
    strategy_id: Optional[str] = None
    order_id: Optional[str] = None  # pre-assigned (optional)


# Verdict 레벨 상수
VERDICT_ALLOW        = "ALLOW"
VERDICT_WARN         = "WARN"
VERDICT_THROTTLE     = "THROTTLE"
VERDICT_LIMIT_ONLY   = "LIMIT_ONLY"
VERDICT_REJECT       = "REJECT"
VERDICT_SHADOW_REJECT = "SHADOW_REJECT"

# 실행 허용 verdict 집합
_EXECUTABLE_VERDICTS = {VERDICT_ALLOW, VERDICT_WARN, VERDICT_THROTTLE, VERDICT_LIMIT_ONLY}


@dataclass
class PolicyDecisionResult:
    decision_id: str
    order_id: Optional[str]
    ticker: str
    side: str
    requested_qty: int
    order_type: str
    verdict: str              # ALLOW / WARN / THROTTLE / LIMIT_ONLY / REJECT / SHADOW_REJECT
    reason: str
    regime: str
    toxicity_score: Optional[float]
    ticker_score: Optional[float]
    spread_bps: Optional[float]
    slippage_bps_recent: Optional[float]
    effective_qty: Optional[int] = None        # THROTTLE 시 축소된 qty
    effective_order_type: Optional[str] = None # LIMIT_ONLY 시 변환된 주문 유형
    blocking_rules: list[str] = field(default_factory=list)
    warning_rules: list[str] = field(default_factory=list)
    decided_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def is_allowed(self) -> bool:
        return self.verdict in _EXECUTABLE_VERDICTS

    @property
    def is_hard_rejected(self) -> bool:
        return self.verdict == VERDICT_REJECT

    @property
    def requires_limit_only(self) -> bool:
        return self.verdict == VERDICT_LIMIT_ONLY

    @property
    def requires_throttle(self) -> bool:
        return self.verdict == VERDICT_THROTTLE


class AdaptiveExecutionPolicyEngine:
    """실시간 market regime + historical telemetry 기반 정책 결정 엔진."""

    def __init__(
        self,
        db_path: Path,
        *,
        policy_mode: str = "shadow",      # shadow / warn_only / partial / full
    ) -> None:
        self._db           = db_path
        self._policy_mode  = policy_mode

        self._regime       = RegimeClassifier(db_path)
        self._thresholds   = DynamicThresholdEngine(db_path)
        self._toxicity     = ToxicityDetector(db_path, self._thresholds)
        self._scoring      = ExecutionTickerScoring(db_path)
        self._ob_guard     = OpeningAuctionGuard()
        self._lcd          = LiquidityCollapseDetector(db_path)
        self._prev_regime: dict[str, str] = {}

    # ── 공개 API ───────────────────────────────────────────────────────────────

    def evaluate(
        self,
        request: OrderRequest,
        *,
        orderbook: Optional[dict[str, Any]] = None,
        vi_active: bool = False,
    ) -> PolicyDecisionResult:
        decision_id = str(uuid.uuid4())
        order_id = request.order_id

        blocking_rules: list[str] = []
        warning_rules: list[str] = []

        spread_bps = _extract_spread(orderbook)
        depth_ratio = _safe_float((orderbook or {}).get("depth_ratio"))
        best_bid = _safe_float((orderbook or {}).get("best_bid"))
        best_ask = _safe_float((orderbook or {}).get("best_ask"))

        # ── 1. Regime 분류 (guard에 전달하기 위해 먼저 실행)
        regime = self._regime.classify(
            ticker=request.ticker,
            current_spread_bps=spread_bps,
            vi_active=vi_active,
        )
        self._emit_regime_event(request.ticker, regime)

        # unknown regime은 False(차단)로 처리 — default=True는 false allow 위험
        if not REGIME_TRADEABLE.get(regime, False):
            blocking_rules.append(f"REGIME_NOT_TRADEABLE:{regime}")

        # ── 2. OpeningAuctionGuard (regime 포함 전달)
        guard = self._ob_guard.check(
            order_type=request.order_type,
            side=request.side,
            orderbook=orderbook,
            vi_active=vi_active,
            regime=regime,
        )
        if not guard.allowed:
            blocking_rules.append(guard.reason)

        # ── 3. LiquidityCollapseDetector
        collapse = self._lcd.detect(
            request.ticker,
            current_spread_bps=spread_bps,
            depth_ratio=depth_ratio,
        )
        if collapse:
            blocking_rules.append("LIQUIDITY_COLLAPSE")

        # ── 4. Ticker scoring
        ticker_ts = self._scoring.score(request.ticker)
        ticker_score = ticker_ts.total
        if ticker_ts.verdict == "BLOCK":
            blocking_rules.append("TICKER_SCORE_BLOCK")
        elif ticker_ts.verdict == "WARN":
            warning_rules.append("TICKER_SCORE_WARN")

        # ── 5. Toxicity
        tox: ToxicityResult = self._toxicity.score(
            request.ticker, orderbook=orderbook, regime=regime
        )
        if tox.is_toxic:
            blocking_rules.append("TOXICITY_HIGH")
        elif tox.aggregate >= 25.0:
            warning_rules.append("TOXICITY_MEDIUM")

        # ── 6. Threshold 기반 스프레드 점검
        ts = self._thresholds.get(request.ticker)
        if spread_bps is not None:
            sv = ts.spread_verdict(spread_bps)
            if sv == "BLOCK":
                blocking_rules.append("SPREAD_BLOCK")
            elif sv == "WARN":
                warning_rules.append("SPREAD_WARN")

        # ── 6b. LIMIT_ONLY 룰
        limit_only_rules: list[str] = []
        if spread_bps is not None and ts.spread_verdict(spread_bps) == "WARN":
            if request.order_type == "MARKET":
                limit_only_rules.append("SPREAD_WARN_LIMIT_ONLY")
        if tox.aggregate >= 25.0 and request.order_type == "MARKET" and not blocking_rules:
            limit_only_rules.append("TOXICITY_MEDIUM_LIMIT_ONLY")

        # ── 6c. THROTTLE 룰
        throttle_rules: list[str] = []
        if ticker_ts.verdict == "WARN" and not blocking_rules:
            throttle_rules.append("TICKER_WARN_THROTTLE")

        # ── 7. Toxicity 이벤트 저장
        if tox.is_toxic or tox.aggregate >= 25.0:
            self._persist_toxicity_event(tox, regime)

        # ── 8. 최종 verdict (policy_mode 반영)
        verdict, reason = self._resolve_verdict(
            blocking_rules, warning_rules, limit_only_rules, throttle_rules
        )
        verdict = self._apply_policy_mode(verdict)

        # effective qty/order_type 계산
        effective_qty = request.qty
        effective_order_type = request.order_type
        if verdict == VERDICT_THROTTLE:
            effective_qty = max(1, request.qty // 2)
        if verdict in (VERDICT_LIMIT_ONLY, VERDICT_THROTTLE):
            effective_order_type = "LIMIT"

        result = PolicyDecisionResult(
            decision_id=decision_id,
            order_id=order_id,
            ticker=request.ticker,
            side=request.side,
            requested_qty=request.qty,
            order_type=request.order_type,
            verdict=verdict,
            reason=reason,
            regime=regime,
            toxicity_score=round(tox.aggregate, 2),
            ticker_score=round(ticker_score, 2),
            spread_bps=spread_bps,
            slippage_bps_recent=self._recent_slippage(request.ticker),
            effective_qty=effective_qty,
            effective_order_type=effective_order_type,
            blocking_rules=blocking_rules,
            warning_rules=warning_rules + limit_only_rules + throttle_rules,
        )

        self._persist_decision(
            result,
            policy_mode=self._policy_mode,
            threshold_set=ts,
            best_bid=best_bid,
            best_ask=best_ask,
            depth_ratio=depth_ratio,
        )

        _log.info(
            "[POLICY] %s %s %s qty=%d verdict=%s regime=%s tox=%.1f ticker_score=%.1f",
            request.ticker, request.side, request.order_type, request.qty,
            verdict, regime, tox.aggregate, ticker_score,
        )
        return result

    def set_mode(self, mode: str) -> None:
        valid = {"shadow", "warn_only", "partial", "full"}
        if mode not in valid:
            raise ValueError(f"policy_mode must be one of {valid}")
        _log.info("[POLICY] mode change %s → %s", self._policy_mode, mode)
        self._policy_mode = mode

    # ── 내부 로직 ──────────────────────────────────────────────────────────────

    def _resolve_verdict(
        self,
        blocking: list[str],
        warning: list[str],
        limit_only: list[str],
        throttle: list[str],
    ) -> tuple[str, str]:
        if blocking:
            return VERDICT_REJECT, "; ".join(blocking)
        # LIMIT_ONLY + THROTTLE 동시 발생 → THROTTLE 우선
        # (THROTTLE은 qty 축소 + LIMIT 변환 모두 포함)
        if limit_only and throttle:
            return VERDICT_THROTTLE, "; ".join(throttle + limit_only)
        if limit_only:
            return VERDICT_LIMIT_ONLY, "; ".join(limit_only)
        if throttle:
            return VERDICT_THROTTLE, "; ".join(throttle)
        if warning:
            return VERDICT_WARN, "; ".join(warning)
        return VERDICT_ALLOW, "OK"

    def _apply_policy_mode(self, verdict: str) -> str:
        """정책 모드에 따라 실제 적용 여부 결정."""
        if self._policy_mode == "shadow":
            # REJECT → SHADOW_REJECT (실제 체결은 허용, 감사 기록만)
            return VERDICT_SHADOW_REJECT if verdict == VERDICT_REJECT else verdict
        if self._policy_mode == "warn_only":
            # REJECT/THROTTLE/LIMIT_ONLY → WARN
            if verdict in (VERDICT_REJECT, VERDICT_THROTTLE, VERDICT_LIMIT_ONLY):
                return VERDICT_WARN
        # partial: THROTTLE까지는 적용, REJECT는 적용
        # full: 모두 적용 (그대로 반환)
        return verdict

    def _recent_slippage(self, ticker: str) -> Optional[float]:
        ts = self._thresholds.get(ticker)
        return round(ts.slippage_warn_bps, 2)

    def _emit_regime_event(self, ticker: str, new_regime: str) -> None:
        prev = self._prev_regime.get(ticker)
        if prev == new_regime:
            return
        self._prev_regime[ticker] = new_regime
        if prev is None:
            return
        try:
            with SessionLocal() as sess:
                ev = RegimeEvent(
                    event_id=str(uuid.uuid4()),
                    from_regime=prev,
                    to_regime=new_regime,
                    trigger="AUTO",
                    ticker=ticker,
                )
                sess.add(ev)
                sess.commit()
        except Exception as e:
            _log.debug("[POLICY] regime event persist failed: %s", e)

    def _persist_toxicity_event(self, tox: ToxicityResult, regime: str) -> None:
        worst = tox.worst_component
        comp = tox.components.get(worst) if worst else None
        try:
            with SessionLocal() as sess:
                ev = ToxicityEvent(
                    event_id=str(uuid.uuid4()),
                    ticker=tox.ticker,
                    event_type="AGGREGATE_HIGH" if tox.is_toxic else "AGGREGATE_MEDIUM",
                    severity=tox.severity,
                    component=worst,
                    current_value=comp.current_value if comp else None,
                    threshold_value=comp.threshold_warn if comp else None,
                    regime=regime,
                )
                sess.add(ev)
                sess.commit()
        except Exception as e:
            _log.debug("[POLICY] toxicity event persist failed: %s", e)

    def _persist_decision(
        self,
        r: PolicyDecisionResult,
        *,
        policy_mode: str,
        threshold_set=None,
        best_bid: Optional[float] = None,
        best_ask: Optional[float] = None,
        depth_ratio: Optional[float] = None,
    ) -> None:
        threshold_snapshot: Optional[str] = None
        if threshold_set is not None:
            try:
                threshold_snapshot = json.dumps({
                    "slippage_warn_bps":  threshold_set.slippage_warn_bps,
                    "slippage_block_bps": threshold_set.slippage_block_bps,
                    "spread_warn_bps":    threshold_set.spread_warn_bps,
                    "spread_block_bps":   threshold_set.spread_block_bps,
                    "latency_warn_ms":    threshold_set.latency_warn_ms,
                    "latency_block_ms":   threshold_set.latency_block_ms,
                    "partial_fill_warn":  threshold_set.partial_fill_warn,
                    "partial_fill_block": threshold_set.partial_fill_block,
                    "n_fills":            threshold_set.n_fills,
                    "calibrated_at":      threshold_set.calibrated_at,
                }, ensure_ascii=False)
            except Exception:
                pass

        try:
            with SessionLocal() as sess:
                rec = PolicyDecision(
                    decision_id=r.decision_id,
                    order_id=r.order_id,
                    ticker=r.ticker,
                    side=r.side,
                    requested_qty=r.requested_qty,
                    order_type=r.order_type,
                    verdict=r.verdict,
                    reason=r.reason,
                    regime=r.regime,
                    toxicity_score=r.toxicity_score,
                    ticker_score=r.ticker_score,
                    spread_bps=r.spread_bps,
                    slippage_bps_recent=r.slippage_bps_recent,
                    blocking_rules=json.dumps(r.blocking_rules, ensure_ascii=False),
                    warning_rules=json.dumps(r.warning_rules, ensure_ascii=False),
                    policy_mode=policy_mode,
                    strategy_id=None,
                    decided_at=r.decided_at,
                    created_at=r.decided_at,
                    threshold_snapshot=threshold_snapshot,
                    best_bid_at_decision=best_bid,
                    best_ask_at_decision=best_ask,
                    depth_ratio_at_decision=depth_ratio,
                )
                sess.add(rec)
                sess.commit()
        except Exception as e:
            _log.debug("[POLICY] decision persist failed: %s", e)


# ── 유틸 ───────────────────────────────────────────────────────────────────────

def _extract_spread(ob: Optional[dict]) -> Optional[float]:
    if not ob:
        return None
    explicit = _safe_float(ob.get("spread_bps") or ob.get("spread_pct"))
    if explicit:
        return explicit
    bid = _safe_float(ob.get("best_bid"))
    ask = _safe_float(ob.get("best_ask"))
    if bid and ask and bid > 0:
        return (ask - bid) / bid * 10_000
    return None


def _safe_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None
