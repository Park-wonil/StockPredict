"""execution.stream — 브로커 이벤트 스트림 일관성 레이어.

KIS REST 폴링을 단조 시퀀스 이벤트 스트림으로 변환하고,
중복 제거·순서 보장·gap 복구·상태 권위 모델·실시간 포트폴리오 동기화를 제공한다.

컴포넌트 계층:
  BrokerEventStream          폴링 → BrokerEvent 생성
    └─ ExecutionEventSequencer  시퀀스 보장
        └─ EventOrderingGuard   상태 머신 위반 방어
            ├─ FillEventDeduplicator  중복 제거
            ├─ EventReplayJournal     append-only 원장
            ├─ BrokerEventAuthorityLayer  권위 상태 관리
            └─ RealTimePortfolioSync  ExposureTracker 실시간 동기화

지원 컴포넌트:
  ReconnectGapRecovery   폴링 gap 감지 + backfill
  StreamHealthMonitor    스트림 상태 모니터링
  EventConsistencyAudit  스트림 vs fills 감사
"""
from src.execution.stream.broker_event_stream import BrokerEvent, BrokerEventStream
from src.execution.stream.event_sequencer import ExecutionEventSequencer
from src.execution.stream.fill_deduplicator import FillEventDeduplicator
from src.execution.stream.reconnect_recovery import ReconnectGapRecovery
from src.execution.stream.ordering_guard import EventOrderingGuard
from src.execution.stream.event_journal import EventReplayJournal
from src.execution.stream.authority_layer import BrokerEventAuthorityLayer
from src.execution.stream.portfolio_sync import RealTimePortfolioSync
from src.execution.stream.health_monitor import StreamHealthMonitor, HealthStatus
from src.execution.stream.consistency_audit import EventConsistencyAudit, ConsistencyAuditReport

__all__ = [
    "BrokerEvent",
    "BrokerEventStream",
    "ExecutionEventSequencer",
    "FillEventDeduplicator",
    "ReconnectGapRecovery",
    "EventOrderingGuard",
    "EventReplayJournal",
    "BrokerEventAuthorityLayer",
    "RealTimePortfolioSync",
    "StreamHealthMonitor",
    "HealthStatus",
    "EventConsistencyAudit",
    "ConsistencyAuditReport",
]
