#!/usr/bin/env python3
"""
StockPredict 웹 서버 — 실시간 AI 투자 라운드테이블
브라우저에서 종목코드를 입력하면 투자·AI·사업화 전문가 AI의 대화가 실시간으로 스트리밍됩니다.
"""
import os
import json
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
import atexit
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from flask import Flask, Response, send_from_directory, stream_with_context, request
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

# ── Execution Telemetry Dashboard ────────────────────────────────────────────
try:
    from src.execution.telemetry.dashboard import telemetry_bp
    app.register_blueprint(telemetry_bp, url_prefix="/exec")
except ImportError:
    pass  # sqlalchemy 미설치 환경에서도 web_app은 동작
_ops_process: subprocess.Popen | None = None
_ops_url: str | None = None
_ops_mode: str | None = None
_kospi_top30_cache: dict | None = None
_kospi_top30_cache_at: float = 0.0


_KOSPI_TOP30_FALLBACK = [
    ("005930", "삼성전자"),
    ("000660", "SK하이닉스"),
    ("207940", "삼성바이오로직스"),
    ("005380", "현대차"),
    ("000270", "기아"),
    ("068270", "셀트리온"),
    ("105560", "KB금융"),
    ("055550", "신한지주"),
    ("012330", "현대모비스"),
    ("003550", "LG"),
    ("066570", "LG전자"),
    ("028260", "삼성물산"),
    ("051910", "LG화학"),
    ("035420", "NAVER"),
    ("035720", "카카오"),
    ("009150", "삼성전기"),
    ("096770", "SK이노베이션"),
    ("032830", "삼성생명"),
    ("017670", "SK텔레콤"),
    ("030200", "KT"),
    ("010950", "S-Oil"),
    ("034730", "SK"),
    ("086790", "하나금융지주"),
    ("006400", "삼성SDI"),
    ("018260", "삼성에스디에스"),
    ("003670", "포스코퓨처엠"),
    ("011200", "HMM"),
    ("000810", "삼성화재"),
    ("033780", "KT&G"),
    ("316140", "우리금융지주"),
]


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, port)) == 0


def _kill_port_listeners(port: int) -> list[int]:
    proc = subprocess.run(
        ["lsof", "-tiTCP:%d" % port, "-sTCP:LISTEN"],
        check=False,
        capture_output=True,
        text=True,
    )
    pids: list[int] = []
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

    return pids


def ensure_fixed_local_port(host: str, port: int) -> None:
    """Keep the user-facing local server on one fixed port."""
    if host not in {"127.0.0.1", "localhost", "0.0.0.0"}:
        return
    if not _is_port_open("127.0.0.1" if host in {"localhost", "0.0.0.0"} else host, port):
        return
    killed = _kill_port_listeners(port)
    if killed:
        print(f"기존 로컬 서버 종료: port={port}, pids={killed}")
    if _is_port_open("127.0.0.1" if host in {"localhost", "0.0.0.0"} else host, port):
        raise RuntimeError(f"포트 {port}를 비울 수 없습니다.")


def _trading_python(trading_dir: str) -> str:
    venv_python = os.path.join(trading_dir, ".venv", "bin", "python")
    return venv_python if os.path.exists(venv_python) else sys.executable


def _internal_ops_port(preferred_port: int) -> int:
    ui_port = int(os.getenv("PORT", "8080"))
    if preferred_port != ui_port:
        return preferred_port
    return 8765 if ui_port != 8765 else 8766


