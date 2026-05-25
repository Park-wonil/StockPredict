"""ExecutionRiskDashboard — Flask Blueprint for portfolio risk monitoring.

등록 방법:
    from src.execution.portfolio.dashboard import make_portfolio_bp
    bp = make_portfolio_bp(portfolio_engine, portfolio_manager)
    app.register_blueprint(bp, url_prefix="/portfolio")

엔드포인트:
    GET  /portfolio/status              → 현재 노출도 스냅샷
    GET  /portfolio/pending             → 진행 중 주문 목록
    GET  /portfolio/risk-events         → 최근 포트폴리오 리스크 결정 이력
    GET  /portfolio/replay/<ticker>     → 특정 종목 최근 블록 이력
    GET  /portfolio/exposure-timeline   → 노출도 시계열 (최근 N건)
    GET  /portfolio/kill-switch/status  → 포트폴리오 긴급정지 상태
    POST /portfolio/kill-switch/reset   → 긴급정지 해제 (X-Operator 헤더)
    POST /portfolio/kill-switch/trip    → 긴급정지 수동 발동 (X-Operator + body reason)
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from flask import Blueprint, jsonify, request

_log = logging.getLogger("execution.portfolio.dashboard")


def make_portfolio_bp(
    portfolio_engine: Any,
    portfolio_manager: Optional[Any] = None,
) -> Blueprint:
    """portfolio_engine: PortfolioRiskEngine, portfolio_manager: optional PortfolioManager."""
    bp = Blueprint("portfolio_risk", __name__)

    def _operator() -> str:
        return (
            request.headers.get("X-Operator")
            or request.remote_addr
            or "unknown"
        )

    def _portfolio_value_and_positions():
        if portfolio_manager is None:
            return 0.0, {}
        try:
            state = portfolio_manager.build_state()
            return state.total_value, state.positions
        except Exception as e:
            _log.debug("[PORTFOLIO-DASH] build_state failed: %s", e)
            return 0.0, {}

    # ── endpoints ─────────────────────────────────────────────────────────────

    @bp.get("/status")
    def status():
        try:
            pv, positions = _portfolio_value_and_positions()
            snapshot = portfolio_engine.current_snapshot(pv, positions)
            ks = portfolio_engine.kill_switch_status()
            return jsonify({
                "ok": True,
                "kill_switch": ks,
                "exposure": {
                    "ts":                  snapshot.ts,
                    "portfolio_value":     snapshot.portfolio_value,
                    "gross_exposure_pct":  round(snapshot.gross_exposure_pct * 100, 2),
                    "net_exposure_pct":    round(snapshot.net_exposure_pct * 100, 2),
                    "largest_ticker_pct":  round(snapshot.largest_ticker_pct * 100, 2),
                    "largest_sector_pct":  round(snapshot.largest_sector_pct * 100, 2),
                    "pending_count":       snapshot.pending_count,
                    "pending_value_krw":   snapshot.pending_value,
                    "sector_breakdown":    {
                        s: round(v * 100, 2)
                        for s, v in snapshot.sector_breakdown.items()
                    },
                    "ticker_breakdown":    {
                        t: round(v * 100, 2)
                        for t, v in snapshot.ticker_breakdown.items()
                    },
                    "liquidity_at_risk_pct": round(snapshot.liquidity_at_risk_pct * 100, 2),
                },
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            _log.error("[PORTFOLIO-DASH] status failed: %s", e)
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.get("/pending")
    def pending():
        try:
            orders = portfolio_engine.pending_orders()
            return jsonify({
                "ok": True,
                "count": len(orders),
                "orders": [
                    {
                        "order_id":    o.order_id,
                        "ticker":      o.ticker,
                        "side":        o.side,
                        "qty":         o.qty,
                        "order_value": o.order_value,
                        "sector":      o.sector,
                        "strategy_id": o.strategy_id,
                    }
                    for o in orders
                ],
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.get("/risk-events")
    def risk_events():
        date_str = request.args.get("date")
        ticker   = request.args.get("ticker")
        verdict  = request.args.get("verdict")
        try:
            rows = portfolio_engine.replay_date(date_str)
            if ticker:
                rows = [r for r in rows if r.get("ticker") == ticker]
            if verdict:
                rows = [r for r in rows if r.get("verdict") == verdict]
            return jsonify({"ok": True, "count": len(rows), "events": rows})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.get("/replay/<ticker>")
    def replay_ticker(ticker: str):
        since_days = int(request.args.get("days", 7))
        try:
            rows = portfolio_engine.replay_ticker(ticker, since_days=since_days)
            return jsonify({"ok": True, "ticker": ticker, "count": len(rows), "events": rows})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.get("/exposure-timeline")
    def exposure_timeline():
        limit = int(request.args.get("limit", 48))
        try:
            rows = portfolio_engine.exposure_timeline(limit=limit)
            return jsonify({"ok": True, "count": len(rows), "timeline": rows})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.get("/kill-switch/status")
    def ks_status():
        try:
            return jsonify({
                "ok": True,
                **portfolio_engine.kill_switch_status(),
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.post("/kill-switch/reset")
    def ks_reset():
        op = _operator()
        try:
            portfolio_engine.reset_kill_switch(operator=op)
            _log.critical("[PORTFOLIO-DASH] kill switch RESET by operator=%s", op)
            return jsonify({
                "ok": True,
                "action": "reset",
                "operator": op,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @bp.post("/kill-switch/trip")
    def ks_trip():
        op = _operator()
        body = request.get_json(silent=True) or {}
        reason = body.get("reason", f"manual trip by {op}")
        try:
            portfolio_engine.trip_kill_switch(reason)
            _log.critical(
                "[PORTFOLIO-DASH] kill switch TRIPPED manually operator=%s reason=%s",
                op, reason,
            )
            return jsonify({
                "ok": True,
                "action": "trip",
                "reason": reason,
                "operator": op,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    return bp
