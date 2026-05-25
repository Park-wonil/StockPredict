"""governance — Institutional Research Governance 레이어.

과최적화·leakage·p-hacking·regime 불안정성을 제거하고
재현 가능한 연구를 강제한다.

컴포넌트:
  ResearchGovernanceEngine    실험 등록·상태 관리·감사 추적
  LeakageAudit                lookahead/survivorship/feature leakage 감지
  WalkForwardValidator        leakage-safe rolling/expanding/regime-aware WF
  ParameterStabilityAnalyzer  파라미터 과최적화·불안정성 정량화
  FactorDecayMonitor          IC/Sharpe 감쇠, crowding 감지
  MultipleTestingControl      Bonferroni/BH FDR, p-hacking 감지
  RegimeRobustnessValidator   bull/bear/sideways/vol/liquidity/toxicity 강건성
  OutOfSampleTracker          holdout 봉인·단일 평가 강제
  ResearchLineageTracker      dataset·param·code hash lineage
  AlphaApprovalGate           production 승인 최종 관문
"""
from src.governance.research_governance_engine import (
    ResearchGovernanceEngine, ExperimentRecord, AuditEntry,
)
from src.governance.leakage_audit import LeakageAudit, LeakageFinding
from src.governance.walk_forward_validator import (
    WalkForwardValidator, WalkForwardResult, WFFoldResult, WFSplit,
)
from src.governance.parameter_stability_analyzer import (
    ParameterStabilityAnalyzer,
    NeighborSensitivityResult, NeighborPoint,
    OverfitReport, RegimeStabilityResult, ParameterDriftResult,
)
from src.governance.factor_decay_monitor import (
    FactorDecayMonitor, ICDecayCurve, ICDecayPoint,
    SharpDecayPoint, CrowdingAlert, LiveDecayReport,
)
from src.governance.multiple_testing_control import (
    MultipleTestingControl, CorrectedPValue, FamilyGroup, PHackingReport,
)
from src.governance.regime_robustness_validator import (
    RegimeRobustnessValidator, RobustnessReport, RegimeMetrics,
)
from src.governance.out_of_sample_tracker import (
    OutOfSampleTracker, HoldoutRecord, OOSEvaluation,
)
from src.governance.research_lineage_tracker import (
    ResearchLineageTracker, LineageRecord, LineageChain,
)
from src.governance.alpha_approval_gate import (
    AlphaApprovalGate, ApprovalGateReport, GateCheckResult,
)

__all__ = [
    "ResearchGovernanceEngine", "ExperimentRecord", "AuditEntry",
    "LeakageAudit", "LeakageFinding",
    "WalkForwardValidator", "WalkForwardResult", "WFFoldResult", "WFSplit",
    "ParameterStabilityAnalyzer",
    "NeighborSensitivityResult", "NeighborPoint",
    "OverfitReport", "RegimeStabilityResult", "ParameterDriftResult",
    "FactorDecayMonitor", "ICDecayCurve", "ICDecayPoint",
    "SharpDecayPoint", "CrowdingAlert", "LiveDecayReport",
    "MultipleTestingControl", "CorrectedPValue", "FamilyGroup", "PHackingReport",
    "RegimeRobustnessValidator", "RobustnessReport", "RegimeMetrics",
    "OutOfSampleTracker", "HoldoutRecord", "OOSEvaluation",
    "ResearchLineageTracker", "LineageRecord", "LineageChain",
    "AlphaApprovalGate", "ApprovalGateReport", "GateCheckResult",
]