def start_ops_dashboard(
    host: str = "127.0.0.1",
    preferred_port: int = 8765,
    *,
    run_scheduler: bool = False,
    paper_orders: bool = False,
) -> str:
    """Start trading_bot so the unified UI can embed its dashboard."""
    global _ops_process, _ops_url, _ops_mode

    mode = "run-all-paper" if run_scheduler and paper_orders else "run-all-dry" if run_scheduler else "dashboard"
    if _ops_url and _ops_process and _ops_process.poll() is None:
        if _ops_mode == mode:
            return _ops_url
        if _ops_mode in {"run-all-paper", "run-all-dry"} and mode == "dashboard":
            return _ops_url
        if _ops_mode == "run-all-paper" and mode == "run-all-dry":
            return _ops_url

    if _is_port_open(host, preferred_port):
        killed = _kill_port_listeners(preferred_port)
        if killed:
            print(f"기존 자동매매 대시보드 종료: port={preferred_port}, pids={killed}")
        for _ in range(20):
            if not _is_port_open(host, preferred_port):
                break
            time.sleep(0.1)
        if _is_port_open(host, preferred_port):
            _ops_url = f"http://{host}:{preferred_port}"
            _ops_mode = "external"
            return _ops_url

    port = preferred_port
    trading_dir = os.path.join(os.path.dirname(__file__), "trading_bot")
    cmd = [_trading_python(trading_dir), "main.py"]
    if run_scheduler:
        cmd.append("--run-all")
        if paper_orders:
            cmd.append("--paper-orders")
    else:
        cmd.append("--dashboard-server")
    cmd.extend(["--dashboard-host", host, "--dashboard-port", str(port)])
    _ops_process = subprocess.Popen(
        cmd,
        cwd=trading_dir,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _ops_url = f"http://{host}:{port}"
    _ops_mode = mode

    for _ in range(30):
        if _is_port_open(host, port):
            break
        if _ops_process.poll() is not None:
            break
        time.sleep(0.1)

    return _ops_url


def stop_ops_dashboard() -> None:
    global _ops_process, _ops_mode
    if _ops_process and _ops_process.poll() is None:
        _ops_process.terminate()
    _ops_process = None
    _ops_mode = None


atexit.register(stop_ops_dashboard)

# ─────────────────────────────────────────────────────────────────────────────
# HTML (single-page app embedded — no templates folder needed)
# ─────────────────────────────────────────────────────────────────────────────

DAILY_REPORT_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>StockPredict — 일일 운용 리포트</title>
<style>
:root {
  color-scheme: dark;
  --bg: #050d1a;
  --surface: #0d1829;
  --surface2: #111f33;
  --border: #1e3a5f;
  --text: #e2eaf6;
  --muted: #6b84a8;
  --blue: #3b82f6;
  --green: #10b981;
  --red: #ef4444;
  --amber: #f59e0b;
}
body[data-theme="light"] {
  color-scheme: light;
  --bg: #f5f7fb;
  --surface: #ffffff;
  --surface2: #f8fafc;
  --border: #d9e3f0;
  --text: #172033;
  --muted: #64748b;
  --blue: #2563eb;
  --green: #059669;
  --red: #dc2626;
  --amber: #d97706;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", BlinkMacSystemFont, sans-serif;
  font-size: 14px;
}
.page { max-width: 1320px; margin: 0 auto; padding: 24px; }
.toolbar { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 18px; }
.title h1 { margin: 0; font-size: 22px; letter-spacing: -0.2px; }
.title p { margin: 3px 0 0; color: var(--muted); font-size: 12px; }
.controls { display: flex; gap: 8px; align-items: center; }
input, button {
  border: 1px solid var(--border);
  background: var(--surface2);
  color: var(--text);
  border-radius: 8px;
  padding: 8px 10px;
  font: inherit;
}
button { cursor: pointer; font-weight: 800; }
button.primary { background: var(--blue); border-color: var(--blue); color: #fff; }
.grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px; }
.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 15px;
  box-shadow: 0 1px 2px rgba(0,0,0,.18);
}
.metric-label { color: var(--muted); font-size: 12px; font-weight: 700; }
.metric-value { margin-top: 6px; font-size: 21px; font-weight: 900; letter-spacing: -0.2px; }
.pos { color: var(--green); }
.neg { color: var(--red); }
.section { margin-top: 14px; }
.section h2 { margin: 0 0 10px; font-size: 15px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 10px 8px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
th { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .3px; }
.empty { color: var(--muted); padding: 10px 0; }
.split { display: grid; grid-template-columns: 1.2fr .8fr; gap: 14px; }
.pre {
  white-space: pre-wrap;
  overflow-x: auto;
  color: var(--text);
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  font-family: "SF Mono", Consolas, monospace;
  font-size: 12px;
  line-height: 1.55;
}
.link-list { display: grid; gap: 8px; }
.link-list a { color: var(--blue); text-decoration: none; font-weight: 800; }
.small { color: var(--muted); font-size: 12px; }
@media (max-width: 900px) {
  .page { padding: 16px; }
  .toolbar { align-items: flex-start; flex-direction: column; }
  .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .split { grid-template-columns: 1fr; }
}
@media (max-width: 560px) {
  .grid { grid-template-columns: 1fr; }
  .controls { width: 100%; }
  input { flex: 1; min-width: 0; }
}
</style>
</head>
<body data-theme="light">
<div class="page">
  <div class="toolbar">
    <div class="title">
      <h1>일일 운용 리포트</h1>
      <p>당일 손익, 오픈 포지션, 체결 품질, 저장된 HTML 리포트를 한 화면에서 확인합니다.</p>
    </div>
    <div class="controls">
      <input id="report-date" type="date">
      <button class="primary" onclick="loadReport()">조회</button>
    </div>
  </div>
  <div id="content"><div class="card empty">리포트 로딩 중</div></div>
</div>
<script>
function applyTheme(theme) {
  document.body.dataset.theme = theme === 'dark' ? 'dark' : 'light';
}
applyTheme(localStorage.getItem('stockpredict-theme') || 'light');
window.addEventListener('message', (event) => {
  const data = event.data || {};
  if (data.type === 'stockpredict-theme') applyTheme(data.theme);
});
function money(v) {
  const n = Number(v || 0);
  return (n >= 0 ? '+' : '') + n.toLocaleString('ko-KR') + '원';
}
function plainMoney(v) {
  return Number(v || 0).toLocaleString('ko-KR') + '원';
}
function pct(v, d=1) {
  if (v === null || v === undefined) return '-';
  return Number(v).toFixed(d) + '%';
}
function bps(v) {
  if (v === null || v === undefined) return '-';
  return Number(v).toFixed(2) + 'bps';
}
function cls(v) { return Number(v || 0) >= 0 ? 'pos' : 'neg'; }
function esc(value) {
  const div = document.createElement('div');
  div.textContent = String(value ?? '');
  return div.innerHTML;
}
function rows(items, fn, empty) {
  return items && items.length ? items.map(fn).join('') : `<tr><td colspan="8" class="empty">${empty}</td></tr>`;
}
function metric(label, value, klass='') {
  return `<div class="card"><div class="metric-label">${label}</div><div class="metric-value ${klass}">${value}</div></div>`;
}
function render(data) {
  const state = data.state || {};
  const portfolio = state.portfolio || {};
  const positions = ((data.positions || {}).positions || []);
  const exec = data.execution_report || {};
  const byTicker = exec.by_ticker || [];
  const htmlReports = data.html_reports || [];
  const pnl = Number(portfolio.today_pnl_krw || 0);
  const openPnl = Number(((data.positions || {}).summary || {}).total_pnl_amount || 0);
  document.getElementById('content').innerHTML = `
    <div class="grid">
      ${metric('오늘 실현 손익', money(pnl), cls(pnl))}
      ${metric('오픈 평가손익', money(openPnl), cls(openPnl))}
      ${metric('오픈 포지션', String(positions.length) + '개')}
      ${metric('체결률', exec.fill_rate === null || exec.fill_rate === undefined ? '-' : pct(exec.fill_rate * 100))}
      ${metric('총 주문', String(exec.total_orders || 0) + '건')}
      ${metric('체결금액', plainMoney(exec.total_volume_krw))}
      ${metric('평균 슬리피지', bps(exec.avg_slippage_bps))}
      ${metric('평균 체결지연', exec.avg_order_to_fill_ms === null || exec.avg_order_to_fill_ms === undefined ? '-' : Number(exec.avg_order_to_fill_ms).toFixed(0) + 'ms')}
    </div>
    <div class="split">
      <div class="card section">
        <h2>오픈 포지션</h2>
        <table>
          <thead><tr><th>종목</th><th>수량</th><th>매수가</th><th>현재가</th><th>손익</th><th>상태</th></tr></thead>
          <tbody>${rows(positions, p => `
            <tr>
              <td><b>${esc(p.name)}</b><br><span class="small">${esc(p.ticker)} · ${esc(p.sector || '-')}</span></td>
              <td>${Number(p.qty || 0).toLocaleString('ko-KR')}</td>
              <td>${plainMoney(p.buy_price)}</td>
              <td>${plainMoney(p.current_price)}</td>
              <td class="${cls(p.pnl_amount)}"><b>${Number(p.pnl_pct || 0).toFixed(2)}%</b><br>${money(p.pnl_amount)}</td>
              <td>${p.tranche1_sold ? '1차익절 완료' : '보유중'}${p.trail_stop ? '<br><span class="small">트레일 활성</span>' : ''}</td>
            </tr>
          `, '오픈 포지션이 없습니다.')}</tbody>
        </table>
      </div>
      <div class="card section">
        <h2>저장된 HTML 리포트</h2>
        <div class="link-list">
          ${htmlReports.length ? htmlReports.map(r => `
            <a href="${r.url}" target="_blank" rel="noopener">${esc(r.name)}</a>
            <span class="small">${esc(r.modified_at || '')}</span>
          `).join('') : '<div class="empty">선택한 날짜의 HTML 리포트 파일이 없습니다.</div>'}
        </div>
      </div>
    </div>
    <div class="card section">
      <h2>종목별 체결 품질</h2>
      <table>
        <thead><tr><th>종목</th><th>체결</th><th>수량</th><th>거래금액</th><th>수수료</th><th>평균 슬리피지</th></tr></thead>
        <tbody>${rows(byTicker, t => `
          <tr>
            <td><b>${esc(t.ticker)}</b></td>
            <td>${Number(t.filled_orders || 0).toLocaleString('ko-KR')}건</td>
            <td>${Number(t.total_qty || 0).toLocaleString('ko-KR')}</td>
            <td>${plainMoney(t.total_value_krw)}</td>
            <td>${plainMoney(t.commission_krw)}</td>
            <td>${bps(t.avg_slippage_bps)}</td>
          </tr>
        `, '체결 데이터가 없습니다.')}</tbody>
      </table>
    </div>
    ${data.execution_report_text ? `<div class="card section"><h2>체결 리포트 원문</h2><div class="pre">${esc(data.execution_report_text)}</div></div>` : ''}
    ${data.errors && data.errors.length ? `<div class="card section"><h2>수집 오류</h2><div class="pre">${esc(data.errors.join('\n'))}</div></div>` : ''}
  `;
}
async function loadReport() {
  const date = document.getElementById('report-date').value;
  const res = await fetch('/api/daily-report-data?date=' + encodeURIComponent(date), { cache: 'no-store' });
  render(await res.json());
}
(async function init() {
  const today = new Date();
  const kst = new Date(today.getTime() + (9 * 60 + today.getTimezoneOffset()) * 60000);
  document.getElementById('report-date').value = kst.toISOString().slice(0, 10);
  await loadReport();
})();
</script>
</body>
</html>"""

SHELL_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>StockPredict — 통합 투자 콘솔</title>
<style>
:root {
  color-scheme: dark;
  --bg: #050d1a;
  --surface: #0d1829;
  --surface2: #111f33;
  --border: #1e3a5f;
  --text: #e2eaf6;
  --muted: #6b84a8;
  --blue: #3b82f6;
  --green: #10b981;
  --red: #ef4444;
  --amber: #f59e0b;
}
body[data-theme="light"] {
  color-scheme: light;
  --bg: #f5f7fb;
  --surface: #ffffff;
  --surface2: #f8fafc;
  --border: #d9e3f0;
  --text: #172033;
  --muted: #64748b;
  --blue: #2563eb;
  --green: #059669;
  --red: #dc2626;
  --amber: #d97706;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { height: 100%; }
body {
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", BlinkMacSystemFont, sans-serif;
}

/* ── Shell layout ── */
.shell { height: 100vh; display: grid; grid-template-rows: 60px 1fr; }

/* ── Top bar ── */
.topbar {
  height: 60px;
  background: rgba(5, 13, 26, 0.85);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  gap: 0;
  padding: 0 20px;
  position: sticky;
  top: 0;
  z-index: 200;
}
body[data-theme="light"] .topbar {
  background: rgba(255,255,255,.88);
  box-shadow: 0 1px 0 rgba(15,23,42,.04);
}

/* ── Brand ── */
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-right: 24px;
  flex-shrink: 0;
  text-decoration: none;
}
.brand-mark {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: linear-gradient(135deg, #3b82f6, #1d4ed8);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 14px;
  font-weight: 900;
  color: #fff;
  letter-spacing: -0.5px;
  flex-shrink: 0;
  box-shadow: 0 0 0 1px rgba(59,130,246,.4), 0 4px 12px rgba(59,130,246,.25);
}
.brand-text {
  font-size: 15px;
  font-weight: 800;
  color: #fff;
  letter-spacing: -0.3px;
}
body[data-theme="light"] .brand-text { color: var(--text); }

/* ── Tab nav ── */
.tab-nav {
  display: flex;
  align-items: center;
  gap: 4px;
  background: rgba(255,255,255,0.04);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 4px;
}
body[data-theme="light"] .tab-nav { background: rgba(15,23,42,.035); }
.tab-btn {
  position: relative;
  border: none;
  background: transparent;
  color: var(--muted);
  border-radius: 7px;
  padding: 7px 16px;
  font: inherit;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.2s ease;
  letter-spacing: -0.1px;
}
.tab-btn:hover {
  color: var(--text);
  background: rgba(59,130,246,.08);
}
.tab-btn.active {
  background: var(--blue);
  color: #fff;
  box-shadow: 0 2px 8px rgba(59,130,246,.4);
}

/* ── Status chips ── */
.topbar-status {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}
.status-chip {
  display: flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--border);
  background: rgba(255,255,255,0.03);
  border-radius: 20px;
  padding: 5px 11px;
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
  white-space: nowrap;
}
body[data-theme="light"] .status-chip { background: rgba(255,255,255,.72); }

.theme-toggle {
  border: 1px solid var(--border);
  background: var(--surface2);
  color: var(--text);
  border-radius: 999px;
  padding: 6px 11px;
  font: inherit;
  font-size: 12px;
  font-weight: 800;
  cursor: pointer;
  white-space: nowrap;
  transition: all .2s ease;
}
.theme-toggle:hover { border-color: var(--blue); background: rgba(59,130,246,.10); }
.status-chip .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--muted);
}
.status-chip.green { border-color: rgba(16,185,129,.3); color: #34d399; }
.status-chip.green .dot { background: var(--green); box-shadow: 0 0 6px var(--green); animation: chip-pulse 2s infinite; }
.status-chip.amber { border-color: rgba(245,158,11,.3); color: #fbbf24; }
.status-chip.amber .dot { background: var(--amber); }
.status-chip.red { border-color: rgba(239,68,68,.3); color: #f87171; }
.status-chip.red .dot { background: var(--red); }
@keyframes chip-pulse { 0%,100%{opacity:1} 50%{opacity:.4} }

/* ── Stages ── */
.stage { display: none; height: 100%; min-height: 0; overflow: hidden; }
.stage.active { display: flex; flex-direction: column; }
iframe { width: 100%; border: 0; display: block; }
#roundtable iframe { flex: 1; }
#daily-report iframe { flex: 1; }

/* ── Ops layout (iframe + log panel) ── */
.ops-layout { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.ops-layout iframe { flex: 1; min-height: 0; }
.log-panel { height: 220px; min-height: 220px; background: #020810; border-top: 1px solid var(--border); display: flex; flex-direction: column; transition: height .2s ease; }
body[data-theme="light"] .log-panel { background: #f8fafc; }
.log-panel.collapsed { height: 32px; min-height: 32px; }
.log-panel-bar { display: flex; align-items: center; justify-content: space-between; padding: 0 12px; height: 32px; flex-shrink: 0; border-bottom: 1px solid rgba(30,58,95,.6); }
.log-panel-bar span { font-size: 10px; font-weight: 700; color: var(--muted); letter-spacing: .8px; text-transform: uppercase; }
.log-panel-bar button { background: rgba(255,255,255,.06); border: 1px solid var(--border); border-radius: 4px; color: var(--muted); cursor: pointer; font-size: 10px; padding: 2px 7px; transition: background .15s; }
.log-panel-bar button:hover { background: rgba(255,255,255,.1); color: var(--text); }
.log-lines { flex: 1; overflow-y: auto; padding: 4px 0; }
.log-lines::-webkit-scrollbar { width: 4px; }
.log-lines::-webkit-scrollbar-thumb { background: #1e3a5f; border-radius: 2px; }
.log-line { font-family: 'SF Mono', 'Fira Code', 'Consolas', monospace; font-size: 11px; padding: 1px 14px; color: #3e6080; white-space: pre; overflow: hidden; text-overflow: ellipsis; }
.log-line.err { color: #f87171; }
.log-line.warn { color: #fbbf24; }
.log-line.buy { color: #34d399; font-weight: 700; }
.log-line.scan { color: #60a5fa; }

/* ── Mobile ── */
@media (max-width: 768px) {
  .topbar { padding: 0 14px; gap: 0; }
  .brand-text { display: none; }
  .brand-mark { width: 32px; height: 32px; font-size: 12px; }
  .brand { margin-right: 12px; }
  .tab-btn { padding: 6px 12px; font-size: 12px; }
  .theme-toggle { padding: 6px 9px; font-size: 11px; }
  .topbar-status { display: none; }
}
</style>
</head>
<body data-theme="light">
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <div class="brand-mark">SP</div>
      <span class="brand-text">StockPredict</span>
    </div>
    <nav class="tab-nav" aria-label="StockPredict 탭">
      <button class="tab-btn active" data-target="roundtable">AI 라운드테이블</button>
      <button class="tab-btn" data-target="ops">자동매매 대시보드</button>
      <button class="tab-btn" data-target="daily-report">일일 리포트</button>
    </nav>
    <button class="theme-toggle" type="button" onclick="toggleTheme()" aria-label="라이트/다크 모드 전환">라이트 모드</button>
    <div class="topbar-status">
      <div id="chip-balance" class="status-chip" title="예수금">
        <span class="dot"></span>
        <span id="chip-balance-text">잔액 조회중</span>
      </div>
      <div id="chip-pnl" class="status-chip" title="오늘 손익">
        <span class="dot"></span>
        <span id="chip-pnl-text">손익 —</span>
      </div>
      <div id="chip-kis" class="status-chip amber" title="KIS 연결상태">
        <span class="dot"></span>
        <span id="chip-kis-text">KIS 확인중</span>
      </div>
    </div>
  </header>
  <main class="stage active" id="roundtable">
    <iframe src="/roundtable" title="AI 라운드테이블"></iframe>
  </main>
  <main class="stage" id="ops">
    <div class="ops-layout">
      <iframe src="__OPS_URL__" title="자동매매 대시보드"></iframe>
      <div class="log-panel" id="log-panel">
        <div class="log-panel-bar">
          <span>&#9679; 실시간 자동매매 로그</span>
          <button onclick="toggleLog()">접기</button>
        </div>
        <div class="log-lines" id="log-lines"></div>
      </div>
    </div>
  </main>
  <main class="stage" id="daily-report">
    <iframe src="/daily-report" title="일일 운용 리포트"></iframe>
  </main>
</div>
<script>
function applyTheme(theme) {
  const next = theme === 'dark' ? 'dark' : 'light';
  document.body.dataset.theme = next;
  document.querySelectorAll('.theme-toggle').forEach(btn => {
    btn.textContent = next === 'dark' ? '다크 모드' : '라이트 모드';
  });
  document.querySelectorAll('iframe').forEach(frame => {
    try { frame.contentWindow.postMessage({ type: 'stockpredict-theme', theme: next }, '*'); } catch (_) {}
  });
}
function toggleTheme() {
  const current = document.body.dataset.theme === 'dark' ? 'dark' : 'light';
  const next = current === 'dark' ? 'light' : 'dark';
  localStorage.setItem('stockpredict-theme', next);
  applyTheme(next);
}
applyTheme(localStorage.getItem('stockpredict-theme') || 'light');

// ── 탭 전환 ───────────────────────────────────────────────────────────
document.querySelectorAll('.tab-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.stage').forEach(s => s.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById(btn.dataset.target).classList.add('active');
  });
});

// ── 로그 패널 토글 ────────────────────────────────────────────────────
function toggleLog() {
  const panel = document.getElementById('log-panel');
  const collapsed = panel.classList.toggle('collapsed');
  panel.querySelector('button').textContent = collapsed ? '펼치기' : '접기';
}

// ── 상태 칩 동적 업데이트 (10초마다) ──────────────────────────────────
async function refreshStatus() {
  try {
    const res = await fetch('/api/state', {signal: AbortSignal.timeout(5000)});
    if (!res.ok) return;
    const state = await res.json();

    const acc = state.account || {};
    const pnl = (state.portfolio || {}).today_pnl_krw;
    const kisOk = acc.ok === true;

    // 잔액 칩
    const balChip = document.getElementById('chip-balance');
    const balText = document.getElementById('chip-balance-text');
    if (acc.cash != null) {
      balText.textContent = '예수금 ' + Number(acc.cash).toLocaleString() + '원';
      balChip.className = 'status-chip green';
    } else if (acc.ok === false) {
      balText.textContent = '잔액 오류';
      balChip.className = 'status-chip red';
    }

    // 손익 칩
    const pnlChip = document.getElementById('chip-pnl');
    const pnlText = document.getElementById('chip-pnl-text');
    if (pnl != null) {
      const sign = pnl >= 0 ? '+' : '';
      pnlText.textContent = '손익 ' + sign + Number(pnl).toLocaleString() + '원';
      pnlChip.className = 'status-chip ' + (pnl >= 0 ? 'green' : 'red');
    }

    // KIS 칩
    const kisChip = document.getElementById('chip-kis');
    const kisText = document.getElementById('chip-kis-text');
    kisText.textContent = kisOk ? 'KIS 정상' : 'KIS 오류';
    kisChip.className = 'status-chip ' + (kisOk ? 'green' : 'red');

  } catch {}
}
setInterval(refreshStatus, 10000);
refreshStatus();

// ── 실시간 로그 스트리밍 ──────────────────────────────────────────────
(function startLogStream() {
  const container = document.getElementById('log-lines');
  const src = new EventSource('/api/trading/logs');

  src.onmessage = e => {
    let data;
    try { data = JSON.parse(e.data); } catch { return; }
    const line = data.line;
    if (!line) return;

    const div = document.createElement('div');
    let cls = 'log-line';
    if (/ERROR/.test(line))            cls += ' err';
    else if (/WARNING/.test(line))     cls += ' warn';
    else if (/매수 완료|매수.*종목/.test(line)) cls += ' buy';
    else if (/스캔|후보/.test(line))   cls += ' scan';
    div.className = cls;
    div.textContent = line;
    container.appendChild(div);

    // 최근 300줄만 유지
    while (container.children.length > 300)
      container.removeChild(container.firstChild);

    // 자동 스크롤 (바닥 근처에 있을 때만)
    const atBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 60;
    if (atBottom) container.scrollTop = container.scrollHeight;
  };

  src.onerror = () => {
    setTimeout(startLogStream, 3000);
    src.close();
  };
})();
</script>
</body>
</html>"""

HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>StockPredict — AI 투자 라운드테이블</title>
<style>
/* ════════════════════════════════════════════════════════════════
   DESIGN TOKENS
════════════════════════════════════════════════════════════════ */
:root {
  color-scheme: dark;
  --bg:        #050d1a;
  --surface:   #0d1829;
  --surface2:  #111f33;
  --surface3:  #162640;
  --border:    #1e3a5f;
  --border2:   #243d5f;
  --text:      #e2eaf6;
  --text2:     #c1d0e8;
  --muted:     #6b84a8;
  --muted2:    #4a6080;

  --blue:      #3b82f6;
  --blue-dim:  rgba(59,130,246,.12);
  --blue-glow: rgba(59,130,246,.3);
  --green:     #10b981;
  --green-dim: rgba(16,185,129,.12);
  --red:       #ef4444;
  --red-dim:   rgba(239,68,68,.12);
  --amber:     #f59e0b;
  --amber-dim: rgba(245,158,11,.12);
  --purple:    #a78bfa;

  --radius-sm:  8px;
  --radius-md:  12px;
  --radius-lg:  16px;
  --shadow-card: 0 1px 3px rgba(0,0,0,.4), 0 8px 24px rgba(0,0,0,.2);
  --transition:  all 0.2s ease;
}

body[data-theme="light"] {
  color-scheme: light;
  --bg:        #f5f7fb;
  --surface:   #ffffff;
  --surface2:  #f8fafc;
  --surface3:  #eef4ff;
  --border:    #d9e3f0;
  --border2:   #b9cbe3;
  --text:      #172033;
  --text2:     #334155;
  --muted:     #64748b;
  --muted2:    #94a3b8;
  --blue:      #2563eb;
  --blue-dim:  rgba(37,99,235,.10);
  --blue-glow: rgba(37,99,235,.20);
  --green:     #059669;
  --green-dim: rgba(5,150,105,.10);
  --red:       #dc2626;
  --red-dim:   rgba(220,38,38,.10);
  --amber:     #d97706;
  --amber-dim: rgba(217,119,6,.12);
  --purple:    #7c3aed;
  --shadow-card: 0 1px 2px rgba(15,23,42,.05), 0 12px 28px rgba(15,23,42,.08);
}

/* ════════════════════════════════════════════════════════════════
   RESET + BASE
════════════════════════════════════════════════════════════════ */
*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
html { scroll-behavior: smooth; }
body {
  font-family: -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--text);
  min-height: 100vh;
  line-height: 1.6;
  font-size: 14px;
  -webkit-font-smoothing: antialiased;
}

