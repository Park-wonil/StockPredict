"""ai/ — 멀티 에이전트 분석, 프롬프트, 합의 시스템, confidence scoring."""
from pathlib import Path

_bot_ai = Path(__file__).resolve().parents[2] / "trading_bot" / "src" / "ai"
if _bot_ai.exists():
    __path__.append(str(_bot_ai))

try:
    from .governance import CommitteeRole, ModelRiskControl, committee_roles, model_risk_controls
    from .local_committee import LocalCommitteeDecision, LocalCommitteeSignal, LocalInvestmentCommittee
    from .costs import AICostPlan, build_cost_plan, should_allow_ai_call
except ImportError:
    CommitteeRole = None
    ModelRiskControl = None
    committee_roles = []
    model_risk_controls = []
    LocalCommitteeDecision = None
    LocalCommitteeSignal = None
    LocalInvestmentCommittee = None
    AICostPlan = None
    build_cost_plan = None
    should_allow_ai_call = None

__all__ = [
    "CommitteeRole",
    "LocalCommitteeDecision",
    "LocalCommitteeSignal",
    "LocalInvestmentCommittee",
    "ModelRiskControl",
    "AICostPlan",
    "build_cost_plan",
    "committee_roles",
    "model_risk_controls",
    "should_allow_ai_call",
]
