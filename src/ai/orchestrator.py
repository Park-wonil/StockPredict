"""
InvestmentOrchestrator — 전문가 에이전트 순차 분석 + 알고리즘 최종 의사결정.

흐름:
  1. 각 에이전트 순차 실행 (이전 에이전트 분석을 컨텍스트로 제공)
  2. 각 응답에서 XML 태그 파싱 → AgentSignal 생성
  3. 전문가별 신호를 알고리즘으로 합산 → InvestmentDecision 생성

최종 결정 로직:
  - 가중치 × 신호점수(BUY=+1, HOLD=0, SELL=-1) × 확신도
  - disagreement level로 포지션 크기 하향 조정
  - composite risk score가 임계값 초과 시 추가 하향
  - EXTREME disagreement → NO_SIGNAL 강제
"""
from __future__ import annotations

import re
from typing import Callable, List, Optional

import anthropic

from src.core import get_logger
from .agents import AGENT_WEIGHTS, AGENTS
from .models import AgentSignal, DisagreementLevel, InvestmentDecision, Signal

_log = get_logger("ai.orchestrator")

# 신호 → 점수 매핑
_SIGNAL_SCORES: dict[str, float] = {
    "BUY": 1.0, "SELL": -1.0, "HOLD": 0.0, "NO_SIGNAL": 0.0
}

# disagreement → 포지션 배율
_DISAGREE_MULT: dict[str, float] = {
    "NONE": 1.0, "LOW": 0.9, "MEDIUM": 0.65, "HIGH": 0.35, "EXTREME": 0.0
}