/* ════════════════════════════════════════════════════════════════
   KEYFRAMES
════════════════════════════════════════════════════════════════ */
@keyframes hero-gradient {
  0%   { background-position: 0% 50%; }
  50%  { background-position: 100% 50%; }
  100% { background-position: 0% 50%; }
}
@keyframes fadeUp {
  from { opacity: 0; transform: translateY(16px); }
  to   { opacity: 1; transform: translateY(0); }
}
@keyframes fadeIn {
  from { opacity: 0; }
  to   { opacity: 1; }
}
@keyframes blink {
  0%, 100% { opacity: 1; }
  50%       { opacity: 0; }
}
@keyframes pulse-ring {
  0%   { opacity: 1; transform: scale(1); }
  100% { opacity: 0; transform: scale(2.4); }
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
@keyframes shimmer {
  0%   { background-position: -400px 0; }
  100% { background-position: 400px 0; }
}
@keyframes slide-in-left {
  from { opacity: 0; transform: translateX(-12px); }
  to   { opacity: 1; transform: translateX(0); }
}

/* ════════════════════════════════════════════════════════════════
   LANDING — HERO SECTION
════════════════════════════════════════════════════════════════ */
#landing {
  display: none; /* shown by JS on load */
  min-height: 100vh;
  background: var(--bg);
}

#landing.visible {
  display: block;
}

/* Hero viewport */
.hero-viewport {
  min-height: 100vh;
  display: grid;
  grid-template-columns: minmax(0, 560px) minmax(0, 600px);
  gap: 0 48px;
  align-items: center;
  justify-content: center;
  padding: 0 40px;
  position: relative;
  overflow: hidden;
}

/* Animated gradient background */
.hero-viewport::before {
  content: '';
  position: absolute;
  inset: 0;
  background: linear-gradient(
    -45deg,
    #050d1a 0%,
    #091526 25%,
    #0a1f3a 50%,
    #071420 75%,
    #050d1a 100%
  );
  background-size: 400% 400%;
  animation: hero-gradient 12s ease infinite;
  z-index: 0;
}
body[data-theme="light"] .hero-viewport::before {
  background: linear-gradient(135deg, #f8fafc 0%, #eef6ff 46%, #f7fbf5 100%);
  animation: none;
}

/* Grid lines decoration */
.hero-viewport::after {
  content: '';
  position: absolute;
  inset: 0;
  background-image:
    linear-gradient(rgba(59,130,246,.04) 1px, transparent 1px),
    linear-gradient(90deg, rgba(59,130,246,.04) 1px, transparent 1px);
  background-size: 40px 40px;
  mask-image: radial-gradient(ellipse 80% 60% at 50% 50%, black 30%, transparent 100%);
  z-index: 0;
}
body[data-theme="light"] .hero-viewport::after {
  background-image:
    linear-gradient(rgba(37,99,235,.055) 1px, transparent 1px),
    linear-gradient(90deg, rgba(37,99,235,.055) 1px, transparent 1px);
}

.hero-left,
.hero-right {
  position: relative;
  z-index: 1;
  padding: 80px 0;
}

/* Landing nav (inside hero) */
.landing-nav {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 20px 40px;
}

.nav-brand {
  display: flex;
  align-items: center;
  gap: 10px;
}
.nav-brand-mark {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: linear-gradient(135deg, #3b82f6, #1d4ed8);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 14px;
  font-weight: 900;
  color: #fff;
  box-shadow: 0 0 0 1px rgba(59,130,246,.4), 0 4px 16px rgba(59,130,246,.3);
  flex-shrink: 0;
}
.nav-brand-name {
  font-size: 16px;
  font-weight: 800;
  color: #fff;
  letter-spacing: -0.3px;
}
body[data-theme="light"] .nav-brand-name { color: var(--text); }
.nav-brand-tag {
  font-size: 11px;
  color: var(--muted);
  margin-top: 1px;
  letter-spacing: 0.2px;
}

.nav-pills {
  display: flex;
  align-items: center;
  gap: 8px;
}
.nav-pill {
  border: 1px solid var(--border);
  background: rgba(13, 24, 41, 0.7);
  backdrop-filter: blur(8px);
  color: var(--muted);
  border-radius: 20px;
  padding: 6px 13px;
  font-size: 12px;
  font-weight: 600;
}
body[data-theme="light"] .nav-pill { background: rgba(255,255,255,.72); }
.nav-pill.active {
  border-color: rgba(16,185,129,.4);
  background: rgba(16,185,129,.08);
  color: #34d399;
}

/* Hero badge */
.hero-badge {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  background: rgba(59,130,246,.1);
  border: 1px solid rgba(59,130,246,.3);
  border-radius: 20px;
  padding: 6px 14px;
  font-size: 12px;
  font-weight: 600;
  color: #93c5fd;
  margin-bottom: 24px;
  letter-spacing: 0.3px;
}
body[data-theme="light"] .hero-badge { color: var(--blue); }
.hero-badge::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--blue);
  box-shadow: 0 0 8px var(--blue);
  animation: blink 1.5s infinite;
}

/* Hero headline */
.hero-title {
  font-size: clamp(2.2rem, 4vw, 3.2rem);
  font-weight: 800;
  color: #fff;
  line-height: 1.1;
  letter-spacing: -1.5px;
  margin-bottom: 20px;
}
body[data-theme="light"] .hero-title { color: var(--text); }
.hero-title .accent {
  background: linear-gradient(135deg, #60a5fa, #a78bfa);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}

.hero-sub {
  font-size: 15px;
  color: var(--text2);
  line-height: 1.75;
  margin-bottom: 32px;
  max-width: 480px;
}

/* Ticker form */
.ticker-form-wrap {
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 8px;
  box-shadow: var(--shadow-card), 0 0 0 1px rgba(59,130,246,.05);
  margin-bottom: 20px;
}
.ticker-row {
  display: flex;
  gap: 8px;
  align-items: stretch;
}
.ticker-input {
  flex: 1;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  color: #fff;
  font-size: 15px;
  font-family: inherit;
  font-weight: 600;
  outline: none;
  transition: var(--transition);
  min-width: 0;
  letter-spacing: 0.5px;
}
body[data-theme="light"] .ticker-input { color: var(--text); }
.ticker-input::placeholder { color: var(--muted2); font-weight: 400; letter-spacing: 0; }
.ticker-input:focus {
  border-color: var(--blue);
  box-shadow: 0 0 0 3px rgba(59,130,246,.18), 0 0 16px rgba(59,130,246,.1);
}
.btn-analyze {
  padding: 14px 24px;
  background: var(--blue);
  color: #fff;
  border: none;
  border-radius: var(--radius-sm);
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  font-family: inherit;
  letter-spacing: -0.2px;
  transition: var(--transition);
  box-shadow: 0 4px 12px rgba(59,130,246,.3);
}
.btn-analyze:hover {
  background: #2563eb;
  transform: translateY(-1px);
  box-shadow: 0 6px 20px rgba(59,130,246,.4);
}
.btn-analyze:active { transform: translateY(0); }
.btn-analyze:disabled { opacity: .5; cursor: not-allowed; transform: none; }

/* Quick-pick chips */
.chips-label {
  font-size: 11px;
  color: var(--muted);
  margin-bottom: 10px;
  font-weight: 600;
  letter-spacing: 0.5px;
  text-transform: uppercase;
}
.chips-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 32px;
}
.chip {
  background: var(--surface2);
  border: 1px solid var(--border);
  color: var(--text2);
  border-radius: var(--radius-sm);
  padding: 7px 13px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: var(--transition);
  display: flex;
  align-items: center;
  gap: 6px;
}
.chip:hover {
  border-color: var(--blue);
  color: var(--text);
  background: var(--blue-dim);
  transform: translateY(-1px);
}
.chip-code {
  font-size: 10px;
  color: var(--muted);
  font-family: ui-monospace, monospace;
  background: rgba(255,255,255,.06);
  padding: 2px 5px;
  border-radius: 4px;
}

/* Feature grid */
.feature-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px;
}
.feature-card {
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 16px;
  transition: var(--transition);
}
.feature-card:hover {
  border-color: var(--border2);
  transform: translateY(-2px);
  box-shadow: var(--shadow-card);
}
.feature-icon {
  font-size: 22px;
  margin-bottom: 10px;
  display: block;
}
.feature-title {
  font-size: 13px;
  font-weight: 700;
  color: #fff;
  margin-bottom: 5px;
}
body[data-theme="light"] .feature-title { color: var(--text); }
.feature-desc {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.55;
}

/* ── KOSPI Top30 table ── */
.hero-right {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kospi-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
  box-shadow: var(--shadow-card);
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.kospi-header {
  padding: 14px 18px;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: var(--surface2);
  flex-shrink: 0;
}
.kospi-title {
  font-size: 13px;
  font-weight: 700;
  color: #fff;
  display: flex;
  align-items: center;
  gap: 8px;
}
body[data-theme="light"] .kospi-title { color: var(--text); }
.kospi-title::before {
  content: '';
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--green);
  box-shadow: 0 0 6px var(--green);
  animation: blink 2s infinite;
}
.kospi-meta {
  font-size: 11px;
  color: var(--muted);
}
.kospi-table-wrap {
  overflow-y: auto;
  max-height: 380px;
  flex: 1;
  scrollbar-width: thin;
  scrollbar-color: var(--border) transparent;
}
.kospi-table-wrap::-webkit-scrollbar { width: 4px; }
.kospi-table-wrap::-webkit-scrollbar-track { background: transparent; }
.kospi-table-wrap::-webkit-scrollbar-thumb { background: var(--border); border-radius: 4px; }

.market-row {
  appearance: none;
  width: 100%;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  display: grid;
  grid-template-columns: 36px minmax(0, 1fr) 80px;
  align-items: center;
  gap: 12px;
  padding: 10px 18px;
  border-bottom: 1px solid rgba(30,58,95,.6);
  cursor: pointer;
  transition: var(--transition);
}
.market-row:last-child { border-bottom: 0; }
.market-row:hover {
  background: rgba(59,130,246,.06);
}
.market-row:focus {
  outline: none;
  background: rgba(59,130,246,.1);
}

