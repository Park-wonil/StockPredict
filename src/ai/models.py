"""
AI 에이전트 신호 및 투자 의사결정 데이터 모델.

각 에이전트는 AgentSignal을 독립적으로 생성한다.
최종 InvestmentDecision은 알고리즘으로 합산한다 — 단순 다수결 금지.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Literal, Optional


Signal = Literal["BUY", "SELL", "HOLD", "NO_SIGNAL"]
TimeHorizon = Literal["SHORT", "MEDIUM", "LONG"]
DisagreementLevel = Literal["NONE", "LOW", "MEDIUM", "HIGH", "EXTREME"]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


@dataclass
class AgentSignal:
    """단일 에이전트가 생성한 구조화 투자 신호."""

    agent_id: str
    agent_name: str
    agent_role: str
    emoji: str

    # ── 핵심 판단 ──────────────────────────────────────────────────────────
    signal: Signal                 # BUY / SELL / HOLD / NO_SIGNAL
    confidence: float              # 0-100 (%)
    risk_score: float              # 0-10 (10 = 최고 리스크)
    time_horizon: TimeHorizon      # SHORT(<1m) / MEDIUM(1-12m) / LONG(>12m)
    max_position_pct: float        # 제안 최대 비중 (0-100%)

    # ── 근거 ───────────────────────────────────────────────────────────────
    thesis: List[str] = field(default_factory=list)               # 핵심 투자 근거
    opposing_scenarios: List[str] = field(default_factory=list)   # 이 판단이 틀릴 조건
    uncertainty_factors: List[str] = field(default_factory=list)  # 모르는 것

    # ── 서사 ───────────────────────────────────────────────────────────────
    narrative: str = ""            # 상세 분석 텍스트 (HTML 보고서용)

    # ── 메타 ───────────────────────────────────────────────────────────────
    color: str = "#1a365d"
    accent: str = "#2b6cb0"
    bg: str = "#ebf8ff"
    parse_failed: bool = False     # 구조화 파싱 실패 여부

    @property
    def risk_level(self) -> RiskLevel:
        if self.risk_score >= 8:
            return "CRITICAL"
        if self.risk_score >= 6:
            return "HIGH"
        if self.risk_score >= 4:
            return "MEDIUM"
        return "LOW"

    @property
    def signal_score(self) -> float:
        """BUY=+1, HOLD=0, SELL=-1, NO_SIGNAL=0 (확신도 가중)."""
        raw = {"BUY": 1.0, "SELL": -1.0, "HOLD": 0.0, "NO_SIGNAL": 0.0}.get(self.signal, 0.0)
        return raw * (self.confidence / 100)


@dataclass
class InvestmentDecision:
    """
    6인 에이전트 분석을 종합한 최종 투자 의사결정.

    알고리즘 합산 로직:
      - 에이전트별 가중치 × 신호 점수 × 확신도
      - disagreement level에 따라 포지션 크기 하향 조정
      - 리스크 점수가 임계값 초과 시 추가 하향 조정
      - EXTREME disagreement → NO_SIGNAL 강제
    """

    ticker: str
    generated_at: datetime = field(default_factory=datetime.now)

    # ── 최종 신호 ──────────────────────────────────────────────────────────
    final_signal: Signal = "NO_SIGNAL"
    consensus_confidence: float = 0.0     # 0-100
    composite_risk_score: float = 5.0     # 0-10
    max_position_pct: float = 0.0         # 실제 집행 가능 최대 비중
    weighted_score: float = 0.0           # -1.0 ~ +1.0 (내부 점수)

    # ── 표결 집계 ──────────────────────────────────────────────────────────
    buy_count: int = 0
    sell_count: int = 0
    hold_count: int = 0
    no_signal_count: int = 0
    disagreement_level: DisagreementLevel = "EXTREME"

    # ── 핵심 논거 요약 ────────────────────────────────────────────────────
    bull_thesis: List[str] = field(default_factory=list)   # 상승 근거 (BUY 에이전트)
    bear_thesis: List[str] = field(default_factory=list)   # 하락 근거 (SELL 에이전트)
    key_risks: List[str] = field(default_factory=list)     # 공통 리스크

    # ── 에이전트 신호 ─────────────────────────────────────────────────────
    agent_signals: List[AgentSignal] = field(default_factory=list)

    @property
    def risk_level(self) -> RiskLevel:
        if self.composite_risk_score >= 8:
            return "CRITICAL"
        if self.composite_risk_score >= 6:
            return "HIGH"
        if self.composite_risk_score >= 4:
            return "MEDIUM"
        return "LOW"

    @property
    def is_actionable(self) -> bool:
        return (
            self.final_signal in ("BUY", "SELL")
            and self.consensus_confidence >= 40
            and self.composite_risk_score < 8
            and self.disagreement_level not in ("HIGH", "EXTREME")
            and self.max_position_pct > 0
        )
