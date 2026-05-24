"""일별 체결 리포트 생성 — 텍스트/JSON 양식 지원.

사용법:
    gen = DailyExecutionReportGenerator()
    report = gen.generate("2026-05-24")
    print(report.to_text())
    # 또는 report.to_json()
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import text

from src.execution.telemetry.db import get_engine

_log = logging.getLogger("execution.telemetry.report")


@dataclass
class TickerStats:
    ticker: str
    total_orders: int
    filled_orders: int
    total_qty: int
    total_value_krw: float
    avg_slippage_bps: Optional[float]
    max_slippage_bps: Optional[float]
    avg_latency_ms: Optional[float]
    commission_krw: float
    fill_rate: float


@dataclass
class DailyExecutionReport:
    date_str: str
    generated_at: str
    total_orders: int
    filled_orders: int
    partial_fills: int
    failed_orders: int
    fill_rate: Optional[float]
    total_volume_krw: float
    total_commission_krw: float
    avg_slippage_bps: Optional[float]
    p95_slippage_bps: Optional[float]
    avg_order_to_fill_ms: Optional[float]
    p95_order_to_fill_ms: Optional[float]
    by_ticker: list[TickerStats] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    def to_text(self) -> str:
        lines = [
            f"===== 체결 일별 리포트 {self.date_str} =====",
            f"생성: {self.generated_at}",
            "",
            f"■ 주문 요약",
            f"  총 주문     : {self.total_orders}건",
            f"  체결        : {self.filled_orders}건",
            f"  부분체결    : {self.partial_fills}건",
            f"  실패/거절   : {self.failed_orders}건",
            f"  체결률      : {self.fill_rate * 100:.1f}%" if self.fill_rate is not None else "  체결률      : -",
            "",
            f"■ 체결 통계",
            f"  총 체결금액 : {self.total_volume_krw:,.0f}원",
            f"  총 수수료   : {self.total_commission_krw:,.0f}원",
            (f"  평균 슬리피지: {self.avg_slippage_bps:.2f}bps"
             if self.avg_slippage_bps is not None else "  평균 슬리피지: -"),
            (f"  P95 슬리피지: {self.p95_slippage_bps:.2f}bps"
             if self.p95_slippage_bps is not None else "  P95 슬리피지: -"),
            (f"  평균 체결지연: {self.avg_order_to_fill_ms:.0f}ms"
             if self.avg_order_to_fill_ms is not None else "  평균 체결지연: -"),
            (f"  P95 체결지연: {self.p95_order_to_fill_ms:.0f}ms"
             if self.p95_order_to_fill_ms is not None else "  P95 체결지연: -"),
        ]
        if self.by_ticker:
            lines += ["", "■ 종목별 체결", "  " + "-" * 70]
            lines += [
                "  {:12s} {:>5} {:>8} {:>12} {:>10} {:>10}".format(
                    "종목", "체결", "수량", "거래금액(원)", "슬리피지", "수수료"
                )
            ]
            for t in self.by_ticker:
                slip = f"{t.avg_slippage_bps:.1f}bps" if t.avg_slippage_bps is not None else "-"
                lines.append(
                    "  {:12s} {:>5} {:>8,} {:>12,.0f} {:>10} {:>10,.0f}".format(
                        t.ticker, t.filled_orders, t.total_qty,
                        t.total_value_krw, slip, t.commission_krw,
                    )
                )
        lines.append("=" * 44)
        return "\n".join(lines)


class DailyExecutionReportGenerator:

    def generate(self, date_str: str) -> DailyExecutionReport:
        period_start = f"{date_str}T00:00:00"
        period_end = f"{date_str}T23:59:59"
        engine = get_engine()

        with engine.connect() as conn:
            # 전체 요약
            summary = conn.execute(
                text("""
                    SELECT
                        COUNT(DISTINCT order_id) as total_orders,
                        SUM(CASE WHEN new_status='FILLED' THEN 1 ELSE 0 END) as filled,
                        SUM(CASE WHEN new_status='PARTIALLY_FILLED' THEN 1 ELSE 0 END) as partial,
                        SUM(CASE WHEN new_status IN ('FAILED','DUPLICATE_REJECTED') THEN 1 ELSE 0 END) as failed
                    FROM order_events
                    WHERE event_at BETWEEN :start AND :end
                      AND event_type = 'CREATED'
                      AND is_dry_run = 0
                """),
                {"start": period_start, "end": period_end},
            ).fetchone()

            # fills 통계
            fill_stats = conn.execute(
                text("""
                    SELECT
                        SUM(fill_value_krw) as total_value,
                        SUM(commission_krw) as total_commission,
                        AVG(slippage_bps) as avg_slip,
                        MAX(slippage_bps) as max_slip
                    FROM fills
                    WHERE filled_at BETWEEN :start AND :end
                      AND is_dry_run = 0
                """),
                {"start": period_start, "end": period_end},
            ).fetchone()

            # 레이턴시 (order_events의 order_to_fill_ms)
            lat_rows = conn.execute(
                text("""
                    SELECT order_to_fill_ms FROM order_events
                    WHERE event_at BETWEEN :start AND :end
                      AND event_type = 'FILLED'
                      AND order_to_fill_ms IS NOT NULL
                      AND is_dry_run = 0
                """),
                {"start": period_start, "end": period_end},
            ).fetchall()

            # 슬리피지 P95
            slip_rows = conn.execute(
                text("""
                    SELECT slippage_bps FROM fills
                    WHERE filled_at BETWEEN :start AND :end
                      AND slippage_bps IS NOT NULL
                      AND is_dry_run = 0
                    ORDER BY slippage_bps
                """),
                {"start": period_start, "end": period_end},
            ).fetchall()

            # 종목별
            ticker_rows = conn.execute(
                text("""
                    SELECT
                        f.ticker,
                        COUNT(*) as fill_count,
                        SUM(f.fill_qty) as total_qty,
                        SUM(f.fill_value_krw) as total_value,
                        AVG(f.slippage_bps) as avg_slip,
                        MAX(f.slippage_bps) as max_slip,
                        SUM(f.commission_krw) as commission
                    FROM fills f
                    WHERE f.filled_at BETWEEN :start AND :end
                      AND f.is_dry_run = 0
                    GROUP BY f.ticker
                    ORDER BY SUM(f.fill_value_krw) DESC
                """),
                {"start": period_start, "end": period_end},
            ).fetchall()

        total = summary[0] or 0
        filled = summary[1] or 0
        partial = summary[2] or 0
        failed_cnt = summary[3] or 0

        lat_vals = [r[0] for r in lat_rows if r[0] is not None]
        slip_vals = [r[0] for r in slip_rows if r[0] is not None]

        by_ticker = [
            TickerStats(
                ticker=r[0],
                total_orders=r[1],
                filled_orders=r[1],
                total_qty=r[2] or 0,
                total_value_krw=r[3] or 0.0,
                avg_slippage_bps=round(r[4], 2) if r[4] is not None else None,
                max_slippage_bps=round(r[5], 2) if r[5] is not None else None,
                avg_latency_ms=None,
                commission_krw=r[6] or 0.0,
                fill_rate=1.0,
            )
            for r in ticker_rows
        ]

        return DailyExecutionReport(
            date_str=date_str,
            generated_at=datetime.now(timezone.utc).isoformat(),
            total_orders=total,
            filled_orders=filled,
            partial_fills=partial,
            failed_orders=failed_cnt,
            fill_rate=filled / total if total > 0 else None,
            total_volume_krw=fill_stats[0] or 0.0,
            total_commission_krw=fill_stats[1] or 0.0,
            avg_slippage_bps=round(fill_stats[2], 2) if fill_stats[2] is not None else None,
            p95_slippage_bps=_p95(slip_vals),
            avg_order_to_fill_ms=_mean(lat_vals),
            p95_order_to_fill_ms=_p95(lat_vals),
            by_ticker=by_ticker,
        )

    def save_text(self, date_str: str, path: str | None = None) -> str:
        report = self.generate(date_str)
        text_content = report.to_text()
        if path is None:
            from pathlib import Path
            log_dir = Path("logs")
            log_dir.mkdir(exist_ok=True)
            path = str(log_dir / f"exec_report_{date_str}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text_content)
        _log.info("[REPORT] saved to %s", path)
        return path


def _mean(lst: list) -> Optional[float]:
    return round(sum(lst) / len(lst), 2) if lst else None


def _p95(lst: list) -> Optional[float]:
    if not lst:
        return None
    s = sorted(lst)
    idx = int(len(s) * 0.95)
    return round(s[min(idx, len(s) - 1)], 2)