.rank-badge {
  width: 26px;
  height: 26px;
  border-radius: 6px;
  background: var(--surface3);
  border: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 700;
  color: var(--muted);
  flex-shrink: 0;
}
.rank-badge.top3 {
  background: linear-gradient(135deg, rgba(59,130,246,.2), rgba(167,139,250,.2));
  border-color: rgba(59,130,246,.4);
  color: #93c5fd;
}

.market-name {
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.market-code {
  font-size: 10px;
  color: var(--muted);
  font-family: ui-monospace, monospace;
  margin-top: 2px;
}

.market-change {
  text-align: right;
  font-size: 13px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.3px;
}
.market-change.pos { color: var(--green); }
.market-change.neg { color: var(--red); }
.market-change.flat { color: var(--muted); }

.market-empty {
  padding: 32px 20px;
  color: var(--muted);
  font-size: 13px;
  text-align: center;
}

/* ── Below-hero sections ── */
.below-hero {
  max-width: 1240px;
  margin: 0 auto;
  padding: 60px 40px 80px;
}

/* Workflow timeline */
.section-label {
  font-size: 11px;
  font-weight: 700;
  color: var(--blue);
  letter-spacing: 1px;
  text-transform: uppercase;
  margin-bottom: 12px;
}
.section-title {
  font-size: 22px;
  font-weight: 800;
  color: #fff;
  margin-bottom: 8px;
  letter-spacing: -0.5px;
}
body[data-theme="light"] .section-title { color: var(--text); }
.section-sub {
  font-size: 14px;
  color: var(--muted);
  margin-bottom: 40px;
  line-height: 1.65;
}

.workflow-timeline {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 0;
  position: relative;
  margin-bottom: 60px;
}
.workflow-timeline::before {
  content: '';
  position: absolute;
  top: 22px;
  left: calc(25% / 2);
  right: calc(25% / 2);
  height: 2px;
  background: linear-gradient(90deg, var(--blue), var(--purple));
  opacity: .4;
  z-index: 0;
}
.wf-step {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 0 16px;
  position: relative;
  z-index: 1;
}
.wf-num {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background: linear-gradient(135deg, var(--blue), #6366f1);
  border: 2px solid rgba(59,130,246,.4);
  color: #fff;
  font-size: 16px;
  font-weight: 800;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 16px;
  box-shadow: 0 0 0 6px rgba(59,130,246,.1);
  flex-shrink: 0;
}
.wf-title {
  font-size: 14px;
  font-weight: 700;
  color: #fff;
  margin-bottom: 8px;
}
body[data-theme="light"] .wf-title { color: var(--text); }
.wf-desc {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}

/* Agent preview grid */
.agents-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 16px;
  margin-bottom: 60px;
}
.agent-preview-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 20px;
  display: flex;
  align-items: center;
  gap: 14px;
  transition: var(--transition);
  cursor: default;
  box-shadow: var(--shadow-card);
}
.agent-preview-card:hover {
  border-color: var(--border2);
  transform: translateY(-3px);
  box-shadow: var(--shadow-card), 0 16px 36px rgba(15,23,42,.08);
}
.agent-avatar-circle {
  width: 48px;
  height: 48px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 22px;
  flex-shrink: 0;
  border: 2px solid rgba(255,255,255,.1);
}
.agent-info-name {
  font-size: 13px;
  font-weight: 700;
  color: #fff;
  margin-bottom: 4px;
}
body[data-theme="light"] .agent-info-name { color: var(--text); }
.agent-info-role {
  font-size: 11px;
  color: var(--muted);
  line-height: 1.4;
}

/* Feature 4-col strip */
.feature-strip {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 16px;
  margin-bottom: 60px;
}
.feature-strip-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 24px 20px;
  transition: var(--transition);
  box-shadow: var(--shadow-card);
}
.feature-strip-card:hover {
  border-color: var(--border2);
  transform: translateY(-2px);
}
.fsc-icon {
  font-size: 28px;
  margin-bottom: 14px;
  display: block;
}
.fsc-title {
  font-size: 14px;
  font-weight: 700;
  color: #fff;
  margin-bottom: 8px;
}
body[data-theme="light"] .fsc-title { color: var(--text); }
.fsc-desc {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}

/* ════════════════════════════════════════════════════════════════
   ROUNDTABLE PAGE
════════════════════════════════════════════════════════════════ */
#roundtable {
  display: none;
  background: var(--bg);
  min-height: 100vh;
}
#roundtable.visible { display: block; }

/* Sticky header */
.rt-header {
  position: sticky;
  top: 0;
  z-index: 100;
  background: rgba(5,13,26,.85);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border-bottom: 1px solid var(--border);
  padding: 0 28px;
  height: 64px;
  display: flex;
  align-items: center;
  gap: 16px;
}
body[data-theme="light"] .rt-header {
  background: rgba(255,255,255,.88);
  box-shadow: 0 1px 0 rgba(15,23,42,.04);
}
.rt-back-btn {
  display: flex;
  align-items: center;
  gap: 7px;
  background: var(--surface2);
  border: 1px solid var(--border);
  color: var(--text2);
  border-radius: var(--radius-sm);
  padding: 8px 14px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  font-family: inherit;
  transition: var(--transition);
  flex-shrink: 0;
}
.rt-back-btn:hover {
  border-color: var(--blue);
  color: var(--text);
  background: var(--blue-dim);
}
.rt-header-center {
  flex: 1;
  min-width: 0;
}
.rt-company-name {
  font-size: 16px;
  font-weight: 800;
  color: #fff;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  letter-spacing: -0.3px;
}
body[data-theme="light"] .rt-company-name { color: var(--text); }
.rt-company-sub {
  font-size: 12px;
  color: var(--muted);
  margin-top: 2px;
}
.rt-live-badge {
  display: flex;
  align-items: center;
  gap: 7px;
  border: 1px solid rgba(59,130,246,.3);
  background: var(--blue-dim);
  border-radius: 20px;
  padding: 6px 13px;
  font-size: 12px;
  font-weight: 600;
  color: #93c5fd;
  flex-shrink: 0;
}
.rt-live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--blue);
  position: relative;
}
.rt-live-dot::after {
  content: '';
  position: absolute;
  inset: -3px;
  border-radius: 50%;
  border: 2px solid var(--blue);
  animation: pulse-ring 1.4s ease-out infinite;
}

/* Metrics strip */
.metrics-strip {
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  padding: 0 28px;
  display: flex;
  align-items: center;
  gap: 0;
  overflow-x: auto;
  scrollbar-width: none;
  min-height: 52px;
}
.metrics-strip::-webkit-scrollbar { display: none; }
.metric-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 16px;
  border-right: 1px solid var(--border);
  flex-shrink: 0;
}
.metric-chip:first-child { padding-left: 0; }
.metric-label {
  font-size: 10px;
  font-weight: 700;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.6px;
}
.metric-value {
  font-size: 14px;
  font-weight: 700;
  color: #fff;
  font-variant-numeric: tabular-nums;
}
body[data-theme="light"] .metric-value { color: var(--text); }
.metric-change {
  font-size: 12px;
  font-weight: 700;
}
.pos { color: var(--green); }
.neg { color: var(--red); }

/* Status bar */
.status-bar {
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  padding: 10px 28px;
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  color: var(--text2);
  min-height: 44px;
  transition: var(--transition);
}
.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}
.status-bar .status-dot { background: var(--blue); animation: blink 1s infinite; }
.status-bar.done .status-dot { background: var(--green); animation: none; box-shadow: 0 0 6px var(--green); }
.status-bar.error .status-dot { background: var(--red); animation: none; }
.spinner {
  width: 16px;
  height: 16px;
  border: 2px solid rgba(148,163,184,.30);
  border-top-color: var(--blue);
  border-radius: 50%;
  animation: spin 0.75s linear infinite;
  flex-shrink: 0;
}

/* RT body layout */
.rt-body {
  max-width: 1360px;
  margin: 0 auto;
  padding: 24px 28px 60px;
  display: grid;
  grid-template-columns: 240px 1fr;
  gap: 24px;
  align-items: start;
}

