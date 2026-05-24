"""Prometheus metrics for execution policy engine.

prometheus_client 미설치 시 no-op 구현으로 폴백.
"""
from __future__ import annotations

import logging

_log = logging.getLogger("execution.policy.metrics")

try:
    from prometheus_client import Counter, Gauge, Histogram

    _TOXICITY_SCORE = Gauge(
        "exec_policy_toxicity_score",
        "Current execution toxicity aggregate score (0-100)",
        ["ticker"],
    )
    _BLOCKED_ORDERS = Counter(
        "exec_policy_blocked_orders_total",
        "Number of orders blocked by execution policy",
        ["ticker", "reason", "policy_mode"],
    )
    _WARNED_ORDERS = Counter(
        "exec_policy_warned_orders_total",
        "Number of orders with execution warnings",
        ["ticker", "reason"],
    )
    _SHADOW_BLOCKED = Counter(
        "exec_policy_shadow_blocked_total",
        "Orders that would have been blocked in shadow mode",
        ["ticker"],
    )
    _REGIME_TRANSITIONS = Counter(
        "exec_policy_regime_transitions_total",
        "Number of regime transitions",
        ["from_regime", "to_regime", "ticker"],
    )
    _SPREAD_ALERTS = Counter(
        "exec_policy_spread_alerts_total",
        "Spread threshold breaches",
        ["ticker", "level"],  # level: WARN / BLOCK
    )
    _TOXICITY_EVENTS = Counter(
        "exec_policy_toxicity_events_total",
        "Toxicity detection events",
        ["ticker", "severity"],
    )
    _TICKER_SCORE = Gauge(
        "exec_policy_ticker_score",
        "Execution quality score per ticker (0-100)",
        ["ticker"],
    )
    _PARTIAL_FILL_TIMEOUTS = Counter(
        "exec_policy_partial_fill_timeouts_total",
        "Number of partial fill timeout events",
        ["ticker"],
    )
    _POLICY_DECISION_LATENCY = Histogram(
        "exec_policy_decision_latency_seconds",
        "Time taken to evaluate a policy decision",
        buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5],
    )

    _PROMETHEUS_AVAILABLE = True
    _log.info("[METRICS] prometheus_client loaded")

except ImportError:
    _PROMETHEUS_AVAILABLE = False
    _log.debug("[METRICS] prometheus_client not installed — using no-op metrics")

    class _Noop:
        def labels(self, **_): return self
        def inc(self, *_, **__): pass
        def set(self, *_, **__): pass
        def observe(self, *_, **__): pass
        def time(self): return _NoopCtx()

    class _NoopCtx:
        def __enter__(self): return self
        def __exit__(self, *_): pass

    _noop = _Noop()
    _TOXICITY_SCORE     = _noop
    _BLOCKED_ORDERS     = _noop
    _WARNED_ORDERS      = _noop
    _SHADOW_BLOCKED     = _noop
    _REGIME_TRANSITIONS = _noop
    _SPREAD_ALERTS      = _noop
    _TOXICITY_EVENTS    = _noop
    _TICKER_SCORE       = _noop
    _PARTIAL_FILL_TIMEOUTS = _noop
    _POLICY_DECISION_LATENCY = _noop


# ── 공개 헬퍼 ─────────────────────────────────────────────────────────────────

def record_toxicity(ticker: str, score: float, severity: str) -> None:
    _TOXICITY_SCORE.labels(ticker=ticker).set(score)
    _TOXICITY_EVENTS.labels(ticker=ticker, severity=severity).inc()


def record_blocked(ticker: str, reason: str, policy_mode: str) -> None:
    _BLOCKED_ORDERS.labels(ticker=ticker, reason=reason, policy_mode=policy_mode).inc()


def record_warned(ticker: str, reason: str) -> None:
    _WARNED_ORDERS.labels(ticker=ticker, reason=reason).inc()


def record_shadow_blocked(ticker: str) -> None:
    _SHADOW_BLOCKED.labels(ticker=ticker).inc()


def record_regime_transition(from_regime: str, to_regime: str, ticker: str) -> None:
    _REGIME_TRANSITIONS.labels(
        from_regime=from_regime, to_regime=to_regime, ticker=ticker
    ).inc()


def record_spread_alert(ticker: str, level: str) -> None:
    _SPREAD_ALERTS.labels(ticker=ticker, level=level).inc()


def record_ticker_score(ticker: str, score: float) -> None:
    _TICKER_SCORE.labels(ticker=ticker).set(score)


def record_partial_fill_timeout(ticker: str) -> None:
    _PARTIAL_FILL_TIMEOUTS.labels(ticker=ticker).inc()


def policy_decision_timer():
    """with 문으로 사용: `with policy_decision_timer(): ...`"""
    return _POLICY_DECISION_LATENCY.time()
