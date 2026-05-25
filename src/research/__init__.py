"""research — Research ↔ Production parity 레이어.

실측 execution truth를 research stack에 직접 연결한다.

컴포넌트:
  RealizedSlippageModel          fills → ticker/regime별 슬리피지 분포 calibration
  PartialFillSimulator           확률론적 부분체결 시뮬레이션
  ToxicityAwareExecutionSimulator VI/유동성 붕괴 환경 체결 열화 시뮬레이션
  EventTimingReplayEngine        broker_event_journal 타이밍 재현
  ExecutionCalibratedBacktester  실측 보정 백테스터 (위 모델 통합)
  ReplayDrivenSimulator          journal replay 기반 결정론적 시뮬레이션
  RegimeParityValidator          live/backtest regime 불일치 감지
  ExecutionCostCalibration       실측 비용 커브 동적 구축
  LiveVsBacktestDriftMonitor     실전 vs 시뮬레이션 drift 추적
  ResearchTruthAudit             백테스트 낙관론 자동 감지
"""
from src.research.realized_slippage_model import RealizedSlippageModel, SlippageCurve
from src.research.partial_fill_simulator import PartialFillSimulator, PartialFillResult
from src.research.toxicity_aware_execution_simulator import (
    ToxicityAwareExecutionSimulator, ToxicitySimResult,
)
from src.research.event_timing_replay_engine import (
    EventTimingReplayEngine, TimingReplayResult,
)
from src.research.execution_calibrated_backtester import (
    ExecutionCalibratedBacktester, CalibratedBacktestResult, CalibrationStats,
)
from src.research.replay_driven_simulator import ReplayDrivenSimulator, ReplaySimResult
from src.research.regime_parity_validator import RegimeParityValidator, RegimeParityReport
from src.research.execution_cost_calibration import ExecutionCostCalibration
from src.research.live_vs_backtest_drift_monitor import (
    LiveVsBacktestDriftMonitor, DriftReport,
)
from src.research.research_truth_audit import ResearchTruthAudit, TruthAuditReport

__all__ = [
    "RealizedSlippageModel",
    "SlippageCurve",
    "PartialFillSimulator",
    "PartialFillResult",
    "ToxicityAwareExecutionSimulator",
    "ToxicitySimResult",
    "EventTimingReplayEngine",
    "TimingReplayResult",
    "ExecutionCalibratedBacktester",
    "CalibratedBacktestResult",
    "CalibrationStats",
    "ReplayDrivenSimulator",
    "ReplaySimResult",
    "RegimeParityValidator",
    "RegimeParityReport",
    "ExecutionCostCalibration",
    "LiveVsBacktestDriftMonitor",
    "DriftReport",
    "ResearchTruthAudit",
    "TruthAuditReport",
]