/* ── Sidebar ── */
.sidebar {
  position: sticky;
  top: 130px;
}
.sidebar-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
  box-shadow: var(--shadow-card);
}
.sidebar-head {
  padding: 12px 16px;
  font-size: 11px;
  font-weight: 700;
  color: var(--muted);
  letter-spacing: 0.6px;
  text-transform: uppercase;
  border-bottom: 1px solid var(--border);
  background: var(--surface2);
}
.p-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--border);
  cursor: pointer;
  transition: var(--transition);
}
.p-item:last-child { border-bottom: 0; }
.p-item:hover { background: rgba(59,130,246,.06); }
.p-item.active { background: rgba(59,130,246,.08); }
.p-avatar {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 15px;
  flex-shrink: 0;
  border: 1.5px solid var(--border);
}
.p-info { flex: 1; min-width: 0; }
.p-name {
  font-size: 12px;
  font-weight: 700;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.p-role {
  font-size: 10px;
  color: var(--muted);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.p-status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  margin-left: auto;
}
.p-status-dot.wait { background: var(--muted2); }
.p-status-dot.typing {
  background: var(--amber);
  box-shadow: 0 0 6px var(--amber);
  animation: blink 0.8s infinite;
}
.p-status-dot.done {
  background: var(--green);
  box-shadow: 0 0 6px var(--green);
}

/* ── Feed ── */
.feed {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* Message card */
.msg-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
  box-shadow: var(--shadow-card);
  animation: fadeUp 0.4s ease both;
}
.msg-card:hover {
  border-color: var(--border2);
  box-shadow: var(--shadow-card), 0 16px 36px rgba(15,23,42,.08);
}

.msg-header {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 18px 12px;
  border-bottom: 1px solid var(--border);
}
.msg-avatar {
  width: 42px;
  height: 42px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 20px;
  flex-shrink: 0;
  border: 2px solid var(--border);
}
.msg-meta { flex: 1; min-width: 0; }
.msg-name {
  font-size: 14px;
  font-weight: 800;
  color: #fff;
  margin-bottom: 2px;
}
body[data-theme="light"] .msg-name { color: var(--text); }
.msg-role {
  font-size: 11px;
  color: var(--muted);
}
.msg-num {
  font-size: 11px;
  color: var(--muted);
  background: var(--surface3);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 3px 8px;
  font-weight: 700;
  flex-shrink: 0;
}

.msg-body {
  padding: 16px 20px 20px;
  font-size: 14px;
  line-height: 1.8;
  color: var(--text2);
  min-height: 40px;
}
.msg-body h3 {
  font-size: 15px;
  font-weight: 800;
  color: #fff;
  margin: 16px 0 8px;
  letter-spacing: -0.3px;
}
body[data-theme="light"] .msg-body h3 { color: var(--text); }
.msg-body h3:first-child { margin-top: 0; }
.msg-body h4 {
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
  margin: 12px 0 6px;
}
.msg-body p { margin: 6px 0; }
.msg-body ul, .msg-body ol { margin: 8px 0 8px 20px; }
.msg-body li { margin: 4px 0; color: var(--text2); }
.msg-body strong { font-weight: 700; color: var(--text); }
.msg-body code {
  background: var(--surface3);
  color: #93c5fd;
  padding: 2px 7px;
  border-radius: 5px;
  font-size: 12px;
  font-family: ui-monospace, monospace;
  border: 1px solid var(--border);
}
body[data-theme="light"] .msg-body code { color: #1d4ed8; }

/* Typing cursor */
.cursor {
  display: inline-block;
  width: 2px;
  height: 1.1em;
  background: var(--blue);
  margin-left: 2px;
  vertical-align: text-bottom;
  border-radius: 1px;
  animation: blink 0.65s infinite;
}

/* Done banner */
.done-banner {
  background: linear-gradient(135deg, rgba(16,185,129,.12), rgba(16,185,129,.06));
  border: 1px solid rgba(16,185,129,.3);
  border-radius: var(--radius-md);
  padding: 20px 24px;
  display: flex;
  align-items: center;
  gap: 16px;
  animation: fadeUp 0.4s ease;
}
.done-banner-icon {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background: rgba(16,185,129,.15);
  border: 1px solid rgba(16,185,129,.3);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 22px;
  flex-shrink: 0;
}
.done-banner-text {
  flex: 1;
}
.done-banner-title {
  font-size: 15px;
  font-weight: 800;
  color: #34d399;
  margin-bottom: 4px;
}
body[data-theme="light"] .done-banner-title { color: #047857; }
.done-banner-sub {
  font-size: 13px;
  color: var(--muted);
}
.btn-new-analysis {
  padding: 10px 20px;
  background: var(--green);
  color: #fff;
  border: none;
  border-radius: var(--radius-sm);
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
  font-family: inherit;
  transition: var(--transition);
  white-space: nowrap;
  box-shadow: 0 4px 12px rgba(16,185,129,.3);
  flex-shrink: 0;
}
.btn-new-analysis:hover {
  background: #059669;
  transform: translateY(-1px);
}

/* Footer */
.rt-footer {
  text-align: center;
  padding: 24px 28px;
  color: var(--muted2);
  font-size: 11px;
  line-height: 1.8;
  border-top: 1px solid var(--border);
  max-width: 1360px;
  margin: 0 auto;
}

/* ════════════════════════════════════════════════════════════════
   MOBILE RESPONSIVE
════════════════════════════════════════════════════════════════ */
@media (max-width: 1100px) {
  .agents-grid { grid-template-columns: repeat(2, 1fr); }
  .feature-strip { grid-template-columns: repeat(2, 1fr); }
  .workflow-timeline { grid-template-columns: repeat(2, 1fr); gap: 24px; }
  .workflow-timeline::before { display: none; }
}

@media (max-width: 900px) {
  .hero-viewport {
    grid-template-columns: 1fr;
    padding: 0 24px;
  }
  .hero-left { padding: 100px 0 24px; }
  .hero-right { padding: 0 0 48px; }
  .landing-nav { padding: 16px 24px; }
  .rt-body { grid-template-columns: 1fr; }
  .sidebar { position: static; top: auto; }
}

@media (max-width: 768px) {
  .below-hero { padding: 40px 24px 60px; }
  .agents-grid { grid-template-columns: 1fr; }
  .feature-strip { grid-template-columns: 1fr; }
  .workflow-timeline { grid-template-columns: 1fr; }
  .hero-title { font-size: 2rem; }
  .rt-header { padding: 0 16px; gap: 10px; }
  .rt-body { padding: 16px 16px 48px; }
  .metrics-strip { padding: 0 16px; }
  .rt-live-badge { display: none; }
  .nav-pills { display: flex; }
  .nav-pill { display: none; }
  .nav-pills .theme-toggle { display: inline-flex; }
}

@media (max-width: 480px) {
  .hero-viewport { padding: 0 16px; }
  .chips-row { gap: 6px; }
  .feature-grid { grid-template-columns: 1fr; }
}
</style>
</head>
<body data-theme="light">

<!-- ════ LANDING ════ -->
<div id="landing">
  <div class="hero-viewport">
    <!-- Nav inside hero -->
    <nav class="landing-nav">
      <div class="nav-brand">
        <div class="nav-brand-mark">SP</div>
        <div>
          <div class="nav-brand-name">StockPredict</div>
          <div class="nav-brand-tag">AI 투자 분석 · 자동매매 콘솔</div>
        </div>
      </div>
      <div class="nav-pills">
        <div class="nav-pill active">모의투자 우선</div>
        <div class="nav-pill">KIS 연동</div>
        <div class="nav-pill">리스크 게이트</div>
        <button class="theme-toggle" type="button" onclick="toggleTheme()" aria-label="라이트/다크 모드 전환">라이트 모드</button>
      </div>
    </nav>

    <!-- Left: headline + form -->
    <div class="hero-left">
      <div class="hero-badge">AI 6인 전문가 라운드테이블</div>
      <h1 class="hero-title">
        종목 하나,<br>
        <span class="accent">6인의 전문가가<br>토론합니다</span>
      </h1>
      <p class="hero-sub">
        리서치 애널리스트, 퀀트 트레이더, 거시경제 박사, 행동경제학자,
        포트폴리오 매니저, AI 모델링 박사가 실시간으로 함께 분석합니다.
        매수는 리스크 게이트를 통과할 때만 실행됩니다.
      </p>

      <div class="ticker-form-wrap">
        <div class="ticker-row">
          <input
            class="ticker-input"
            id="ticker-input"
            type="text"
            placeholder="종목코드 6자리  (예: 005930)"
            maxlength="10"
            onkeydown="if(event.key==='Enter')startAnalysis()"
            autocomplete="off"
            spellcheck="false"
          >
          <button class="btn-analyze" id="btn-analyze" onclick="startAnalysis()">
            분석 시작 →
          </button>
        </div>
      </div>

      <div class="chips-label">빠른 선택</div>
      <div class="chips-row">
        <div class="chip" onclick="setTicker('005930')">
          <span class="chip-code">KOSPI</span>삼성전자
        </div>
        <div class="chip" onclick="setTicker('000660')">
          <span class="chip-code">KOSPI</span>SK하이닉스
        </div>
        <div class="chip" onclick="setTicker('035420')">
          <span class="chip-code">KOSPI</span>NAVER
        </div>
        <div class="chip" onclick="setTicker('005380')">
          <span class="chip-code">KOSPI</span>현대차
        </div>
        <div class="chip" onclick="setTicker('051910')">
          <span class="chip-code">KOSPI</span>LG화학
        </div>
        <div class="chip" onclick="setTicker('068270')">
          <span class="chip-code">KOSPI</span>셀트리온
        </div>
      </div>

      <div class="feature-grid">
        <div class="feature-card">
          <span class="feature-icon">🤖</span>
          <div class="feature-title">AI 멀티 에이전트</div>
          <div class="feature-desc">6인 전문가 관점이 실시간으로 스트리밍됩니다</div>
        </div>
        <div class="feature-card">
          <span class="feature-icon">🛡️</span>
          <div class="feature-title">리스크 게이트</div>
          <div class="feature-desc">갭다운·RSI·섹터 집중·일일 손실 한도를 자동 점검합니다</div>
        </div>
        <div class="feature-card">
          <span class="feature-icon">📡</span>
          <div class="feature-title">자동매매</div>
          <div class="feature-desc">모의투자 우선 실행, 실전은 별도 가드가 필요합니다</div>
        </div>
        <div class="feature-card">
          <span class="feature-icon">🔗</span>
          <div class="feature-title">KIS 연동</div>
          <div class="feature-desc">한국투자증권 API와 직접 연결해 주문을 처리합니다</div>
        </div>
      </div>
    </div>

    <!-- Right: KOSPI Top30 -->
    <div class="hero-right">
      <div class="kospi-card">
        <div class="kospi-header">
          <div class="kospi-title">KOSPI 시총 상위 30</div>
          <div class="kospi-meta" id="kospi-meta">불러오는 중...</div>
        </div>
        <div class="kospi-table-wrap">
          <div id="kospi-top30">
            <div class="market-empty">시총 순위와 당일 등락률을 불러오는 중입니다.</div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <!-- Below-hero content -->
  <div class="below-hero">
    <!-- 4-col feature strip -->
    <div class="section-label">핵심 기능</div>
    <div class="section-title">한 화면에서 분석부터 운영까지</div>
    <div class="section-sub">AI 라운드테이블에서 종목을 분석하고, 같은 화면에서 자동매매 상태를 실시간으로 점검합니다.</div>
    <div class="feature-strip">
      <div class="feature-strip-card">
        <span class="fsc-icon">🧠</span>
        <div class="fsc-title">AI 멀티 에이전트 분석</div>
        <div class="fsc-desc">리서치·퀀트·거시경제·행동경제·포트폴리오·AI 박사 6가지 관점이 실시간으로 대화합니다.</div>
      </div>
      <div class="feature-strip-card">
        <span class="fsc-icon">⚖️</span>
        <div class="fsc-title">리스크 게이트 승인</div>
        <div class="fsc-desc">갭다운·RSI·ATR·섹터 집중·일일 손실·VI 조건을 모두 통과해야 주문이 실행됩니다.</div>
      </div>
      <div class="feature-strip-card">
        <span class="fsc-icon">🚀</span>
        <div class="fsc-title">자동매매 실행</div>
        <div class="fsc-desc">모의투자 우선으로 안전하게 실행됩니다. 실전 주문은 별도 보호막을 설정해야 합니다.</div>
      </div>
      <div class="feature-strip-card">
        <span class="fsc-icon">📊</span>
        <div class="fsc-title">KIS 연동 모니터링</div>
        <div class="fsc-desc">한국투자증권 API로 계좌 잔액, 보유 종목, 체결 내역을 실시간으로 확인합니다.</div>
      </div>
    </div>

    <!-- Workflow timeline -->
    <div class="section-label">매수 판단 흐름</div>
    <div class="section-title">4단계 자동 매수 프로세스</div>
    <div class="section-sub">조건을 하나라도 통과하지 못하면 주문은 실행되지 않습니다.</div>
    <div class="workflow-timeline">
      <div class="wf-step">
        <div class="wf-num">1</div>
        <div class="wf-title">시장 후보 선별</div>
        <div class="wf-desc">KOSPI 상위 30개 종목에서 갭다운과 거래량을 확인합니다</div>
      </div>
      <div class="wf-step">
        <div class="wf-num">2</div>
        <div class="wf-title">기술 지표 검증</div>
        <div class="wf-desc">30분봉 RSI, ATR 손절폭, 시장 레짐 3가지를 계산합니다</div>
      </div>
      <div class="wf-step">
        <div class="wf-num">3</div>
        <div class="wf-title">리스크 게이트 승인</div>
        <div class="wf-desc">포지션 한도, 일일 손실, 유동성, 주문 가능성을 점검합니다</div>
      </div>
      <div class="wf-step">
        <div class="wf-num">4</div>
        <div class="wf-title">모의 주문 전송</div>
        <div class="wf-desc">모든 조건 충족 시 KIS 모의투자 계좌에 주문을 전송합니다</div>
      </div>
    </div>

    <!-- Agent preview -->
    <div class="section-label">참여 전문가</div>
    <div class="section-title">6인의 AI 투자 전문가</div>
    <div class="section-sub">각 에이전트는 서로 다른 관점에서 종목을 분석하고 의견을 교환합니다.</div>
    <div class="agents-grid">
      <div class="agent-preview-card">
        <div class="agent-avatar-circle" style="background:rgba(43,108,176,.15);border-color:rgba(43,108,176,.3)">📊</div>
        <div>
          <div class="agent-info-name">한국주식 애널리스트</div>
          <div class="agent-info-role">Korean Equity Research · 실적·밸류에이션 분석</div>
        </div>
      </div>
      <div class="agent-preview-card">
        <div class="agent-avatar-circle" style="background:rgba(229,62,62,.12);border-color:rgba(229,62,62,.3)">⚡</div>
        <div>
          <div class="agent-info-name">모멘텀 트레이더</div>
          <div class="agent-info-role">High-Risk Momentum · 단기 추세·체결 품질</div>
        </div>
      </div>
      <div class="agent-preview-card">
        <div class="agent-avatar-circle" style="background:rgba(49,151,149,.12);border-color:rgba(49,151,149,.3)">🛡️</div>
        <div>
          <div class="agent-info-name">장기 가치투자자</div>
          <div class="agent-info-role">Conservative Value · 안전마진·현금흐름</div>
        </div>
      </div>
      <div class="agent-preview-card">
        <div class="agent-avatar-circle" style="background:rgba(107,70,193,.12);border-color:rgba(107,70,193,.3)">🌐</div>
        <div>
          <div class="agent-info-name">거시경제 박사</div>
          <div class="agent-info-role">Macro Economist · 금리·환율·글로벌 레짐</div>
        </div>
      </div>
      <div class="agent-preview-card">
        <div class="agent-avatar-circle" style="background:rgba(183,121,31,.12);border-color:rgba(183,121,31,.3)">🧠</div>
        <div>
          <div class="agent-info-name">행동경제학 전문가</div>
          <div class="agent-info-role">Behavioral Finance · 투자자 심리·편향</div>
        </div>
      </div>
      <div class="agent-preview-card">
        <div class="agent-avatar-circle" style="background:rgba(56,161,105,.12);border-color:rgba(56,161,105,.3)">⚖️</div>
        <div>
          <div class="agent-info-name">기관 포트폴리오 매니저</div>
          <div class="agent-info-role">Portfolio Manager · 분산·리스크 배분</div>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- ════ ROUNDTABLE ════ -->
<div id="roundtable">
  <!-- Sticky header -->
  <header class="rt-header">
    <button class="rt-back-btn" onclick="goBack()">
      ← 새 종목 분석
    </button>
    <div class="rt-header-center">
      <div class="rt-company-name" id="rt-company-name">AI 투자 라운드테이블</div>
      <div class="rt-company-sub" id="rt-company-sub">분석 준비 중...</div>
    </div>
    <div class="rt-live-badge" id="rt-live-badge">
      <div class="rt-live-dot"></div>
      LIVE
    </div>
    <button class="theme-toggle" type="button" onclick="toggleTheme()" aria-label="라이트/다크 모드 전환">라이트 모드</button>
  </header>

  <!-- Metrics strip -->
  <div class="metrics-strip" id="metrics-bar">
    <div class="metric-chip">
      <div style="color:var(--muted);font-size:12px">데이터 수집 중...</div>
    </div>
  </div>

  <!-- Status bar -->
  <div class="status-bar" id="status-bar">
    <div class="spinner"></div>
    <span id="status-text">초기화 중...</span>
  </div>

  <!-- Body: sidebar + feed -->
  <div class="rt-body">
    <aside class="sidebar">
      <div class="sidebar-card">
        <div class="sidebar-head">토론 참여자</div>
        <div id="participant-list"></div>
      </div>
    </aside>
    <main>
      <div class="feed" id="feed"></div>
      <div id="done-section" style="display:none;margin-top:16px"></div>
    </main>
  </div>

  <footer class="rt-footer">
    본 보고서는 AI 생성 투자 분석 자료이며 실제 투자 권유가 아닙니다. 투자 판단과 책임은 투자자 본인에게 있습니다.<br>
    Powered by Claude Opus (Anthropic) · StockPredict
  </footer>
</div>

<script>
function applyTheme(theme) {
  const next = theme === 'dark' ? 'dark' : 'light';
  document.body.dataset.theme = next;
  document.querySelectorAll('.theme-toggle').forEach(btn => {
    btn.textContent = next === 'dark' ? '다크 모드' : '라이트 모드';
  });
}
function toggleTheme() {
  const current = document.body.dataset.theme === 'dark' ? 'dark' : 'light';
  const next = current === 'dark' ? 'light' : 'dark';
  localStorage.setItem('stockpredict-theme', next);
  applyTheme(next);
}
applyTheme(localStorage.getItem('stockpredict-theme') || 'light');

window.addEventListener('message', event => {
  const data = event.data || {};
  if (data.type === 'stockpredict-theme') applyTheme(data.theme);
});

// ════════════════════════════════════════════════════════════════
// STATE
// ════════════════════════════════════════════════════════════════
let currentAgentId = null;
let evtSource = null;
let agentOrder = 0;
let rawTexts = {};

const AGENTS = {
  korean_analyst:    { name:'한국주식 애널리스트',        role:'Korean Equity Research',    emoji:'📊', color:'#2563eb', accent:'#3b82f6', bg:'rgba(37,99,235,.14)' },
  momentum_trader:   { name:'모멘텀 트레이더',             role:'High-Risk Momentum',         emoji:'⚡', color:'#dc2626', accent:'#ef4444', bg:'rgba(220,38,38,.12)' },
  value_investor:    { name:'장기 가치투자자',             role:'Conservative Value',         emoji:'🛡️', color:'#0d9488', accent:'#14b8a6', bg:'rgba(13,148,136,.12)' },
  macro_economist:   { name:'거시경제 박사',               role:'Macro Economist',            emoji:'🌐', color:'#7c3aed', accent:'#8b5cf6', bg:'rgba(124,58,237,.12)' },
  behavioral_expert: { name:'행동경제학 전문가',           role:'Behavioral Finance',         emoji:'🧠', color:'#b45309', accent:'#f59e0b', bg:'rgba(180,83,9,.12)'  },
  portfolio_manager: { name:'기관 포트폴리오 매니저',     role:'Portfolio Manager',          emoji:'⚖️', color:'#047857', accent:'#10b981', bg:'rgba(4,120,87,.12)'  },
  ai_modeling_phd:   { name:'AI 모델링 박사',              role:'Model Risk & Validation',    emoji:'🎓', color:'#1d4ed8', accent:'#60a5fa', bg:'rgba(29,78,216,.12)' },
  investment_business_partner: { name:'투자사업·컴플라이언스 파트너', role:'Product & Compliance', emoji:'🏛️', color:'#c2410c', accent:'#f97316', bg:'rgba(194,65,12,.12)' },
};

// ════════════════════════════════════════════════════════════════
// INIT
// ════════════════════════════════════════════════════════════════
document.getElementById('landing').classList.add('visible');
loadKospiTop30();

// ════════════════════════════════════════════════════════════════
// KOSPI TOP 30
// ════════════════════════════════════════════════════════════════
function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

async function loadKospiTop30() {
  const list = document.getElementById('kospi-top30');
  const meta = document.getElementById('kospi-meta');
  if (!list || !meta) return;
  try {
    const res = await fetch('/api/kospi-top30', { cache: 'no-store' });
    const data = await res.json();
    const items = data.items || [];
    meta.textContent = data.as_of
      ? `${data.as_of} · ${data.source || 'KRX'}`
      : (data.source || 'KRX');
    if (!items.length) {
      list.innerHTML = '<div class="market-empty">표시할 종목이 없습니다.</div>';
      return;
    }
    list.innerHTML = items.map(item => {
      const chg = item.change_rate;
      const cls = chg == null ? 'flat' : chg > 0 ? 'pos' : chg < 0 ? 'neg' : 'flat';
      const text = chg == null ? '-' : `${chg > 0 ? '+' : ''}${Number(chg).toFixed(2)}%`;
      const isTop3 = item.rank <= 3;
      return `
        <button class="market-row" type="button" onclick="setTicker('${item.ticker}')" title="${item.name} ${item.ticker}">
          <div class="rank-badge ${isTop3 ? 'top3' : ''}">${item.rank}</div>
          <div>
            <div class="market-name">${escapeHtml(item.name)}</div>
            <div class="market-code">${item.ticker}</div>
          </div>
          <div class="market-change ${cls}">${text}</div>
        </button>`;
    }).join('');
  } catch (err) {
    meta.textContent = '불러오기 실패';
    list.innerHTML = '<div class="market-empty">시총 목록을 불러오지 못했습니다. 잠시 후 새로고침하세요.</div>';
  }
}

// ════════════════════════════════════════════════════════════════
// NAVIGATION
// ════════════════════════════════════════════════════════════════
function setTicker(t) {
  document.getElementById('ticker-input').value = t;
  document.getElementById('ticker-input').focus();
}

function startAnalysis() {
  const ticker = document.getElementById('ticker-input').value.trim().toUpperCase();
  if (!ticker) { alert('종목코드를 입력하세요.'); return; }

  agentOrder = 0;
  currentAgentId = null;
  rawTexts = {};

  document.getElementById('landing').classList.remove('visible');
  document.getElementById('roundtable').classList.add('visible');

  document.getElementById('rt-company-name').textContent = 'AI 투자 라운드테이블';
  document.getElementById('rt-company-sub').textContent = `${ticker} · 분석 시작 중...`;
  document.getElementById('metrics-bar').innerHTML = '<div class="metric-chip"><div style="color:var(--muted);font-size:12px">데이터 수집 중...</div></div>';
  document.getElementById('feed').innerHTML = '';
  document.getElementById('participant-list').innerHTML = '';
  document.getElementById('done-section').style.display = 'none';
  setStatus('초기화 중...', false);

  // Build participant list
  Object.entries(AGENTS).forEach(([id, a]) => {
    const item = document.createElement('div');
    item.className = 'p-item';
    item.id = `p-${id}`;
    item.onclick = () => {
      const el = document.getElementById(`msg-${id}`);
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };
    item.innerHTML = `
      <div class="p-avatar" style="background:${a.bg};border-color:rgba(255,255,255,.1)">${a.emoji}</div>
      <div class="p-info">
        <div class="p-name">${a.name}</div>
        <div class="p-role">${a.role}</div>
      </div>
      <div class="p-status-dot wait" id="ps-${id}"></div>`;
    document.getElementById('participant-list').appendChild(item);
  });

  if (evtSource) evtSource.close();
  evtSource = new EventSource(`/analyze?ticker=${encodeURIComponent(ticker)}`);
  evtSource.onmessage = e => {
    try { handleEvent(JSON.parse(e.data)); } catch(err) { console.error(err); }
  };
  evtSource.onerror = () => {
    evtSource.close();
    setStatus('연결 오류가 발생했습니다.', true);
  };
}

function goBack() {
  if (evtSource) { evtSource.close(); evtSource = null; }
  document.getElementById('roundtable').classList.remove('visible');
  document.getElementById('landing').classList.add('visible');
  document.getElementById('btn-analyze').disabled = false;
}

// ════════════════════════════════════════════════════════════════
// SSE EVENT HANDLERS
// ════════════════════════════════════════════════════════════════
function handleEvent(data) {
  switch (data.type) {
    case 'status':      setStatus(data.message, false); break;
    case 'company':     updateHeader(data.name, data.ticker); break;
    case 'metrics':     renderMetrics(data.data); break;
    case 'agent_start': onAgentStart(data.agent); break;
    case 'text':        onText(data.agent_id, data.text); break;
    case 'agent_done':  onAgentDone(data.agent_id); break;
    case 'done':        onDone(); break;
    case 'error':       setStatus('오류: ' + data.message, true); break;
  }
}

function setStatus(msg, isError) {
  const bar = document.getElementById('status-bar');
  const txt = document.getElementById('status-text');
  txt.textContent = msg;
  bar.className = 'status-bar' + (isError ? ' error' : '');
  const spinner = bar.querySelector('.spinner');
  if (spinner && isError) spinner.style.display = 'none';
}

function updateHeader(name, ticker) {
  document.getElementById('rt-company-name').textContent = `${name} (${ticker})`;
  document.getElementById('rt-company-sub').textContent = `${ticker} · AI 투자 전문가 라운드테이블`;
}

function renderMetrics(m) {
  const bar = document.getElementById('metrics-bar');
  let chips = '';
  const chip = (label, val, change) => {
    if (!val && val !== 0) return;
    let chgHtml = '';
    if (change != null) {
      const cls = change >= 0 ? 'pos' : 'neg';
      chgHtml = `<div class="metric-change ${cls}">${change >= 0 ? '+' : ''}${change.toFixed(1)}%</div>`;
    }
    chips += `<div class="metric-chip">
      <div>
        <div class="metric-label">${label}</div>
        <div class="metric-value">${val}</div>
        ${chgHtml}
      </div>
    </div>`;
  };
  const p = m.current_price;
  if (p) chip('현재가', p.toLocaleString('ko-KR') + '원', m.change_1y);
  if (m.market_cap_formatted && m.market_cap_formatted !== 'N/A') chip('시가총액', m.market_cap_formatted);
  if (m.pe_ratio) chip('PER', m.pe_ratio.toFixed(1) + 'x');
  if (m.pb_ratio) chip('PBR', m.pb_ratio.toFixed(2) + 'x');
  if (m.ev_ebitda) chip('EV/EBITDA', m.ev_ebitda.toFixed(1) + 'x');
  if (m.price_52w_high) chip('52주 최고', m.price_52w_high.toLocaleString('ko-KR') + '원');
  if (m.price_52w_low) chip('52주 최저', m.price_52w_low.toLocaleString('ko-KR') + '원');
  const dy = m.dividend_yield;
  if (dy) chip('배당수익률', (dy * 100).toFixed(2) + '%');
  bar.innerHTML = chips || '<div class="metric-chip"><div style="color:var(--muted);font-size:12px">재무 데이터를 불러오는 중...</div></div>';
}

function onAgentStart(agentData) {
  agentOrder++;
  currentAgentId = agentData.id;

  const ps = document.getElementById(`ps-${agentData.id}`);
  if (ps) {
    ps.className = 'p-status-dot typing';
    document.getElementById(`p-${agentData.id}`)?.classList.add('active');
  }
  setStatus(`${agentData.emoji} ${agentData.name} 분석 중...`, false);

  const card = document.createElement('div');
  card.className = 'msg-card';
  card.id = `msg-${agentData.id}`;
  card.style.borderTop = `3px solid ${agentData.accent}`;
  card.innerHTML = `
    <div class="msg-header" style="background:linear-gradient(135deg,${agentData.bg},transparent)">
      <div class="msg-avatar" style="background:${agentData.bg};border-color:${agentData.accent}40">${agentData.emoji}</div>
      <div class="msg-meta">
        <div class="msg-name" style="color:${agentData.accent}">${agentData.name}</div>
        <div class="msg-role">${agentData.role}</div>
      </div>
      <div class="msg-num">#${agentOrder}</div>
    </div>
    <div class="msg-body" id="body-${agentData.id}"><span class="cursor"></span></div>`;

  document.getElementById('feed').appendChild(card);
  card.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function onText(agentId, text) {
  if (!rawTexts[agentId]) rawTexts[agentId] = '';
  rawTexts[agentId] += text;

  const body = document.getElementById(`body-${agentId}`);
  if (!body) return;

  body.innerHTML = escapeAndFormat(rawTexts[agentId]) + '<span class="cursor"></span>';

  const card = document.getElementById(`msg-${agentId}`);
  if (card) {
    const rect = card.getBoundingClientRect();
    if (rect.bottom < window.innerHeight + 200) {
      window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
    }
  }
}

function onAgentDone(agentId) {
  const body = document.getElementById(`body-${agentId}`);
  if (body && rawTexts[agentId]) {
    body.innerHTML = mdToHtml(rawTexts[agentId]);
  }
  const ps = document.getElementById(`ps-${agentId}`);
  if (ps) {
    ps.className = 'p-status-dot done';
    document.getElementById(`p-${agentId}`)?.classList.remove('active');
  }
}

function onDone() {
  const bar = document.getElementById('status-bar');
  bar.className = 'status-bar done';
  bar.querySelector('.spinner')?.remove();
  const dot = document.createElement('div');
  dot.className = 'status-dot';
  bar.insertBefore(dot, bar.firstChild);
  document.getElementById('status-text').textContent = '분석 완료! 전문가 토론이 모두 완료되었습니다.';

  // Hide live badge
  const liveBadge = document.getElementById('rt-live-badge');
  if (liveBadge) liveBadge.style.display = 'none';

  const ds = document.getElementById('done-section');
  ds.style.display = 'block';
  ds.innerHTML = `
    <div class="done-banner">
      <div class="done-banner-icon">✅</div>
      <div class="done-banner-text">
        <div class="done-banner-title">분석 완료</div>
        <div class="done-banner-sub">AI 전문가 토론이 모두 완료되었습니다. 다른 종목을 분석하려면 아래 버튼을 클릭하세요.</div>
      </div>
      <button class="btn-new-analysis" onclick="goBack()">새 종목 분석</button>
    </div>`;

  window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
  if (evtSource) { evtSource.close(); evtSource = null; }
  rawTexts = {};
}

// ════════════════════════════════════════════════════════════════
// MARKDOWN → HTML
// ════════════════════════════════════════════════════════════════
function escapeAndFormat(text) {
  let t = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
  t = t.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
  t = t.replace(/\n/g, '<br>');
  return t;
}

function mdToHtml(text) {
  let t = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
  t = t.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
  t = t.replace(/`([^`]+)`/g, '<code>$1</code>');

  const lines = t.split('\n');
  const out = [];
  let inUl = false, inOl = false;

  for (const raw of lines) {
    const line = raw.trim();
    if (line.startsWith('### ')) {
      if (inUl) { out.push('</ul>'); inUl = false; }
      if (inOl) { out.push('</ol>'); inOl = false; }
      out.push(`<h4>${line.slice(4)}</h4>`);
    } else if (line.startsWith('## ')) {
      if (inUl) { out.push('</ul>'); inUl = false; }
      if (inOl) { out.push('</ol>'); inOl = false; }
      out.push(`<h3>${line.slice(3)}</h3>`);
    } else if (line.startsWith('# ')) {
      if (inUl) { out.push('</ul>'); inUl = false; }
      if (inOl) { out.push('</ol>'); inOl = false; }
      out.push(`<h3>${line.slice(2)}</h3>`);
    } else if (/^[-*] /.test(line)) {
      if (inOl) { out.push('</ol>'); inOl = false; }
      if (!inUl) { out.push('<ul>'); inUl = true; }
      out.push(`<li>${line.slice(2)}</li>`);
    } else if (/^\d+\. /.test(line)) {
      if (inUl) { out.push('</ul>'); inUl = false; }
      if (!inOl) { out.push('<ol>'); inOl = true; }
      out.push(`<li>${line.replace(/^\d+\. /, '')}</li>`);
    } else if (!line) {
      if (inUl) { out.push('</ul>'); inUl = false; }
      if (inOl) { out.push('</ol>'); inOl = false; }
      out.push('');
    } else {
      if (inUl) { out.push('</ul>'); inUl = false; }
      if (inOl) { out.push('</ol>'); inOl = false; }
      out.push(`<p>${line}</p>`);
    }
  }
  if (inUl) out.push('</ul>');
  if (inOl) out.push('</ol>');
  return out.join('\n');
}
</script>
</body>
</html>"""


# ─────────────────────────────────────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    start_ops_dashboard(
        host=os.getenv("OPS_DASHBOARD_HOST", "127.0.0.1"),
        preferred_port=_internal_ops_port(int(os.getenv("OPS_DASHBOARD_PORT", "8765"))),
        run_scheduler=os.getenv("OPS_RUN_ALL", "false").lower() == "true",
        paper_orders=os.getenv("OPS_PAPER_ORDERS", "false").lower() == "true",
    )
    return SHELL_HTML.replace("__OPS_URL__", "/ops"), 200, {'Content-Type': 'text/html; charset=utf-8'}


@app.route('/roundtable')
def roundtable():
    return HTML, 200, {'Content-Type': 'text/html; charset=utf-8'}


@app.route('/daily-report')
def daily_report_page():
    return DAILY_REPORT_HTML, 200, {'Content-Type': 'text/html; charset=utf-8'}


@app.route('/ops')
def ops_dashboard():
    ops_url = start_ops_dashboard(
        host=os.getenv("OPS_DASHBOARD_HOST", "127.0.0.1"),
        preferred_port=_internal_ops_port(int(os.getenv("OPS_DASHBOARD_PORT", "8765"))),
        run_scheduler=os.getenv("OPS_RUN_ALL", "false").lower() == "true",
        paper_orders=os.getenv("OPS_PAPER_ORDERS", "false").lower() == "true",
    )
    return _proxy_get(ops_url)


@app.route('/api/state')
def ops_state():
    ops_url = start_ops_dashboard(
        host=os.getenv("OPS_DASHBOARD_HOST", "127.0.0.1"),
        preferred_port=_internal_ops_port(int(os.getenv("OPS_DASHBOARD_PORT", "8765"))),
        run_scheduler=os.getenv("OPS_RUN_ALL", "false").lower() == "true",
        paper_orders=os.getenv("OPS_PAPER_ORDERS", "false").lower() == "true",
    )
    return _proxy_get(f"{ops_url}/api/state")


@app.route('/api/positions')
def ops_positions():
    ops_url = start_ops_dashboard(
        host=os.getenv("OPS_DASHBOARD_HOST", "127.0.0.1"),
        preferred_port=_internal_ops_port(int(os.getenv("OPS_DASHBOARD_PORT", "8765"))),
        run_scheduler=os.getenv("OPS_RUN_ALL", "false").lower() == "true",
        paper_orders=os.getenv("OPS_PAPER_ORDERS", "false").lower() == "true",
    )
    return _proxy_get(f"{ops_url}/api/positions")


@app.route('/api/daily-report-data')
def daily_report_data():
    report_date = request.args.get('date') or _today_kst()
    errors: list[str] = []

    ops_url = start_ops_dashboard(
        host=os.getenv("OPS_DASHBOARD_HOST", "127.0.0.1"),
        preferred_port=_internal_ops_port(int(os.getenv("OPS_DASHBOARD_PORT", "8765"))),
        run_scheduler=os.getenv("OPS_RUN_ALL", "false").lower() == "true",
        paper_orders=os.getenv("OPS_PAPER_ORDERS", "false").lower() == "true",
    )

    state = _fetch_json(f"{ops_url}/api/state", errors, "운영 상태")
    positions = _fetch_json(f"{ops_url}/api/positions", errors, "포지션")
    execution_report, execution_report_text = _build_execution_report(report_date, errors)

    return {
        "date": report_date,
        "state": state,
        "positions": positions,
        "execution_report": execution_report,
        "execution_report_text": execution_report_text,
        "html_reports": _html_reports_for_date(report_date),
        "errors": errors,
    }


@app.route('/report-files/<path:filename>')
def report_file(filename: str):
    reports_dir = Path(__file__).resolve().parent / "reports"
    return send_from_directory(reports_dir, filename)


@app.route('/api/kospi-top30')
def kospi_top30():
    return _kospi_top30_payload()


@app.route('/health')
def health():
    return {'status': 'ok', 'ops_dashboard_url': _ops_url}


@app.route('/api/trading/logs')
def trading_logs():
    """trading_bot.log SSE 스트리밍 — 최근 50줄 전송 후 실시간 tail"""
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trading_bot", "trading_bot.log")

    def generate():
        try:
            with open(log_path, 'r', encoding='utf-8', errors='replace') as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 8000))
                lines = f.readlines()
                for line in lines[-50:]:
                    line = line.rstrip()
                    if line:
                        yield f"data: {json.dumps({'line': line}, ensure_ascii=False)}\n\n"
                while True:
                    line = f.readline()
                    if line:
                        line = line.rstrip()
                        if line:
                            yield f"data: {json.dumps({'line': line}, ensure_ascii=False)}\n\n"
                    else:
                        time.sleep(0.5)
                        yield "data: {\"ping\":1}\n\n"
        except FileNotFoundError:
            msg = '[trading_bot.log 없음 — python main.py --auto-trading --paper-orders 로 실행하세요]'
            yield f"data: {json.dumps({'line': msg})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'line': f'[로그 스트림 오류: {e}]'})}\n\n"

    return Response(
        stream_with_context(generate()),
        content_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'},
    )


@app.route('/analyze')
def analyze():
    ticker = request.args.get('ticker', '').strip().upper()
    if not ticker:
        return 'Missing ticker', 400

    q: queue.Queue = queue.Queue()

    def run():
        try:
            from src.market.fetcher import MarketDataFetcher
            from src.analytics.metrics import compute_metrics
            from src.ai.orchestrator import ConversationOrchestrator

            _put(q, 'status', message=f'📡 {ticker} 주식 데이터 수집 중...')

            bundle = MarketDataFetcher().fetch(ticker)
            company_data = bundle.legacy_dict
            company_name = bundle.company.name

            _put(q, 'company', name=company_name, ticker=ticker)
            _put(q, 'status', message='📊 재무 지표 계산 중...')

            metrics = compute_metrics(company_data)
            _put(q, 'metrics', data=_safe_metrics(metrics))

            api_key = os.getenv('ANTHROPIC_API_KEY')
            if not api_key:
                _put(q, 'status', message='⚠️ AI 키가 없어 로컬 데모 분석을 표시합니다.')
                _run_demo_analysis(q, ticker, company_name, metrics)
                _put(q, 'done')
                return

            _put(q, 'status', message='🤖 AI 전문가 토론 시작...')

            orchestrator = ConversationOrchestrator(api_key=api_key)

            def on_agent_start(agent):
                _put(q, 'agent_start', agent={
                    'id': agent['id'],
                    'name': agent['name'],
                    'role': agent['role'],
                    'emoji': agent['emoji'],
                    'color': agent['color'],
                    'accent': agent['accent'],
                    'bg': agent['bg'],
                })

            def on_text(agent, text):
                _put(q, 'text', agent_id=agent['id'], text=text)

            def on_agent_done(agent):
                _put(q, 'agent_done', agent_id=agent['id'])

            orchestrator.run(
                ticker=ticker,
                company_data=company_data,
                metrics=metrics,
                on_agent_start=on_agent_start,
                on_text=on_text,
                on_agent_done=on_agent_done,
            )

            _put(q, 'done')

        except Exception as e:
            _put(q, 'error', message=str(e))
            _put(q, 'done')

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def generate():
        while True:
            try:
                item = q.get(timeout=180)
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                if item.get('type') == 'done':
                    break
            except queue.Empty:
                yield 'data: {"type":"error","message":"Timeout"}\n\n'
                break

    return Response(
        stream_with_context(generate()),
        content_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
            'Connection': 'keep-alive',
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _put(q: queue.Queue, type_: str, **kwargs):
    q.put({'type': type_, **kwargs})


def _proxy_get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:
            body = resp.read()
            content_type = resp.headers.get("Content-Type", "text/html; charset=utf-8")
            return Response(body, status=resp.status, content_type=content_type)
    except Exception as exc:
        return (
            f"자동매매 대시보드를 불러오지 못했습니다: {exc}",
            502,
            {"Content-Type": "text/plain; charset=utf-8"},
        )


def _today_kst() -> str:
    return datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")


def _fetch_json(url: str, errors: list[str], label: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        errors.append(f"{label} 조회 실패: {exc}")
        return {}


def _build_execution_report(report_date: str, errors: list[str]) -> tuple[dict, str]:
    try:
        from src.execution.telemetry.report import DailyExecutionReportGenerator

        report = DailyExecutionReportGenerator().generate(report_date)
        return json.loads(report.to_json()), report.to_text()
    except Exception as exc:
        errors.append(f"체결 리포트 생성 실패: {exc}")
        return {}, ""


def _html_reports_for_date(report_date: str) -> list[dict]:
    reports_dir = Path(__file__).resolve().parent / "reports"
    if not reports_dir.exists():
        return []

    compact = report_date.replace("-", "")
    matches: dict[Path, None] = {}
    for pattern in (f"*{compact}*.html", f"*{report_date}*.html"):
        for path in reports_dir.rglob(pattern):
            if path.is_file():
                matches[path] = None

    reports = []
    for path in sorted(matches, key=lambda p: p.stat().st_mtime, reverse=True):
        rel = path.relative_to(reports_dir)
        reports.append({
            "name": str(rel),
            "url": "/report-files/" + str(rel).replace(os.sep, "/"),
            "modified_at": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
        })
    return reports


def _kospi_top30_payload() -> dict:
    global _kospi_top30_cache, _kospi_top30_cache_at
    now = time.time()
    if _kospi_top30_cache and now - _kospi_top30_cache_at < 300:
        return _kospi_top30_cache

    try:
        payload = _load_kospi_top30_from_pykrx()
    except Exception as exc:
        try:
            payload = _load_kospi_top30_from_kis()
            payload["warning"] = f"pykrx 실패 후 KIS 사용: {exc}"
        except Exception as kis_exc:
            payload = {
                "source": "fallback",
                "as_of": None,
                "warning": f"pykrx 실패: {exc} / KIS 실패: {kis_exc}",
                "items": [
                    {
                        "rank": idx,
                        "ticker": ticker,
                        "name": name,
                        "change_rate": None,
                        "market_cap": None,
                        "close": None,
                    }
                    for idx, (ticker, name) in enumerate(_KOSPI_TOP30_FALLBACK, start=1)
                ],
            }

    _kospi_top30_cache = payload
    _kospi_top30_cache_at = now
    return payload


def _load_kospi_top30_from_pykrx() -> dict:
    from pykrx import stock

    last_error: Exception | None = None
    for offset in range(0, 10):
        target = date.today() - timedelta(days=offset)
        if target.weekday() >= 5:
            continue
        day = target.strftime("%Y%m%d")
        try:
            cap = stock.get_market_cap_by_ticker(day, market="KOSPI")
            ohlcv = stock.get_market_ohlcv_by_ticker(day, market="KOSPI")
        except Exception as exc:
            last_error = exc
            continue
        if cap is None or cap.empty:
            continue

        cap_col = "시가총액" if "시가총액" in cap.columns else None
        if not cap_col:
            raise ValueError("시가총액 컬럼을 찾지 못했습니다.")

        ranked = cap.sort_values(cap_col, ascending=False).head(30)
        items = []
        for rank, ticker in enumerate(ranked.index.astype(str), start=1):
            close = _safe_num(ranked.loc[ticker].get("종가"))
            change = None
            if ohlcv is not None and not ohlcv.empty and ticker in ohlcv.index:
                row = ohlcv.loc[ticker]
                close = _safe_num(row.get("종가")) or close
                change = _safe_num(row.get("등락률"))
            items.append({
                "rank": rank,
                "ticker": ticker,
                "name": stock.get_market_ticker_name(ticker) or ticker,
                "change_rate": change,
                "market_cap": _safe_num(ranked.loc[ticker].get(cap_col)),
                "close": close,
            })
        if items:
            return {"source": "pykrx", "as_of": day, "items": items}

    raise RuntimeError(f"KOSPI 시총 데이터 조회 실패: {last_error or '데이터 없음'}")


def _load_kospi_top30_from_kis() -> dict:
    trading_dir = os.path.join(os.path.dirname(__file__), "trading_bot")
    py = _trading_python(trading_dir)
    code = r"""
import json
from config import cfg
from src.api.kis_client import KISClient

cfg.validate()
kis = KISClient(cfg.APP_KEY, cfg.APP_SECRET, cfg.ACCOUNT_NO, is_paper=cfg.IS_PAPER)
rows = kis.get_market_cap_ranking(top_n=30)
items = []
for idx, row in enumerate(rows[:30], start=1):
    ticker = str(row.get("mksc_shrn_iscd") or row.get("stck_shrn_iscd") or row.get("pdno") or "").strip()
    if not ticker:
        continue
    name = str(row.get("hts_kor_isnm") or row.get("prdt_name") or row.get("kor_isnm") or ticker).strip()
    change = row.get("prdy_ctrt") or row.get("stck_prdy_ctrt") or row.get("rate") or row.get("prdy_vrss_sign_rate")
    close = row.get("stck_prpr") or row.get("stck_clpr") or row.get("now_prpr")
    market_cap = row.get("mksc") or row.get("avls") or row.get("market_cap")
    try:
        change = float(str(change).replace(",", "")) if change not in (None, "") else None
    except Exception:
        change = None
    try:
        close = float(str(close).replace(",", "")) if close not in (None, "") else None
    except Exception:
        close = None
    try:
        market_cap = float(str(market_cap).replace(",", "")) if market_cap not in (None, "") else None
    except Exception:
        market_cap = None
    items.append({
        "rank": idx,
        "ticker": ticker,
        "name": name,
        "change_rate": change,
        "market_cap": market_cap,
        "close": close,
    })
print(json.dumps({"source": "kis", "as_of": None, "items": items}, ensure_ascii=False))
"""
    result = subprocess.run(
        [py, "-c", code],
        cwd=trading_dir,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError(result.stderr.strip() or "KIS 랭킹 응답 없음")
    payload = json.loads(lines[-1])
    if not payload.get("items"):
        raise RuntimeError("KIS 랭킹 결과가 비어 있습니다.")
    return payload


def _safe_num(value):
    try:
        if value is None:
            return None
        return float(value)
    except Exception:
        return None


def _safe_metrics(m: dict) -> dict:
    result = {}
    for k, v in m.items():
        if v is None or isinstance(v, (str, int, float, bool)):
            result[k] = v
        elif isinstance(v, dict):
            result[k] = {str(kk): (float(vv) if isinstance(vv, (int, float)) else str(vv))
                         for kk, vv in v.items()}
        else:
            try:
                result[k] = float(v)
            except Exception:
                result[k] = str(v)
    return result


def _run_demo_analysis(q: queue.Queue, ticker: str, company_name: str, metrics: dict) -> None:
    demo_agents = [
        {"id": "korean_analyst", "name": "한국주식 애널리스트", "role": "Korean Equity Research", "emoji": "📊", "color": "#2563eb", "accent": "#3b82f6", "bg": "rgba(37,99,235,.14)"},
        {"id": "momentum_trader", "name": "모멘텀 트레이더", "role": "High-Risk Momentum", "emoji": "⚡", "color": "#dc2626", "accent": "#ef4444", "bg": "rgba(220,38,38,.12)"},
        {"id": "value_investor", "name": "장기 가치투자자", "role": "Conservative Value", "emoji": "🛡️", "color": "#0d9488", "accent": "#14b8a6", "bg": "rgba(13,148,136,.12)"},
        {"id": "macro_economist", "name": "거시경제 박사", "role": "Macro Economist", "emoji": "🌐", "color": "#7c3aed", "accent": "#8b5cf6", "bg": "rgba(124,58,237,.12)"},
        {"id": "behavioral_expert", "name": "행동경제학 전문가", "role": "Behavioral Finance", "emoji": "🧠", "color": "#b45309", "accent": "#f59e0b", "bg": "rgba(180,83,9,.12)"},
        {"id": "portfolio_manager", "name": "기관 포트폴리오 매니저", "role": "Portfolio Manager", "emoji": "⚖️", "color": "#047857", "accent": "#10b981", "bg": "rgba(4,120,87,.12)"},
        {"id": "ai_modeling_phd", "name": "AI 모델링 박사", "role": "Model Risk & Validation", "emoji": "🎓", "color": "#1d4ed8", "accent": "#60a5fa", "bg": "rgba(29,78,216,.12)"},
        {"id": "investment_business_partner", "name": "투자사업·컴플라이언스 파트너", "role": "Product & Compliance", "emoji": "🏛️", "color": "#c2410c", "accent": "#f97316", "bg": "rgba(194,65,12,.12)"},
    ]

    _put(q, 'status', message='🤖 데모 분석을 생성 중...')
    for agent in demo_agents:
        _put(q, 'agent_start', agent=agent)
        text = _demo_narrative(agent["id"], ticker, company_name, metrics)
        _put(q, 'text', agent_id=agent["id"], text=text)
        _put(q, 'agent_done', agent_id=agent["id"])


def _demo_narrative(agent_id: str, ticker: str, company_name: str, metrics: dict) -> str:
    price = metrics.get("current_price")
    pe = metrics.get("pe_ratio")
    pb = metrics.get("pb_ratio")
    sector = metrics.get("sector", "N/A")
    risk_note = "데이터 부족으로 보수적 판단" if not price else "현재가와 밸류에이션을 함께 봄"

    base = {
        "korean_analyst": f"<판단><신호>HOLD</신호><확신도>58</확신도><리스크>4.8</리스크><시간프레임>MEDIUM</시간프레임><최대비중>4.0</최대비중></판단><핵심근거>- 섹터: {sector}\n- {company_name}({ticker})의 가격과 밸류에이션을 점검\n- {risk_note}</핵심근거><반대시나리오>- 실적 추정치가 꺾이면 재평가 가능\n- 시장 변동성 확대 시 멀티플 압축 가능</반대시나리오><불확실요인>- 확정 공시와 실시간 수급 데이터는 없음</불확실요인><분석>펀더멘털과 멀티플을 함께 보되, 단기 추세보다 데이터 신뢰성을 우선한다.</분석>",
        "momentum_trader": f"<판단><신호>BUY</신호><확신도>61</확신도><리스크>7.4</리스크><시간프레임>SHORT</시간프레임><최대비중>6.0</최대비중></판단><핵심근거>- 변동성 확대 시 단기 트레이딩 기회 존재\n- 가격이 정리되면 추세 진입 여지\n- 단기 재료 소화 여부가 핵심</핵심근거><반대시나리오>- 장중 급락/급등 시 손절 위험\n- 유동성 약하면 기대수익 훼손</반대시나리오><불확실요인>- 실시간 호가와 수급이 없어 진입 품질 제한</불확실요인><분석>공격적 관점에서는 손익비가 나쁘지 않다. 다만 체결 품질 없이는 실제 진입을 강하게 밀기 어렵다.</분석>",
        "value_investor": f"<판단><신호>HOLD</신호><확신도>66</확신도><리스크>3.9</리스크><시간프레임>LONG</시간프레임><최대비중>2.5</최대비중></판단><핵심근거>- 방어적 관점에서 과도한 확신은 금물\n- {company_name}의 기본 체력 확인 필요\n- 배당/현금흐름 정보는 추가 검증 대상</핵심근거><반대시나리오>- 방어주 성격이 확인되면 비중 확대 가능\n- 밸류에이션이 더 낮아지면 매력 개선</반대시나리오><불확실요인>- 현금흐름과 업종 방어력의 최신 검증 부족</불확실요인><분석>원금 보존 관점에서는 아직 보수적이다. 확실한 데이터가 보일 때까지 대기한다.</분석>",
        "macro_economist": f"<판단><신호>NO_SIGNAL</신호><확신도>44</확신도><리스크>5.8</리스크><시간프레임>MEDIUM</시간프레임><최대비중>0.0</최대비중></판단><핵심근거>- 금리, 환율, 유동성의 방향성이 불명확\n- 개별 종목보다는 거시 regime 우선\n- 데이터는 있으나 해석의 분산이 큼</핵심근거><반대시나리오>- 매크로 완화가 확인되면 재평가 가능\n- 실적 서프라이즈가 거시를 상쇄할 수 있음</반대시나리오><불확실요인>- 국내외 정책 이벤트 미반영</불확실요인><분석>거시 프레임이 정리되기 전에는 단정하지 않는다. 지금은 판단 보류가 합리적이다.</분석>",
        "behavioral_expert": f"<판단><신호>HOLD</신호><확신도>54</확신도><리스크>5.7</리스크><시간프레임>SHORT</시간프레임><최대비중>2.0</최대비중></판단><핵심근거>- 시장 심리와 과열/공포 정도 확인 필요\n- 단기 투자자 편향이 가격을 왜곡할 수 있음\n- 앞선 의견의 확증편향을 점검</핵심근거><반대시나리오>- 패닉셀 이후 반등 가능\n- FOMO 구간이면 추격 매수 위험</반대시나리오><불확실요인>- 실시간 수급과 뉴스 반응 데이터 부족</불확실요인><분석>행동경제학 관점에서는 투자자가 지금 무엇을 과신하는지 확인해야 한다. 심리 편향이 크면 좋은 데이터도 잘못 해석될 수 있다.</분석>",
        "portfolio_manager": f"<판단><신호>HOLD</신호><확신도>57</확신도><리스크>4.4</리스크><시간프레임>MEDIUM</시간프레임><최대비중>3.5</최대비중></판단><핵심근거>- 포트폴리오 내 상관관계와 자리 배분이 중요\n- 단일 종목보다 분산과 노출이 우선\n- 현재는 조심스러운 관찰 구간</핵심근거><반대시나리오>- 섹터 내 분산이 가능하면 채택 여지\n- 리스크 엔진이 허용하면 소규모 진입 가능</반대시나리오><불확실요인>- 기존 포트폴리오 정보 부재</불확실요인><분석>좋은 종목보다 좋은 포트폴리오가 더 중요하다. 지금 정보만으로는 과도한 비중을 정당화하기 어렵다.</분석>",
        "ai_modeling_phd": f"<판단><신호>NO_SIGNAL</신호><확신도>72</확신도><리스크>7.1</리스크><시간프레임>MEDIUM</시간프레임><최대비중>0.0</최대비중></판단><핵심근거>- AI 판단 근거는 입력 데이터와 연결되어야 함\n- 미제공 뉴스/재무 수치 생성 금지\n- 실전 전 모델 변경 이력과 감사 로그 필요</핵심근거><반대시나리오>- 데이터 스냅샷과 회귀검증이 있으면 신뢰도 개선\n- 모의투자 누적 검증 후 실전 전환 가능</반대시나리오><불확실요인>- 모델 버전별 성능 차이와 데이터 품질</불확실요인><분석>AI 박사 관점에서는 매수 신호보다 검증 가능성이 먼저다. 설명할 수 없거나 재현할 수 없는 판단은 사업화된 자동매매에 넣으면 안 된다.</분석>",
        "investment_business_partner": f"<판단><신호>HOLD</신호><확신도>59</확신도><리스크>6.2</리스크><시간프레임>MEDIUM</시간프레임><최대비중>1.0</최대비중></판단><핵심근거>- 고객 적합성, 손실 고지, 데이터 권리 확인 필요\n- 수수료·세금·슬리피지 반영 후 기대값 검증 필요\n- 장애 대응과 주문 중단 절차가 사업 전제</핵심근거><반대시나리오>- 내부 모의운용과 감사 로그가 충분하면 서비스화 가능\n- 실전 주문 가드가 없으면 사업 리스크 확대</반대시나리오><불확실요인>- 규제 해석과 고객 책임 구조</불확실요인><분석>사업화 관점에서는 좋은 전략보다 안전하게 설명하고 멈출 수 있는 전략이 우선이다. 투자자에게 오해될 수 있는 화면과 문구는 매수 판단 자체의 리스크로 본다.</분석>",
    }
    return base.get(agent_id, "<판단><신호>NO_SIGNAL</신호><확신도>0</확신도><리스크>10</리스크><시간프레임>MEDIUM</시간프레임><최대비중>0.0</최대비중></판단><핵심근거>- 데모 데이터</핵심근거><반대시나리오>- 없음</반대시나리오><불확실요인>- 없음</불확실요인><분석>데모 분석입니다.</분석>")


# ─────────────────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    host = os.getenv('HOST', '127.0.0.1')
    port = int(os.getenv('PORT', 8080))
    start_ops_dashboard(
        host=os.getenv("OPS_DASHBOARD_HOST", "127.0.0.1"),
        preferred_port=_internal_ops_port(int(os.getenv("OPS_DASHBOARD_PORT", "8765"))),
        run_scheduler=os.getenv("OPS_RUN_ALL", "false").lower() == "true",
        paper_orders=os.getenv("OPS_PAPER_ORDERS", "false").lower() == "true",
    )
    print()
    print('═' * 52)
    print('  StockPredict — 통합 웹 서버')
    print(f'  통합 UI: http://localhost:{port}')
    print(f'  자동매매 대시보드: http://localhost:{port}/ops')
    print('═' * 52)
    print()
    ensure_fixed_local_port(host, port)
    app.run(debug=False, threaded=True, host=host, port=port)
