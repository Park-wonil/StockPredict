"""Deterministic local investment committee.

This is not a predictive AI model.  It is a local, reproducible decision
simulator that lets the project validate committee flow, disagreement handling,
and model-risk logging before paid LLM/API integration is enabled.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from src.ai.governance import CommitteeRole, committee_roles
from config import cfg
from src.core import EventStore

Signal = Literal["BUY", "SELL", "HOLD", "NO_SIGNAL"]


@dataclass(frozen=True)
class LocalCommitteeSignal:
    role_id: str
    title: str
    signal: Signal
    confidence: float
    risk_score: float
    max_position_pct: float
    thesis: tuple[str, ...]
    opposing_scenarios: tuple[str, ...]
    uncertainty_factors: tuple[str, ...]
    narrative: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LocalCommitteeDecision:
    ticker: str
    generated_at: str
    final_signal: Signal
    confidence: float
    composite_risk_score: float
    disagreement_level: str
    max_position_pct: float
    weighted_score: float
    signals: tuple[LocalCommitteeSignal, ...] = field(default_factory=tuple)
    key_risks: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["signals"] = [s.to_dict() for s in self.signals]
        return data


class LocalInvestmentCommittee:
    def __init__(self, store: EventStore | None = None) -> None:
        self.store = store or EventStore()

    def analyze(self, ticker: str) -> LocalCommitteeDecision:
        ticker = ticker.strip().upper()
        allowed, reason = self._cost_gate(ticker)
        if not allowed:
            decision = _blocked_decision(ticker, reason)
            self.store.append(
                "ai_committee_decision",
                "LocalInvestmentCommittee.cost_gate",
                decision.to_dict(),
                severity="WARN",
            )
            return decision

        context = self._build_context(ticker)
        signals = tuple(_role_signal(role, ticker, context) for role in committee_roles)
        decision = _combine_signals(ticker, signals)
        self.store.append(
            "ai_committee_decision",
            "LocalInvestmentCommittee.analyze",
            decision.to_dict(),
            severity="INFO" if decision.final_signal != "SELL" else "WARN",
        )
        return decision

    def analyze_strategy_candidates(self, limit: int | None = None) -> list[LocalCommitteeDecision]:
        candidates = self.latest_strategy_candidates()
        if limit is None:
            limit = cfg.AI_MAX_ANALYSES_PER_DAY
        decisions = []
        for candidate in candidates[:limit]:
            decisions.append(self.analyze(str(candidate["ticker"])))
        if not candidates:
            self.store.append(
                "ai_committee_skip",
                "LocalInvestmentCommittee.analyze_strategy_candidates",
                {"reason": "최근 전략 스크리닝 후보가 없어 AI 분석을 생략"},
            )
        return decisions

    def latest_strategy_candidates(self) -> list[dict[str, Any]]:
        rows = self.store.latest(limit=1, event_type="strategy_signal")
        if not rows:
            return []
        candidates = rows[0].get("payload", {}).get("candidates", [])
        normalized = [c for c in candidates if str(c.get("ticker", "")).strip()]
        return normalized[:cfg.AI_MAX_ANALYSES_PER_DAY]

    def _cost_gate(self, ticker: str) -> tuple[bool, str]:
        is_recent_candidate = _is_recent_strategy_candidate(self.store, ticker)
        if (
            cfg.AI_REQUIRE_STRATEGY_CANDIDATE
            and not is_recent_candidate
            and ticker not in set(cfg.KOSPI_TOP30[: min(cfg.UNIVERSE_SIZE, len(cfg.KOSPI_TOP30))])
        ):
            return False, f"{ticker}는 {cfg.UNIVERSE_NAME} universe 밖입니다."

        today_prefix = datetime.now().date().isoformat()
        decisions = self.store.latest(limit=300, event_type="ai_committee_decision")
        todays = [
            row for row in decisions
            if str(row.get("created_at", "")).startswith(today_prefix)
        ]
        unique_tickers = {
            str(row.get("payload", {}).get("ticker", "")).upper()
            for row in todays
            if row.get("payload", {}).get("ticker")
        }
        if ticker not in unique_tickers and len(unique_tickers) >= cfg.AI_MAX_ANALYSES_PER_DAY:
            return False, (
                f"하루 AI 분석 한도 {cfg.AI_MAX_ANALYSES_PER_DAY}종목에 도달했습니다. "
                "비용 절감을 위해 추가 분석을 차단합니다."
            )

        latest_same = next(
            (
                row for row in decisions
                if str(row.get("payload", {}).get("ticker", "")).upper() == ticker
            ),
            None,
        )
        if latest_same:
            created_at = _parse_dt(str(latest_same.get("created_at", "")))
            if created_at and datetime.now() - created_at < timedelta(minutes=cfg.AI_REANALYZE_COOLDOWN_MIN):
                return False, (
                    f"{ticker}는 최근 분석 후 {cfg.AI_REANALYZE_COOLDOWN_MIN}분이 지나지 않았습니다. "
                    "캐시된 판단을 우선 사용하세요."
                )

        if cfg.AI_REQUIRE_STRATEGY_CANDIDATE and not is_recent_candidate:
            return False, (
                f"{ticker}는 최근 전략 스크리닝 후보가 아닙니다. "
                "AI 비용 절감을 위해 스크리닝 후보만 심층 분석합니다."
            )

        return True, "allowed"

    def _build_context(self, ticker: str) -> dict[str, Any]:
        latest_trade = _event_payload(self.store.latest(limit=1, event_type="realtime_trade"))
        latest_orderbook = _event_payload(self.store.latest(limit=1, event_type="realtime_orderbook"))
        latest_kis_check = _event_payload(self.store.latest(limit=1, event_type="kis_check"))
        latest_risk = _event_payload(self.store.latest(limit=1, event_type="risk_assessment"))
        return {
            "ticker": ticker,
            "latest_trade": latest_trade,
            "latest_orderbook": latest_orderbook,
            "latest_kis_check": latest_kis_check,
            "latest_risk": latest_risk,
            "has_realtime": bool(latest_trade or latest_orderbook),
            "kis_ok": bool(latest_kis_check and latest_kis_check.get("ok") is True),
            "risk_allowed": None if not latest_risk else bool(latest_risk.get("allowed")),
        }


def _role_signal(role: CommitteeRole, ticker: str, context: dict[str, Any]) -> LocalCommitteeSignal:
    has_realtime = context["has_realtime"]
    kis_ok = context["kis_ok"]
    risk_allowed = context["risk_allowed"]

    base_uncertainty = []
    if not kis_ok:
        base_uncertainty.append("KIS 연결 점검이 통과하지 않아 계좌/시세 신뢰도가 낮음")
    if not has_realtime:
        base_uncertainty.append("실시간 체결/호가 데이터가 아직 수신되지 않음")

    if role.role_id == "risk_cio":
        if risk_allowed is False:
            signal: Signal = "NO_SIGNAL"
            confidence = 72.0
            risk = 8.0
            thesis = ("최근 리스크 평가가 거래를 허용하지 않음", "계좌 보호가 신호보다 우선")
        elif not kis_ok:
            signal = "NO_SIGNAL"
            confidence = 65.0
            risk = 7.5
            thesis = ("KIS 인증이 통과하지 않아 운용 전제 미충족", "실패 시 주문/체결 상태를 확인할 수 없음")
        else:
            signal = "HOLD"
            confidence = 52.0
            risk = 5.5
            thesis = ("리스크 게이트의 추가 실시간 입력 대기", "포지션 한도 내에서만 검토 가능")
    elif role.role_id == "execution_trader":
        if not kis_ok:
            signal = "NO_SIGNAL"
            confidence = 70.0
            risk = 7.0
            thesis = ("토큰/계좌 점검 실패 상태에서는 주문 라우팅 불가", "체결 추적 전제 미충족")
        elif not has_realtime:
            signal = "HOLD"
            confidence = 58.0
            risk = 6.2
            thesis = ("실시간 호가 수신 전까지 슬리피지 추정 불완전", "주문 가능성보다 체결 품질 확인이 우선")
        else:
            signal = "HOLD"
            confidence = 55.0
            risk = 5.2
            thesis = ("실시간 데이터 수신 확인", "시장가 주문 전 호가 공백 확인 필요")
    elif role.role_id == "quant_trader":
        signal = "NO_SIGNAL"
        confidence = 62.0
        risk = 7.0
        thesis = ("워크포워드/OOS 검증 결과가 아직 연결되지 않음", "거래비용 반영 기대값이 확인되지 않음")
    elif role.role_id == "ai_modeling_phd":
        signal = "NO_SIGNAL"
        confidence = 68.0
        risk = 7.2
        thesis = ("유료 LLM 호출 없이 로컬 deterministic 검증 모드", "제공되지 않은 뉴스/재무 수치를 생성하지 않음")
    elif role.role_id == "kr_equity_research":
        signal = "NO_SIGNAL" if not kis_ok else "HOLD"
        confidence = 50.0 if kis_ok else 60.0
        risk = 6.0 if kis_ok else 6.8
        thesis = ("실시간/재무 데이터 품질 확인 후 판단 가능", "확인되지 않은 펀더멘털 추정은 금지")
    elif role.role_id == "investment_product_phd":
        signal = "HOLD" if kis_ok else "NO_SIGNAL"
        confidence = 56.0
        risk = 6.4
        thesis = (
            "전략은 모의투자 성과와 실전 비용 차이를 분리해 검증해야 함",
            "고객 적합성과 손실 고지가 상품화 전제 조건",
        )
    elif role.role_id == "ai_compliance_officer":
        signal = "NO_SIGNAL"
        confidence = 74.0
        risk = 7.4
        thesis = (
            "AI 판단과 주문 전환 근거의 감사 로그가 사업 책임의 핵심",
            "실전 제공 전 데이터 라이선스와 투자자 고지 체계가 필요",
        )
    elif role.role_id == "ai_business_operator":
        signal = "HOLD" if kis_ok else "NO_SIGNAL"
        confidence = 58.0
        risk = 6.6
        thesis = (
            "장애 대응과 비용 한도가 검증되어야 지속 운영 가능",
            "대시보드 상태와 실제 주문 상태의 불일치 위험을 관리해야 함",
        )
    else:
        signal = "HOLD" if kis_ok else "NO_SIGNAL"
        confidence = 50.0
        risk = 6.0
        thesis = ("운영 데이터 추가 수집 대기", "불확실성 구간에서는 포지션 축소")

    opposing = tuple(role.blocks_trade_when[:2])
    uncertainty = tuple(base_uncertainty or ("검증 데이터가 제한적이므로 확신도 상향 불가",))
    narrative = (
        f"{role.title} 관점에서 {ticker}는 현재 {signal}입니다. "
        f"이 판단은 미래 예측이 아니라 현재 시스템 증거에 대한 운용 판단입니다. "
        f"핵심 근거는 {', '.join(thesis)}입니다. "
        f"반대 가능성은 {', '.join(opposing)}이며, 불확실성은 {', '.join(uncertainty)}입니다."
    )
    return LocalCommitteeSignal(
        role_id=role.role_id,
        title=role.title,
        signal=signal,
        confidence=confidence,
        risk_score=risk,
        max_position_pct=0.0 if signal == "NO_SIGNAL" else 1.0,
        thesis=tuple(thesis),
        opposing_scenarios=opposing,
        uncertainty_factors=uncertainty,
        narrative=narrative,
    )


def _combine_signals(ticker: str, signals: tuple[LocalCommitteeSignal, ...]) -> LocalCommitteeDecision:
    score_map = {"BUY": 1.0, "SELL": -1.0, "HOLD": 0.0, "NO_SIGNAL": 0.0}
    weighted = sum(score_map[s.signal] * (s.confidence / 100) for s in signals) / max(len(signals), 1)
    composite_risk = sum(s.risk_score for s in signals) / max(len(signals), 1)
    signal_set = {s.signal for s in signals}

    if "BUY" in signal_set and "SELL" in signal_set:
        disagreement = "EXTREME"
    elif len(signal_set - {"NO_SIGNAL"}) <= 1:
        disagreement = "LOW"
    elif len(signal_set) <= 2:
        disagreement = "MEDIUM"
    else:
        disagreement = "HIGH"

    if composite_risk >= 7.0 or disagreement in ("HIGH", "EXTREME"):
        final: Signal = "NO_SIGNAL"
    elif weighted > 0.25:
        final = "BUY"
    elif weighted < -0.25:
        final = "SELL"
    else:
        final = "HOLD"

    confidence = min(100.0, max(0.0, abs(weighted) * 100 + 45.0))
    if final == "NO_SIGNAL":
        confidence = max(confidence, 60.0)

    risks = []
    for signal in signals:
        risks.extend(signal.opposing_scenarios[:1])

    return LocalCommitteeDecision(
        ticker=ticker,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        final_signal=final,
        confidence=round(confidence, 1),
        composite_risk_score=round(composite_risk, 1),
        disagreement_level=disagreement,
        max_position_pct=0.0 if final == "NO_SIGNAL" else 1.0,
        weighted_score=round(weighted, 3),
        signals=signals,
        key_risks=tuple(dict.fromkeys(risks)),
    )


def _event_payload(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return rows[0]["payload"] if rows else None


def _blocked_decision(ticker: str, reason: str) -> LocalCommitteeDecision:
    signal = LocalCommitteeSignal(
        role_id="ai_cost_guard",
        title="AI 비용 가드",
        signal="NO_SIGNAL",
        confidence=90.0,
        risk_score=6.0,
        max_position_pct=0.0,
        thesis=("AI 비용 통제 정책에 따라 분석을 차단",),
        opposing_scenarios=("수동 승인 없이 universe/후보 밖 종목을 분석할 경우 비용 급증",),
        uncertainty_factors=(reason,),
        narrative=f"AI 비용 가드가 {ticker} 분석을 차단했습니다. 사유: {reason}",
    )
    return LocalCommitteeDecision(
        ticker=ticker,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        final_signal="NO_SIGNAL",
        confidence=90.0,
        composite_risk_score=6.0,
        disagreement_level="NONE",
        max_position_pct=0.0,
        weighted_score=0.0,
        signals=(signal,),
        key_risks=("AI 비용 초과",),
    )


def _is_recent_strategy_candidate(store: EventStore, ticker: str) -> bool:
    rows = store.latest(limit=20, event_type="strategy_signal")
    ticker = ticker.upper()
    for row in rows:
        payload = row.get("payload", {})
        for candidate in payload.get("candidates", []):
            if str(candidate.get("ticker", "")).upper() == ticker:
                return True
    return False


def _parse_dt(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None
