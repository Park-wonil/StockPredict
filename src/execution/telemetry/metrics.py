"""Prometheus metrics — prometheus_client가 없으면 no-op으로 폴백."""
from __future__ import annotations

import logging

_log = logging.getLogger("execution.telemetry.metrics")

try:
    from prometheus_client import Counter, Gauge, Histogram, start_http_server
    _ENABLED = True
except ImportError:
    _ENABLED = False
    _log.info("prometheus_client not installed — metrics disabled (pip install prometheus_client)")

# ── 메트릭 정의 ────────────────────────────────────────────────────────────────

if _ENABLED:
    ORDERS_TOTAL = Counter(
        "trading_orders_total",
        "Total orders submitted",
        ["ticker", "side", "strategy", "status"],
    )
    FILLS_TOTAL = Counter(
        "trading_fills_total",
        "Total fill events recorded",
        ["ticker", "side", "strategy"],
    )
    FILL_VALUE_KRW = Counter(
        "trading_fill_value_krw_total",
        "Cumulative fill value in KRW",
        ["ticker", "side"],
    )
    SLIPPAGE_BPS = Histogram(
        "trading_slippage_bps",
        "Slippage in basis points per fill",
        ["ticker", "side"],
        buckets=[-50, -20, -10, -5, 0, 5, 10, 20, 50, 100, 200],
    )
    ORDER_TO_FILL_MS = Histogram(
        "trading_order_to_fill_ms",
        "Order creation to first fill latency in milliseconds",
        ["ticker", "side"],
        buckets=[100, 250, 500, 1000, 2000, 5000, 10000, 30000],
    )
    SPREAD_BPS = Histogram(
        "trading_spread_bps",
        "Bid-ask spread in basis points at order time",
        ["ticker"],
        buckets=[5, 10, 20, 50, 100, 200, 500],
    )
    COMMISSION_KRW = Counter(
        "trading_commission_krw_total",
        "Cumulative commission paid in KRW",
        ["ticker"],
    )
    PARTIAL_FILL_RATIO = Gauge(
        "trading_partial_fill_ratio",
        "Ratio of partially filled orders (rolling)",
        ["strategy"],
    )
    OPEN_ORDERS = Gauge(
        "trading_open_orders",
        "Currently open/in-flight orders",
        ["ticker"],
    )


# ── no-op 폴백 ─────────────────────────────────────────────────────────────────

class _Noop:
    def labels(self, **_) -> "_Noop":
        return self
    def inc(self, *_, **__) -> None: ...
    def observe(self, *_, **__) -> None: ...
    def set(self, *_, **__) -> None: ...


def _metric(name: str):
    if _ENABLED:
        return globals().get(name, _Noop())
    return _Noop()


# ── 편의 함수 ──────────────────────────────────────────────────────────────────

def record_order(ticker: str, side: str, strategy: str, status: str) -> None:
    _metric("ORDERS_TOTAL").labels(
        ticker=ticker, side=side, strategy=strategy, status=status
    ).inc()


def record_fill(
    ticker: str,
    side: str,
    strategy: str,
    fill_value_krw: float,
    slippage_bps: float | None,
    order_to_fill_ms: float | None,
    commission_krw: float,
) -> None:
    _metric("FILLS_TOTAL").labels(ticker=ticker, side=side, strategy=strategy).inc()
    _metric("FILL_VALUE_KRW").labels(ticker=ticker, side=side).inc(fill_value_krw)
    _metric("COMMISSION_KRW").labels(ticker=ticker).inc(commission_krw)
    if slippage_bps is not None:
        _metric("SLIPPAGE_BPS").labels(ticker=ticker, side=side).observe(slippage_bps)
    if order_to_fill_ms is not None:
        _metric("ORDER_TO_FILL_MS").labels(ticker=ticker, side=side).observe(order_to_fill_ms)


def record_spread(ticker: str, spread_bps: float | None) -> None:
    if spread_bps is not None:
        _metric("SPREAD_BPS").labels(ticker=ticker).observe(spread_bps)


def set_open_orders(ticker: str, count: int) -> None:
    _metric("OPEN_ORDERS").labels(ticker=ticker).set(count)


def start_metrics_server(port: int = 9100) -> None:
    if not _ENABLED:
        return
    try:
        start_http_server(port)
        _log.info("Prometheus metrics server started on :%d", port)
    except OSError as e:
        _log.warning("Prometheus metrics server failed to start: %s", e)
