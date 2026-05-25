"""Local dashboard HTTP server.

Uses only the Python standard library so the operating dashboard can run even
before frontend dependencies are introduced.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from src.dashboard.html import render_dashboard
from src.dashboard.state import build_dashboard_state

_log = logging.getLogger(__name__)

# ── 실시간 트레이더 참조 (run_scheduler에서 주입) ─────────────────────────────
_live_trader = None


def set_live_trader(trader) -> None:
    """봇 시작 시 Trader 인스턴스 등록 — /api/positions 실시간 제공."""
    global _live_trader
    _live_trader = trader


def _build_positions_payload() -> dict[str, Any]:
    """실시간 오픈 포지션 히트맵 데이터 생성."""
    if _live_trader is None:
        return {"positions": [], "summary": {}, "ws_monitor_active": False}

    positions = []
    for pos in _live_trader.positions:
        if not pos.is_open:
            continue
        try:
            price_info = _live_trader.client.get_price(pos.ticker)
            current_price = float(price_info.get("current") or pos.buy_price)
        except Exception:
            current_price = pos.buy_price

        pnl_pct = pos.pnl_pct(current_price)
        pnl_amount = pos.pnl_amount(current_price)
        hold_h = round(pos.hold_hours(), 2)
        stop = pos.breakeven_stop if pos.breakeven_stop else pos.stop_price
        stop_dist_pct = round((current_price - stop) / current_price * 100, 2) if stop > 0 else None

        positions.append({
            "ticker": pos.ticker,
            "name": pos.name,
            "sector": pos.sector,
            "qty": pos.qty,
            "initial_qty": pos.initial_qty,
            "buy_price": pos.buy_price,
            "current_price": current_price,
            "pnl_pct": round(pnl_pct, 2),
            "pnl_amount": pnl_amount,
            "hold_hours": hold_h,
            "signal_score": pos.signal_score,
            "atr": pos.atr,
            "stop_price": stop,
            "stop_dist_pct": stop_dist_pct,
            "atr_tp1_price": pos.atr_tp1_price,
            "tranche1_sold": pos.tranche1_sold,
            "trail_stop": pos.trail_stop,
            "breakeven_stop": pos.breakeven_stop,
            "position_52w": pos.position_52w,
            "rsi_at_buy": pos.rsi_at_buy,
        })

    open_pnl = sum(p["pnl_amount"] for p in positions)
    tranche1_done = sum(1 for p in positions if p["tranche1_sold"])
    trailing_active = sum(1 for p in positions if p["trail_stop"] is not None)
    ws_active = False
    try:
        ws_active = getattr(_live_trader, "_ws_monitor_active", False)
    except Exception:
        pass

    return {
        "positions": positions,
        "summary": {
            "open_count": len(positions),
            "total_pnl_amount": open_pnl,
            "tranche1_done_count": tranche1_done,
            "trailing_active_count": trailing_active,
        },
        "ws_monitor_active": ws_active,
    }


class DashboardRequestHandler(BaseHTTPRequestHandler):
    server_version = "StockPredictDashboard/0.1"

    _JSON_PATHS = {"/api/state", "/api/positions", "/api/daily-report", "/health"}
    _HTML_PATHS = {"/", "/dashboard"}

    def do_HEAD(self) -> None:  # noqa: N802 - stdlib handler API
        path = urlparse(self.path).path
        if path in self._HTML_PATHS | self._JSON_PATHS:
            ct = "text/html; charset=utf-8" if path in self._HTML_PATHS else "application/json; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        self.send_error(404, "Not Found")

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/", "/dashboard"):
                self._send_html(render_dashboard(build_dashboard_state()))
                return
            if path == "/api/state":
                self._send_json(build_dashboard_state())
                return
            if path == "/api/positions":
                self._send_json(_build_positions_payload())
                return
            if path == "/api/daily-report":
                query = parse_qs(parsed.query)
                date = (query.get("date") or [""])[0] or None
                self._send_json(_build_daily_report_payload(date))
                return
            if path == "/health":
                self._send_json({"status": "ok"})
                return
            self.send_error(404, "Not Found")
        except Exception:
            _log.error("대시보드 요청 처리 실패:\n%s", traceback.format_exc())
            try:
                self.send_error(500, "Internal Server Error")
            except Exception:
                pass

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep stdout clean; main logger records server startup.
        return

    def _send_html(self, html: str) -> None:
        encoded = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _send_json(self, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def _build_daily_report_payload(report_date: str | None = None) -> dict[str, Any]:
    errors: list[str] = []
    execution_report: dict[str, Any] = {}
    execution_report_text = ""

    try:
        from src.execution.telemetry.report import DailyExecutionReportGenerator

        gen = DailyExecutionReportGenerator()
        report = gen.generate(report_date or _today_kst())
        execution_report = json.loads(report.to_json())
        execution_report_text = report.to_text()
        report_date = report.date_str
    except Exception as exc:
        errors.append(f"체결 리포트 생성 실패: {exc}")
        report_date = report_date or _today_kst()

    return {
        "date": report_date,
        "execution_report": execution_report,
        "execution_report_text": execution_report_text,
        "positions": _build_positions_payload(),
        "errors": errors,
    }


def _today_kst() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + 9 * 60 * 60))


def run_dashboard_server(host: str = "127.0.0.1", port: int = 8080) -> None:
    try:
        server = ThreadingHTTPServer((host, port), DashboardRequestHandler)
    except OSError as exc:
        if getattr(exc, "errno", None) != 48:
            raise
        killed = _kill_port_listeners(port)
        if not killed:
            raise
        _log.warning("포트 %d 기존 서버 종료 후 대시보드 재시작: pids=%s", port, killed)
        time.sleep(0.5)
        server = ThreadingHTTPServer((host, port), DashboardRequestHandler)
    _log.info("대시보드 서버 시작 → http://%s:%d", host, port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        _log.info("대시보드 서버 종료")


def _kill_port_listeners(port: int) -> list[int]:
    """Kill existing local listeners on the fixed dashboard port."""
    try:
        proc = subprocess.run(
            ["lsof", "-tiTCP:%d" % port, "-sTCP:LISTEN"],
            check=False,
            capture_output=True,
            text=True,
        )
    except Exception as exc:
        _log.error("포트 점유 프로세스 조회 실패: %s", exc)
        return []

    pids = []
    for raw in proc.stdout.splitlines():
        try:
            pid = int(raw.strip())
        except ValueError:
            continue
        if pid and pid != os.getpid():
            pids.append(pid)

    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        except Exception as exc:
            _log.error("기존 서버 종료 실패 pid=%s: %s", pid, exc)

    deadline = time.time() + 2.0
    remaining = set(pids)
    while remaining and time.time() < deadline:
        for pid in list(remaining):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                remaining.discard(pid)
        if remaining:
            time.sleep(0.1)

    for pid in remaining:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception as exc:
            _log.error("기존 서버 강제 종료 실패 pid=%s: %s", pid, exc)

    return pids
