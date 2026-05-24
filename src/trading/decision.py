"""Pre-trade decision packets.

This layer records *why* a trade is allowed, reduced, blocked, or deferred.
It does not call broker APIs and it does not replace the risk engine.  It
normalizes the outputs of strategy, factor scoring, portfolio sizing, risk, and
execution quality into one audit-ready object.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


DecisionAction = Literal["APPROVE", "REDUCE_SIZE", "BLOCK", "DEFER"]


@dataclass(frozen=True)
class TradeDecisionPacket:
    ticker: str
    name: str
    action: DecisionAction
    requested_qty: int
    final_qty: int
    conviction_score: int
    risk_score: int
    execution_score: int | None
    factor_score: int | None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def is_actionable(self) -> bool:
        return self.action in ("APPROVE", "REDUCE_SIZE") and self.final_qty > 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "name": self.name,
            "action": self.action,
            "requested_qty": self.requested_qty,
            "final_qty": self.final_qty,
            "conviction_score": self.conviction_score,
            "risk_score": self.risk_score,
            "execution_score": self.execution_score,
            "factor_score": self.factor_score,
            "is_actionable": self.is_actionable,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "blockers": list(self.blockers),
            "evidence": dict(self.evidence),
        }


def build_trade_decision_packet(
    *,
    candidate: dict[str, Any],
    requested_qty: int,
    current_qty: int,
    signal_confidence: float | None = None,
    signal_score: float | None = None,
    risk_assessment: Any = None,
    sizing_decision: Any = None,
    execution_quality: Any = None,
    data_quality: Any = None,
    market_environment: dict[str, Any] | None = None,
) -> TradeDecisionPacket:
    ticker = str(candidate.get("ticker") or "")
    name = str(candidate.get("name") or ticker)
    requested_qty = max(0, int(requested_qty or 0))
    current_qty = max(0, int(current_qty or 0))

    reasons: list[str] = []
    warnings: list[str] = []
    blockers: list[str] = []

    factor_score = _factor_score(candidate)
    execution_score = _attr_int(execution_quality, "score")
    risk_score = _risk_score(risk_assessment)
    conviction = _conviction_score(
        signal_confidence=signal_confidence,
        signal_score=signal_score,
        factor_score=factor_score,
        execution_score=execution_score,
        market_environment=market_environment,
    )

    if factor_score is not None:
        reasons.append(f"팩터 {factor_score}점")
    if signal_score is not None:
        reasons.append(f"신호 {float(signal_score):.0f}점")
    if signal_confidence is not None:
        reasons.append(f"전략 신뢰도 {float(signal_confidence):.0f}%")
    if market_environment:
        env_grade = market_environment.get("grade")
        env_score = market_environment.get("score")
        if env_grade:
            reasons.append(f"시장환경 {env_grade}등급({env_score}점)")

    if risk_assessment is not None:
        allowed = bool(getattr(risk_assessment, "is_allowed", False))
        if not allowed:
            blockers.extend(list(getattr(risk_assessment, "blocking_checks", []) or []))
            if not blockers:
                blockers.append(getattr(risk_assessment, "final_verdict", "risk_blocked"))
        warnings.extend(list(getattr(risk_assessment, "warning_checks", []) or []))

    if sizing_decision is not None:
        warnings.extend(list(getattr(sizing_decision, "warnings", []) or []))
        reasons.extend(list(getattr(sizing_decision, "reasons", []) or []))
        sizing_qty = int(getattr(sizing_decision, "recommended_qty", current_qty) or 0)
        current_qty = min(current_qty, sizing_qty)

    if execution_quality is not None:
        q_action = str(getattr(execution_quality, "action", "OK"))
        warnings.extend(list(getattr(execution_quality, "warnings", []) or []))
        reasons.extend(list(getattr(execution_quality, "reasons", []) or []))
        if q_action == "BLOCK":
            blockers.append("execution_quality_block")
        elif q_action == "AVOID_MARKET_ORDER":
            warnings.append("시장가 주문 품질 낮음")

    if data_quality is not None:
        dq_action = str(getattr(data_quality, "action", "OK"))
        warnings.extend(list(getattr(data_quality, "warnings", []) or []))
        reasons.extend(list(getattr(data_quality, "reasons", []) or []))
        if dq_action == "BLOCK":
            blockers.extend(list(getattr(data_quality, "blockers", []) or []))
            if not blockers:
                blockers.append("data_quality_block")

    if current_qty <= 0:
        blockers.append("final_quantity_zero")

    if blockers:
        action: DecisionAction = "BLOCK"
        final_qty = 0
    elif current_qty < requested_qty:
        action = "REDUCE_SIZE"
        final_qty = current_qty
    elif conviction < 45:
        action = "DEFER"
        final_qty = 0
        warnings.append("종합 확신도 부족")
    else:
        action = "APPROVE"
        final_qty = current_qty

    return TradeDecisionPacket(
        ticker=ticker,
        name=name,
        action=action,
        requested_qty=requested_qty,
        final_qty=final_qty,
        conviction_score=conviction,
        risk_score=risk_score,
        execution_score=execution_score,
        factor_score=factor_score,
        reasons=_dedupe(reasons)[:12],
        warnings=_dedupe(warnings)[:12],
        blockers=_dedupe(blockers)[:12],
        evidence={
            "gap_pct": candidate.get("gap_pct"),
            "volume_ratio": candidate.get("volume_ratio"),
            "sector": candidate.get("sector"),
            "factor_grade": candidate.get("factor_grade") or (candidate.get("factor") or {}).get("grade")
            if isinstance(candidate.get("factor"), dict) else candidate.get("factor_grade"),
            "risk_verdict": getattr(risk_assessment, "final_verdict", None),
            "execution_grade": getattr(execution_quality, "grade", None),
            "data_quality_score": getattr(data_quality, "score", None),
            "data_quality_action": getattr(data_quality, "action", None),
        },
    )


def _conviction_score(
    *,
    signal_confidence: float | None,
    signal_score: float | None,
    factor_score: int | None,
    execution_score: int | None,
    market_environment: dict[str, Any] | None,
) -> int:
    pieces: list[tuple[float, float]] = []
    if signal_confidence is not None:
        pieces.append((float(signal_confidence), 0.30))
    if signal_score is not None:
        pieces.append((float(signal_score), 0.25))
    if factor_score is not None:
        pieces.append((float(factor_score), 0.25))
    if execution_score is not None:
        pieces.append((float(execution_score), 0.10))
    if market_environment and market_environment.get("score") is not None:
        pieces.append((float(market_environment.get("score")), 0.10))
    if not pieces:
        return 40
    weighted = sum(v * w for v, w in pieces)
    weights = sum(w for _, w in pieces)
    return int(max(0, min(100, round(weighted / weights))))


def _risk_score(risk_assessment: Any) -> int:
    if risk_assessment is None:
        return 50
    if not getattr(risk_assessment, "is_allowed", False):
        return 100
    warnings = len(getattr(risk_assessment, "warning_checks", []) or [])
    return min(100, 20 + warnings * 15)


def _factor_score(candidate: dict[str, Any]) -> int | None:
    value = candidate.get("factor_score")
    if value is None and isinstance(candidate.get("factor"), dict):
        value = candidate["factor"].get("total_score")
    try:
        if value is None:
            return None
        return int(max(0, min(100, round(float(value)))))
    except (TypeError, ValueError):
        return None


def _attr_int(obj: Any, name: str) -> int | None:
    try:
        value = getattr(obj, name)
        if value is None:
            return None
        return int(max(0, min(100, round(float(value)))))
    except (TypeError, ValueError, AttributeError):
        return None


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out
