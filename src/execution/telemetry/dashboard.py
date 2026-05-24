"""체결 텔레메트리 대시보드 API — 기존 web_app.py에 Blueprint로 등록.

등록:
    from src.execution.telemetry.dashboard import telemetry_bp
    app.register_blueprint(telemetry_bp, url_prefix="/exec")
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from typing import Any

from flask import Blueprint, jsonify, request

from src.execution.telemetry.db import get_engine
from sqlalchemy import text

_log = logging.getLogger("execution.telemetry.dashboard")
_KST = timedelta(hours=9)

telemetry_bp = Blueprint("execution_telemetry", __name__)


def _today_kst() -> str:
    return (datetime.now(timezone.utc) + _KST).strftime("%Y-%m-%d")


def _query(sql: str, params: dict) -> list[dict[str, Any]]:
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return [dict(r._mapping) for r in rows]


# ── 엔드포인트 ─────────────────────────────────────────────────────────────────

@telemetry_bp.route("/fills")
def get_fills():
    """최근 체결 목록. ?date=YYYY-MM-DD&ticker=&limit=50"""
    date = request.args.get("date", _today_kst())
    ticker = request.args.get("ticker")
    limit = min(int(request.args.get("limit", 50)), 500)

    conds = ["filled_at LIKE :date_prefix", "is_dry_run = 0"]
    params: dict = {"date_prefix": f"{date}%", "limit": limit}
    if ticker:
        conds.append("ticker = :ticker")
        params["ticker"] = ticker

    where = " AND ".join(conds)
    rows = _query(
        f"SELECT * FROM fills WHERE {where} ORDER BY filled_at DESC LIMIT :limit",
        params,
    )
    return jsonify({"date": date, "count": len(rows), "fills": rows})


@telemetry_bp.route("/order-events")
def get_order_events():
    """주문 이벤트 로그. ?order_id= 또는 ?date=&limit="""
    order_id = request.args.get("order_id")
    date = request.args.get("date", _today_kst())
    limit = min(int(request.args.get("limit", 100)), 1000)

    if order_id:
        rows = _query(
            "SELECT * FROM order_events WHERE order_id=:oid ORDER BY id ASC",
            {"oid": order_id},
        )
    else:
        rows = _query(
            """SELECT * FROM order_events
               WHERE event_at LIKE :date_prefix AND is_dry_run=0
               ORDER BY id DESC LIMIT :limit""",
            {"date_prefix": f"{date}%", "limit": limit},
        )
    return jsonify({"count": len(rows), "events": rows})


@telemetry_bp.route("/slippage-summary")
def slippage_summary():
    """슬리피지 요약. ?date=&ticker="""
    date = request.args.get("date", _today_kst())
    ticker = request.args.get("ticker")

    conds = ["filled_at LIKE :date_prefix", "slippage_bps IS NOT NULL", "is_dry_run=0"]
    params: dict = {"date_prefix": f"{date}%"}
    if ticker:
        conds.append("ticker=:ticker")
        params["ticker"] = ticker
    where = " AND ".join(conds)

    rows = _query(
        f"""SELECT
                ticker, side,
                COUNT(*) as count,
                AVG(slippage_bps) as avg_bps,
                MAX(slippage_bps) as max_bps,
                MIN(slippage_bps) as min_bps,
                SUM(slippage_krw) as total_krw
            FROM fills WHERE {where}
            GROUP BY ticker, side
            ORDER BY AVG(slippage_bps) DESC""",
        params,
    )
    return jsonify({"date": date, "slippage": rows})


@telemetry_bp.route("/latency-summary")
def latency_summary():
    """체결 레이턴시 요약. ?date="""
    date = request.args.get("date", _today_kst())
    rows = _query(
        """SELECT
               ticker, side,
               COUNT(*) as count,
               AVG(order_to_fill_ms) as avg_ms,
               MAX(order_to_fill_ms) as max_ms,
               MIN(order_to_fill_ms) as min_ms
           FROM order_events
           WHERE event_at LIKE :date_prefix
             AND event_type='FILLED'
             AND order_to_fill_ms IS NOT NULL
             AND is_dry_run=0
           GROUP BY ticker, side
           ORDER BY AVG(order_to_fill_ms) DESC""",
        {"date_prefix": f"{date}%"},
    )
    return jsonify({"date": date, "latency": rows})


@telemetry_bp.route("/analytics")
def get_analytics():
    """집계 분석. ?period_type=daily&date="""
    period_type = request.args.get("period_type", "daily")
    date = request.args.get("date", _today_kst())
    rows = _query(
        """SELECT * FROM execution_analytics
           WHERE period_type=:pt AND period_start LIKE :date_prefix
           ORDER BY period_start DESC""",
        {"pt": period_type, "date_prefix": f"{date}%"},
    )
    return jsonify({"period_type": period_type, "date": date, "analytics": rows})


@telemetry_bp.route("/spread-snapshots")
def get_spread_snapshots():
    """호가 스냅샷. ?order_id= 또는 ?date=&ticker="""
    order_id = request.args.get("order_id")
    date = request.args.get("date", _today_kst())
    ticker = request.args.get("ticker")
    limit = min(int(request.args.get("limit", 50)), 200)

    if order_id:
        rows = _query(
            "SELECT * FROM spread_snapshots WHERE order_id=:oid ORDER BY id ASC",
            {"oid": order_id},
        )
    else:
        conds = ["snapshot_at LIKE :date_prefix"]
        params: dict = {"date_prefix": f"{date}%", "limit": limit}
        if ticker:
            conds.append("ticker=:ticker")
            params["ticker"] = ticker
        where = " AND ".join(conds)
        rows = _query(
            f"SELECT * FROM spread_snapshots WHERE {where} ORDER BY id DESC LIMIT :limit",
            params,
        )
    return jsonify({"count": len(rows), "snapshots": rows})


@telemetry_bp.route("/daily-report")
def daily_report():
    """일별 체결 리포트 JSON. ?date="""
    date = request.args.get("date", _today_kst())
    try:
        from src.execution.telemetry.report import DailyExecutionReportGenerator
        gen = DailyExecutionReportGenerator()
        report = gen.generate(date)
        return jsonify({"report": report.to_json()})
    except Exception as e:
        _log.error("[DASHBOARD] daily_report error: %s", e)
        return jsonify({"error": str(e)}), 500
