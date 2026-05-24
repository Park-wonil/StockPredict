"""체결 분석 집계 — daily/hourly 배치 job.

APScheduler 또는 직접 호출 모두 지원.
  aggregator = ExecutionAnalyticsAggregator()
  aggregator.run_daily("2026-05-24")
"""
from __future__ import annotations

import logging
import statistics
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Generator, Optional

from sqlalchemy import text

from src.execution.telemetry.db import SessionLocal, get_engine
from src.execution.telemetry.models import ExecutionAnalytic

_log = logging.getLogger("execution.telemetry.analytics")

_KST_OFFSET = timedelta(hours=9)


class ExecutionAnalyticsAggregator:

    def run_daily(self, date_str: Optional[str] = None) -> int:
        """지정 날짜(KST YYYY-MM-DD)의 집계 실행. 반환값: upsert된 row 수."""
        if date_str is None:
            date_str = (datetime.now(timezone.utc) + _KST_OFFSET).strftime("%Y-%m-%d")
        period_start = f"{date_str}T00:00:00"
        period_end = f"{date_str}T23:59:59"
        count = 0
        count += self._aggregate_period("daily", period_start, period_end, date_str)
        _log.info("[ANALYTICS] daily %s: %d rows upserted", date_str, count)
        return count

    def run_hourly(self, hour_str: Optional[str] = None) -> int:
        """지정 시간(KST YYYY-MM-DDTHH)의 집계 실행."""
        if hour_str is None:
            now_kst = datetime.now(timezone.utc) + _KST_OFFSET
            hour_str = now_kst.strftime("%Y-%m-%dT%H")
        period_start = f"{hour_str}:00:00"
        period_end = f"{hour_str}:59:59"
        count = self._aggregate_period("hourly", period_start, period_end, hour_str)
        _log.info("[ANALYTICS] hourly %s: %d rows upserted", hour_str, count)
        return count

    def _aggregate_period(
        self,
        period_type: str,
        period_start: str,
        period_end: str,
        label: str,
    ) -> int:
        engine = get_engine()
        # ── fills 데이터 로드 ──────────────────────────────────────────────
        with engine.connect() as conn:
            fills_rows = conn.execute(
                text("""
                    SELECT ticker, strategy_id, side,
                           fill_qty, fill_value_krw, fill_price,
                           slippage_bps, commission_krw
                    FROM fills
                    WHERE filled_at >= :start AND filled_at <= :end
                      AND is_dry_run = 0
                """),
                {"start": period_start, "end": period_end},
            ).fetchall()

            events_rows = conn.execute(
                text("""
                    SELECT ticker, strategy_id, event_type, new_status,
                           order_to_fill_ms
                    FROM order_events
                    WHERE event_at >= :start AND event_at <= :end
                      AND is_dry_run = 0
                      AND event_type IN ('CREATED','FILLED','PARTIALLY_FILLED','CANCELLED','FAILED','DUPLICATE_REJECTED')
                """),
                {"start": period_start, "end": period_end},
            ).fetchall()

        # ── 집계 ───────────────────────────────────────────────────────────
        fills_by_key: dict[tuple, list] = {}
        for r in fills_rows:
            key = (r[0] or "__all__", r[1] or "__all__")
            fills_by_key.setdefault(key, []).append(r)

        # CREATED 이벤트 기준 주문 수
        orders_by_key: dict[tuple, dict] = {}
        for r in events_rows:
            key = (r[0] or "__all__", r[1] or "__all__")
            d = orders_by_key.setdefault(key, {
                "total": 0, "filled": 0, "partial": 0,
                "cancelled": 0, "failed": 0, "otf_ms": [],
            })
            et = r[2]
            if et == "CREATED":
                d["total"] += 1
            elif et == "FILLED":
                d["filled"] += 1
                if r[4] is not None:
                    d["otf_ms"].append(float(r[4]))
            elif et == "PARTIALLY_FILLED":
                d["partial"] += 1
            elif et == "CANCELLED":
                d["cancelled"] += 1
            elif et in ("FAILED", "DUPLICATE_REJECTED"):
                d["failed"] += 1

        all_keys = set(fills_by_key) | set(orders_by_key)
        now_iso = datetime.now(timezone.utc).isoformat()
        upsert_count = 0

        for key in all_keys:
            ticker, strategy = key
            fills = fills_by_key.get(key, [])
            orders = orders_by_key.get(key, {})

            total_qty = sum(r[3] for r in fills)
            total_value = sum(r[4] for r in fills)
            slippages = [r[6] for r in fills if r[6] is not None]
            commissions = sum(r[7] for r in fills if r[7] is not None)
            otf_ms = orders.get("otf_ms", [])
            fill_prices = [r[5] for r in fills if r[5]]

            row = ExecutionAnalytic(
                period_type=period_type,
                period_start=period_start,
                ticker=None if ticker == "__all__" else ticker,
                strategy_id=None if strategy == "__all__" else strategy,
                total_orders=orders.get("total", 0),
                filled_orders=orders.get("filled", 0),
                partial_fills=orders.get("partial", 0),
                cancelled_orders=orders.get("cancelled", 0),
                failed_orders=orders.get("failed", 0),
                fill_rate=(
                    orders["filled"] / orders["total"]
                    if orders.get("total", 0) > 0 else None
                ),
                total_fill_qty=total_qty,
                total_fill_value=total_value,
                avg_fill_price=(
                    total_value / total_qty if total_qty > 0 else None
                ),
                avg_slippage_bps=_mean(slippages),
                max_slippage_bps=max(slippages) if slippages else None,
                p95_slippage_bps=_p95(slippages),
                avg_order_to_fill_ms=_mean(otf_ms),
                p95_order_to_fill_ms=_p95(otf_ms),
                avg_spread_bps=None,  # spread_snapshots join은 별도 쿼리로 확장 가능
                commission_total=commissions,
                computed_at=now_iso,
            )
            self._upsert(row)
            upsert_count += 1

        return upsert_count

    def _upsert(self, row: ExecutionAnalytic) -> None:
        with _session() as sess:
            existing = sess.execute(
                text("""
                    SELECT id FROM execution_analytics
                    WHERE period_type=:pt AND period_start=:ps
                      AND ticker IS :tk AND strategy_id IS :sid
                """),
                {
                    "pt": row.period_type,
                    "ps": row.period_start,
                    "tk": row.ticker,
                    "sid": row.strategy_id,
                },
            ).fetchone()

            if existing:
                sess.execute(
                    text("""
                        UPDATE execution_analytics SET
                            total_orders=:total_orders,
                            filled_orders=:filled_orders,
                            partial_fills=:partial_fills,
                            cancelled_orders=:cancelled_orders,
                            failed_orders=:failed_orders,
                            fill_rate=:fill_rate,
                            total_fill_qty=:total_fill_qty,
                            total_fill_value=:total_fill_value,
                            avg_fill_price=:avg_fill_price,
                            avg_slippage_bps=:avg_slippage_bps,
                            max_slippage_bps=:max_slippage_bps,
                            p95_slippage_bps=:p95_slippage_bps,
                            avg_order_to_fill_ms=:avg_order_to_fill_ms,
                            p95_order_to_fill_ms=:p95_order_to_fill_ms,
                            commission_total=:commission_total,
                            computed_at=:computed_at
                        WHERE id=:id
                    """),
                    {
                        "total_orders": row.total_orders,
                        "filled_orders": row.filled_orders,
                        "partial_fills": row.partial_fills,
                        "cancelled_orders": row.cancelled_orders,
                        "failed_orders": row.failed_orders,
                        "fill_rate": row.fill_rate,
                        "total_fill_qty": row.total_fill_qty,
                        "total_fill_value": row.total_fill_value,
                        "avg_fill_price": row.avg_fill_price,
                        "avg_slippage_bps": row.avg_slippage_bps,
                        "max_slippage_bps": row.max_slippage_bps,
                        "p95_slippage_bps": row.p95_slippage_bps,
                        "avg_order_to_fill_ms": row.avg_order_to_fill_ms,
                        "p95_order_to_fill_ms": row.p95_order_to_fill_ms,
                        "commission_total": row.commission_total,
                        "computed_at": row.computed_at,
                        "id": existing[0],
                    },
                )
            else:
                sess.add(row)


@contextmanager
def _session() -> Generator:
    sess = SessionLocal()
    try:
        yield sess
        sess.commit()
    except Exception:
        sess.rollback()
        raise
    finally:
        sess.close()


def _mean(lst: list) -> Optional[float]:
    return round(statistics.mean(lst), 4) if lst else None


def _p95(lst: list) -> Optional[float]:
    if not lst:
        return None
    s = sorted(lst)
    idx = int(len(s) * 0.95)
    return round(s[min(idx, len(s) - 1)], 4)