class InvestmentOrchestrator:
    def __init__(self, api_key: str) -> None:
        self.client = anthropic.Anthropic(api_key=api_key)
        self._conversation: list[dict] = []

    # ── Public API ─────────────────────────────────────────────────────────

    def run(
        self,
        ticker: str,
        company_data: dict,
        metrics: dict,
        on_agent_start: Optional[Callable] = None,
        on_text: Optional[Callable] = None,
        on_agent_done: Optional[Callable] = None,
    ) -> InvestmentDecision:
        self._conversation = []
        brief = _build_stock_brief(ticker, company_data, metrics)
        signals: List[AgentSignal] = []

        for agent in AGENTS:
            if on_agent_start:
                on_agent_start(agent)

            raw_response = self._run_agent(
                agent,
                brief,
                on_text=lambda text, a=agent: on_text(a, text) if on_text else None,
            )

            signal = _parse_signal(agent, raw_response)
            signals.append(signal)
            _log.info(
                "[%s] %s | 확신도=%d%% | 리스크=%.1f | 비중=%.1f%%",
                agent["id"], signal.signal, signal.confidence,
                signal.risk_score, signal.max_position_pct,
            )

            if on_agent_done:
                on_agent_done(agent)

        decision = _compute_decision(ticker, signals)
        _log.info(
            "최종결정: %s | 확신도=%.0f%% | 리스크=%.1f | 비중=%.1f%% | 이견=%s",
            decision.final_signal, decision.consensus_confidence,
            decision.composite_risk_score, decision.max_position_pct,
            decision.disagreement_level,
        )
        return decision

    # ── 단일 에이전트 실행 ─────────────────────────────────────────────────

    def _run_agent(self, agent: dict, brief: str, on_text: Optional[Callable]) -> str:
        context = self._build_context()

        if context:
            user_msg = (
                f"## 분석 대상 종목 데이터\n\n{brief}\n\n"
                f"---\n\n## 앞선 전문가들의 분석\n\n{context}\n\n---\n\n"
                "위 종목 데이터와 앞선 전문가들의 의견을 참고하여, "
                "당신 자신의 투자철학과 분석 기준으로 독립적인 판단을 내리십시오. "
                "동의하지 않는 부분은 명확히 반론하십시오."
            )
        else:
            user_msg = (
                f"## 분석 대상 종목 데이터\n\n{brief}\n\n---\n\n"
                "첫 번째 분석자로서, 위 데이터를 바탕으로 당신의 투자철학과 "
                "분석 기준에 따라 독립적인 판단을 내리십시오."
            )

        response = ""
        with self.client.messages.stream(
            model="claude-opus-4-7",
            max_tokens=2000,
            thinking={"type": "enabled", "budget_tokens": 3000},
            system=[{
                "type": "text",
                "text": agent["system_prompt"],
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": user_msg}],
        ) as stream:
            for text in stream.text_stream:
                if on_text:
                    on_text(text)
                response += text

        self._conversation.append({
            "agent_id": agent["id"],
            "agent_name": agent["name"],
            "role": agent["role"],
            "content": response,
        })
        return response

    def _build_context(self) -> str:
        if not self._conversation:
            return ""
        parts = []
        for msg in self._conversation:
            parts.append(
                f"**{msg['agent_name']}** ({msg['role']}):\n{msg['content']}"
            )
        return "\n\n---\n\n".join(parts)


# ── XML 태그 파싱 ──────────────────────────────────────────────────────────

def _tag(text: str, tag: str) -> Optional[str]:
    m = re.search(rf"<{tag}>(.*?)</{tag}>", text, re.DOTALL)
    return m.group(1).strip() if m else None


def _bullet_list(text: str, tag: str) -> List[str]:
    raw = _tag(text, tag)
    if not raw:
        return []
    items = []
    for line in raw.splitlines():
        line = line.strip().lstrip("-•*").strip()
        if line:
            items.append(line)
    return items


def _parse_signal(agent: dict, raw: str) -> AgentSignal:
    """에이전트 응답 텍스트에서 구조화 신호를 추출."""
    parse_failed = False

    try:
        signal_str = (_tag(raw, "신호") or "NO_SIGNAL").strip().upper()
        if signal_str not in ("BUY", "SELL", "HOLD", "NO_SIGNAL"):
            signal_str = "NO_SIGNAL"
            parse_failed = True

        confidence = _parse_float(_tag(raw, "확신도"), default=50.0, lo=0, hi=100)
        risk_score = _parse_float(_tag(raw, "리스크"), default=7.0, lo=0, hi=10)
        max_pos = _parse_float(_tag(raw, "최대비중"), default=3.0, lo=0, hi=100)

        horizon_str = (_tag(raw, "시간프레임") or agent.get("time_horizon", "MEDIUM")).upper()
        if horizon_str not in ("SHORT", "MEDIUM", "LONG"):
            horizon_str = "MEDIUM"

        narrative = _tag(raw, "분석") or raw

    except Exception as e:
        _log.error("파싱 실패 [%s]: %s", agent["id"], e)
        parse_failed = True
        signal_str, confidence, risk_score, max_pos, horizon_str = (
            "NO_SIGNAL", 0.0, 8.0, 0.0, "MEDIUM"
        )
        narrative = raw

    return AgentSignal(
        agent_id=agent["id"],
        agent_name=agent["name"],
        agent_role=agent["role"],
        emoji=agent["emoji"],
        signal=signal_str,  # type: ignore[arg-type]
        confidence=confidence,
        risk_score=risk_score,
        time_horizon=horizon_str,  # type: ignore[arg-type]
        max_position_pct=max_pos,
        thesis=_bullet_list(raw, "핵심근거"),
        opposing_scenarios=_bullet_list(raw, "반대시나리오"),
        uncertainty_factors=_bullet_list(raw, "불확실요인"),
        narrative=narrative,
        color=agent["color"],
        accent=agent["accent"],
        bg=agent["bg"],
        parse_failed=parse_failed,
    )


def _parse_float(s: Optional[str], default: float, lo: float, hi: float) -> float:
    if s is None:
        return default
    try:
        v = float(re.search(r"[\d.]+", s).group())  # type: ignore[union-attr]
        return max(lo, min(hi, v))
    except Exception:
        return default


# ── 알고리즘 합의 계산 ────────────────────────────────────────────────────

def _compute_decision(ticker: str, signals: List[AgentSignal]) -> InvestmentDecision:
    if not signals:
        return InvestmentDecision(ticker=ticker)

    # ── 표결 집계 ──────────────────────────────────────────────────────────
    votes: dict[str, int] = {"BUY": 0, "SELL": 0, "HOLD": 0, "NO_SIGNAL": 0}
    for s in signals:
        votes[s.signal] += 1

    # ── 이견 수준 ──────────────────────────────────────────────────────────
    max_votes = max(votes.values())
    n = len(signals)
    if votes["BUY"] > 0 and votes["SELL"] > 0:
        # BUY vs SELL 동시 존재는 항상 최소 HIGH
        raw_disagree = "HIGH" if max_votes >= 4 else "EXTREME"
    elif max_votes == n:
        raw_disagree = "NONE"
    elif max_votes >= n - 1:
        raw_disagree = "LOW"
    elif max_votes >= n - 2:
        raw_disagree = "MEDIUM"
    elif max_votes >= n - 3:
        raw_disagree = "HIGH"
    else:
        raw_disagree = "EXTREME"

    disagree: DisagreementLevel = raw_disagree  # type: ignore[assignment]

    # ── 가중 점수 계산 ────────────────────────────────────────────────────
    weighted_score = sum(
        _SIGNAL_SCORES.get(s.signal, 0.0)
        * AGENT_WEIGHTS.get(s.agent_id, 1.0 / n)
        * (s.confidence / 100)
        for s in signals
    )

    # 유효 가중치 합 (NO_SIGNAL 제외) — 정규화용
    active_weight = sum(
        AGENT_WEIGHTS.get(s.agent_id, 1.0 / n)
        for s in signals
        if s.signal != "NO_SIGNAL"
    ) or 1.0
    normalized = weighted_score / active_weight

    # ── 최종 신호 결정 (보수적 임계값) ────────────────────────────────────
    if disagree == "EXTREME":
        final_signal: Signal = "NO_SIGNAL"
    elif normalized > 0.30:
        final_signal = "BUY"
    elif normalized < -0.30:
        final_signal = "SELL"
    else:
        final_signal = "HOLD"

    # ── 확신도 (정규화 점수의 절댓값 → %) ───────────────────────────────
    consensus_confidence = min(100.0, abs(normalized) * 100)

    # ── 복합 리스크 점수 ──────────────────────────────────────────────────
    composite_risk = sum(s.risk_score for s in signals) / n

    # ── 포지션 크기 ───────────────────────────────────────────────────────
    # 보수적 25th percentile 사용 (최소 비중 에이전트를 과도하게 낮지 않게)
    sorted_pos = sorted(s.max_position_pct for s in signals if s.signal != "NO_SIGNAL")
    if sorted_pos:
        # 25th percentile (보수적)
        q1_idx = max(0, len(sorted_pos) // 4)
        base_position = sorted_pos[q1_idx]
    else:
        base_position = 0.0

    # disagreement 배율 적용
    pos_after_disagree = base_position * _DISAGREE_MULT.get(disagree, 0.5)

    # 고위험 시 추가 감소
    if composite_risk >= 7.5:
        pos_after_disagree *= 0.5
    elif composite_risk >= 6.0:
        pos_after_disagree *= 0.75

    final_position = round(pos_after_disagree, 1)

    # ── 논거 요약 ─────────────────────────────────────────────────────────
    bull_signals = [s for s in signals if s.signal == "BUY"]
    bear_signals = [s for s in signals if s.signal == "SELL"]

    bull_thesis = _dedupe_top(
        [t for s in bull_signals for t in s.thesis], limit=5
    )
    bear_thesis = _dedupe_top(
        [t for s in bear_signals for t in s.opposing_scenarios], limit=5
    )

    # 공통 리스크: opposing_scenarios에서 빈번한 키워드
    all_risks = [t for s in signals for t in s.opposing_scenarios]
    key_risks = _dedupe_top(all_risks, limit=5)

    return InvestmentDecision(
        ticker=ticker,
        final_signal=final_signal,
        consensus_confidence=round(consensus_confidence, 1),
        composite_risk_score=round(composite_risk, 1),
        max_position_pct=final_position,
        weighted_score=round(normalized, 3),
        buy_count=votes["BUY"],
        sell_count=votes["SELL"],
        hold_count=votes["HOLD"],
        no_signal_count=votes["NO_SIGNAL"],
        disagreement_level=disagree,
        bull_thesis=bull_thesis,
        bear_thesis=bear_thesis,
        key_risks=key_risks,
        agent_signals=signals,
    )


def _dedupe_top(items: List[str], limit: int) -> List[str]:
    seen = set()
    result = []
    for item in items:
        key = item[:40].lower()
        if key not in seen:
            seen.add(key)
            result.append(item)
        if len(result) >= limit:
            break
    return result


# ── 종목 브리프 생성 ──────────────────────────────────────────────────────

def _build_stock_brief(ticker: str, company_data: dict, metrics: dict) -> str:
    info = company_data.get("info", {})
    name = metrics.get("company_name", ticker)
    sector = metrics.get("sector", "N/A")
    industry = metrics.get("industry", "N/A")

    lines = [
        f"## {name} ({ticker})",
        f"섹터: {sector} | 산업: {industry}",
        "",
        "### 시장 데이터",
    ]

    def add(label, val, fmt=None):
        if val is not None:
            display = fmt.format(val) if fmt else str(val)
            lines.append(f"- {label}: {display}")

    add("현재가", metrics.get("current_price"), "{:,.0f}원")
    add("시가총액", metrics.get("market_cap_formatted"))
    h52 = metrics.get("price_52w_high")
    l52 = metrics.get("price_52w_low")
    if h52 and l52:
        lines.append(f"- 52주 고/저: {h52:,.0f}원 / {l52:,.0f}원")
    add("1개월 수익률", metrics.get("change_1m"), "{:+.1f}%")
    add("3개월 수익률", metrics.get("change_3m"), "{:+.1f}%")
    add("1년 수익률", metrics.get("change_1y"), "{:+.1f}%")

    lines += ["", "### 밸류에이션"]
    add("PER", metrics.get("pe_ratio"), "{:.1f}x")
    add("선행PER", metrics.get("forward_pe"), "{:.1f}x")
    add("PBR", metrics.get("pb_ratio"), "{:.2f}x")
    add("EV/EBITDA", metrics.get("ev_ebitda"), "{:.1f}x")
    dy = metrics.get("dividend_yield")
    if dy:
        lines.append(f"- 배당수익률: {dy*100:.2f}%")
    add("베타", metrics.get("beta"), "{:.2f}")

    lines += ["", "### 재무 성과"]
    add("연간 매출", metrics.get("revenue_formatted") or metrics.get("ttm_revenue_formatted"))
    add("매출 성장률(YoY)", metrics.get("revenue_growth_yoy"), "{:+.1f}%")
    add("매출총이익률", metrics.get("gross_margin"), "{:.1f}%")
    add("영업이익률", metrics.get("operating_margin"), "{:.1f}%")
    add("순이익률", metrics.get("net_margin"), "{:.1f}%")
    add("FCF", metrics.get("fcf_formatted"))

    lines += ["", "### 재무 건전성"]
    add("부채비율(D/E)", metrics.get("de_ratio"), "{:.2f}")
    add("유동비율", metrics.get("current_ratio"), "{:.2f}")
    add("현금성 자산", metrics.get("cash_formatted"))
    add("임직원 수", metrics.get("employees"), "{:,}명")

    desc = metrics.get("description", "")
    if desc:
        lines += ["", "### 기업 개요", desc]

    return "\n".join(lines)


# ── 하위 호환 alias ────────────────────────────────────────────────────────

class ConversationOrchestrator(InvestmentOrchestrator):
    """
    기존 main.py 호환을 위한 alias.
    run()이 InvestmentDecision을 반환하지만,
    기존 코드가 list[dict]를 기대한다면 .agent_signals를 사용할 것.
    """
    def run(self, ticker, company_data, metrics,
            on_agent_start=None, on_text=None, on_agent_done=None):
        decision = super().run(
            ticker, company_data, metrics,
            on_agent_start, on_text, on_agent_done
        )
        # 기존 html_report 호환 포맷으로 변환
        return _decision_to_legacy(decision)


def _decision_to_legacy(d: InvestmentDecision) -> dict:
    """InvestmentDecision → 기존 html_report가 기대하는 구조."""
    return {
        "decision": d,
        "conversation": [
            {
                "agent_id": s.agent_id,
                "name": s.agent_name,
                "short_name": s.agent_name.split()[0],
                "role": s.agent_role,
                "emoji": s.emoji,
                "color": s.color,
                "accent": s.accent,
                "bg": s.bg,
                "content": s.narrative,
                "signal": s.signal,
                "confidence": s.confidence,
                "risk_score": s.risk_score,
                "time_horizon": s.time_horizon,
                "max_position_pct": s.max_position_pct,
                "thesis": s.thesis,
                "opposing_scenarios": s.opposing_scenarios,
            }
            for s in d.agent_signals
        ],
    }
