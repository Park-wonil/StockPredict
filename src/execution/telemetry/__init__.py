"""Execution Telemetry package.

최소 사용법:
    from src.execution.telemetry import telemetry
    telemetry.init()   # 앱 시작 시 1회
"""
from src.execution.telemetry.service import telemetry
from src.execution.telemetry.analytics import ExecutionAnalyticsAggregator
from src.execution.telemetry.replay import ExecutionReplayer
from src.execution.telemetry.reconciliation import BrokerReconciliation
from src.execution.telemetry.report import DailyExecutionReportGenerator
from src.execution.telemetry.metrics import start_metrics_server

__all__ = [
    "telemetry",
    "ExecutionAnalyticsAggregator",
    "ExecutionReplayer",
    "BrokerReconciliation",
    "DailyExecutionReportGenerator",
    "start_metrics_server",
]
