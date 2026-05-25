"""Dashboard renderer — production-quality operator fintech UI."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from src.dashboard.state import build_dashboard_state


def render_dashboard(state: dict[str, Any]) -> str:
    state_json = json.dumps(state, ensure_ascii=False)
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>StockPredict — 자동매매 운영 대시보드</title>
<style>
/* ════════════════════════════════════════════════════════════════
   DESIGN TOKENS
════════════════════════════════════════════════════════════════ */
:root {{
  color-scheme: dark;
  --bg:         #050d1a;
  --surface:    #0d1829;
  --surface2:   #111f33;
  --surface3:   #162640;
  --border:     #1e3a5f;
  --border2:    #243d5f;
  --text:       #e2eaf6;
  --text2:      #c1d0e8;
  --muted:      #6b84a8;
  --muted2:     #4a6080;

  --blue:       #3b82f6;
  --blue-dim:   rgba(59,130,246,.12);
  --blue-glow:  rgba(59,130,246,.3);
  --green:      #10b981;
  --green-dim:  rgba(16,185,129,.12);
  --red:        #ef4444;
  --red-dim:    rgba(239,68,68,.12);
  --amber:      #f59e0b;
  --amber-dim:  rgba(245,158,11,.12);
  --purple:     #a78bfa;

  --bull:       #10b981;
  --bear:       #ef4444;
  --sideways:   #f59e0b;
  --unknown:    #6b84a8;

  --radius-sm:  8px;
  --radius-md:  12px;
  --shadow-card: 0 1px 3px rgba(0,0,0,.4), 0 8px 24px rgba(0,0,0,.2);
  --transition:  all 0.2s ease;
}}

body[data-theme="light"] {{
  color-scheme: light;
  --bg:         #f5f7fb;
  --surface:    #ffffff;
  --surface2:   #f8fafc;
  --surface3:   #eef4ff;
  --border:     #d9e3f0;
  --border2:    #b9cbe3;
  --text:       #172033;
  --text2:      #334155;
  --muted:      #64748b;
  --muted2:     #94a3b8;
  --blue:       #2563eb;
  --blue-dim:   rgba(37,99,235,.10);
  --blue-glow:  rgba(37,99,235,.20);
  --green:      #059669;
  --green-dim:  rgba(5,150,105,.10);
  --red:        #dc2626;
  --red-dim:    rgba(220,38,38,.10);
  --amber:      #d97706;
  --amber-dim:  rgba(217,119,6,.12);
  --purple:     #7c3aed;
  --bull:       #059669;
  --bear:       #dc2626;
  --sideways:   #d97706;
  --unknown:    #64748b;
  --shadow-card: 0 1px 2px rgba(15,23,42,.05), 0 12px 28px rgba(15,23,42,.08);
}}

/* ════════════════════════════════════════════════════════════════
   RESET + BASE
════════════════════════════════════════════════════════════════ */
*, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
html {{ scroll-behavior: smooth; }}
body {{
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", BlinkMacSystemFont, "Segoe UI", sans-serif;
  font-size: 14px;
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
}}

/* ════════════════════════════════════════════════════════════════
   KEYFRAMES
════════════════════════════════════════════════════════════════ */
@keyframes pulse {{
  0%, 100% {{ opacity: 1; }}
  50%       {{ opacity: .35; }}
}}
@keyframes pulse-ring {{
  0%   {{ opacity: 1; transform: scale(1); }}
  100% {{ opacity: 0; transform: scale(2.2); }}
}}
@keyframes fadeUp {{
  from {{ opacity: 0; transform: translateY(10px); }}
  to   {{ opacity: 1; transform: translateY(0); }}
}}
@keyframes shimmer {{
  0%   {{ background-position: -400px 0; }}
  100% {{ background-position:  400px 0; }}
}}

/* ════════════════════════════════════════════════════════════════
   GLASSMORPHISM HEADER
════════════════════════════════════════════════════════════════ */
.header {{
  background: rgba(5, 13, 26, 0.85);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border-bottom: 1px solid var(--border);
  padding: 0 28px;
  height: 64px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  position: sticky;
  top: 0;
  z-index: 200;
}}
body[data-theme="light"] .header {{
  background: rgba(255, 255, 255, 0.88);
  box-shadow: 0 1px 0 rgba(15,23,42,.04);
}}

.brand {{
  display: flex;
  align-items: center;
  gap: 10px;
}}
.brand-mark {{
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
  box-shadow: 0 0 0 1px rgba(59,130,246,.4), 0 4px 12px rgba(59,130,246,.25);
  flex-shrink: 0;
}}
.brand-info {{}}
.brand-name {{
  font-size: 15px;
  font-weight: 800;
  color: #fff;
  letter-spacing: -0.3px;
}}
body[data-theme="light"] .brand-name {{ color: var(--text); }}
.brand-tag {{
  font-size: 11px;
  color: var(--muted);
  margin-top: 1px;
}}

.header-right {{
  display: flex;
  align-items: center;
  gap: 12px;
}}
.header-regime {{ flex-shrink: 0; }}

.live-badge {{
  display: flex;
  align-items: center;
  gap: 7px;
  border: 1px solid rgba(16,185,129,.3);
  background: rgba(16,185,129,.08);
  border-radius: 20px;
  padding: 6px 13px;
  font-size: 12px;
  font-weight: 600;
  color: #34d399;
}}
body[data-theme="light"] .live-badge {{ color: var(--green); }}

.theme-toggle {{
  border: 1px solid var(--border);
  background: var(--surface2);
  color: var(--text2);
  border-radius: 999px;
  padding: 7px 12px;
  font: inherit;
  font-size: 12px;
  font-weight: 800;
  cursor: pointer;
  transition: var(--transition);
  white-space: nowrap;
}}
.theme-toggle:hover {{
  border-color: var(--blue);
  color: var(--text);
  background: var(--blue-dim);
}}
.live-dot {{
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--green);
  position: relative;
}}
.live-dot::after {{
  content: '';
  position: absolute;
  inset: -3px;
  border-radius: 50%;
  border: 2px solid var(--green);
  animation: pulse-ring 1.6s ease-out infinite;
}}

/* ════════════════════════════════════════════════════════════════
   HERO STATS BAR
════════════════════════════════════════════════════════════════ */
.hero {{
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  padding: 20px 28px;
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 16px;
}}
.hero-card {{
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 18px 20px;
  box-shadow: var(--shadow-card);
  transition: var(--transition);
  position: relative;
  overflow: hidden;
}}
.hero-card::before {{
  content: '';
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 2px;
  background: linear-gradient(90deg, var(--blue), transparent);
  opacity: .6;
}}
.hero-card:hover {{
  border-color: var(--border2);
  transform: translateY(-1px);
}}
.hc-label {{
  font-size: 11px;
  font-weight: 700;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.8px;
  margin-bottom: 10px;
}}
.hc-value {{
  font-size: 26px;
  font-weight: 800;
  line-height: 1.1;
  letter-spacing: -1px;
  color: #fff;
}}
body[data-theme="light"] .hc-value {{ color: var(--text); }}
.hc-hint {{
  font-size: 11px;
  color: var(--muted);
  margin-top: 8px;
  line-height: 1.5;
}}

/* ════════════════════════════════════════════════════════════════
   BODY LAYOUT
════════════════════════════════════════════════════════════════ */
.layout {{
  display: grid;
  grid-template-columns: 340px 1fr;
  gap: 20px;
  padding: 24px 28px 60px;
  max-width: 1440px;
  margin: 0 auto;
}}

/* ════════════════════════════════════════════════════════════════
   CARD SYSTEM
════════════════════════════════════════════════════════════════ */
.card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
  margin-bottom: 16px;
  box-shadow: var(--shadow-card);
  transition: var(--transition);
}}
.card:last-child {{ margin-bottom: 0; }}
.card:hover {{ border-color: var(--border2); }}

.card-head {{
  background: var(--surface2);
  padding: 13px 18px;
  display: flex;
  align-items: center;
  gap: 10px;
  border-bottom: 1px solid var(--border);
}}
.card-head .icon {{ font-size: 16px; flex-shrink: 0; }}
.card-head h3 {{ font-size: 13px; font-weight: 700; color: #fff; flex: 1; }}
body[data-theme="light"] .card-head h3 {{ color: var(--text); }}
.card-head .desc {{ font-size: 11px; color: var(--muted); white-space: nowrap; }}
.card-body {{ padding: 16px 18px; }}

/* ════════════════════════════════════════════════════════════════
   DATA ROW
════════════════════════════════════════════════════════════════ */
.row {{
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  padding: 10px 0;
  border-bottom: 1px solid rgba(30,58,95,.5);
  font-size: 13px;
  gap: 12px;
}}
.row:last-child {{ border-bottom: 0; }}
.row-left {{ flex: 1; min-width: 0; }}
.row-label {{ color: var(--muted); font-size: 12px; }}
.row-explain {{ font-size: 11px; color: var(--muted2); margin-top: 2px; line-height: 1.45; }}
.row-val {{ font-weight: 700; text-align: right; flex-shrink: 0; }}

/* ════════════════════════════════════════════════════════════════
   REGIME BADGE
════════════════════════════════════════════════════════════════ */
.regime {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 14px;
  border-radius: 20px;
  font-weight: 700;
  font-size: 13px;
  letter-spacing: -0.2px;
}}
.regime-BULL    {{ background: rgba(16,185,129,.15);  color: var(--bull);     border: 1px solid rgba(16,185,129,.35); }}
.regime-BEAR    {{ background: rgba(239,68,68,.15);   color: var(--bear);     border: 1px solid rgba(239,68,68,.35);  }}
.regime-SIDEWAYS{{ background: rgba(245,158,11,.15);  color: var(--sideways); border: 1px solid rgba(245,158,11,.35); }}
.regime-UNKNOWN {{ background: rgba(107,132,168,.1);  color: var(--unknown);  border: 1px solid rgba(107,132,168,.25);}}

/* Regime icon */
.regime-BULL::before    {{ content: '▲ '; }}
.regime-BEAR::before    {{ content: '▼ '; }}
.regime-SIDEWAYS::before{{ content: '━ '; }}
.regime-UNKNOWN::before {{ content: '? '; }}

/* ════════════════════════════════════════════════════════════════
   TRAFFIC LIGHT INDICATORS
════════════════════════════════════════════════════════════════ */
.tl {{
  display: inline-block;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  flex-shrink: 0;
  vertical-align: middle;
}}
.tl-green  {{ background: var(--green);  box-shadow: 0 0 6px var(--green);  }}
.tl-red    {{ background: var(--red);    box-shadow: 0 0 6px var(--red);    }}
.tl-yellow {{ background: var(--amber);  box-shadow: 0 0 6px var(--amber);  }}
.tl-gray   {{ background: var(--muted2); }}

/* ════════════════════════════════════════════════════════════════
   EXPLAIN / WARN BOXES
════════════════════════════════════════════════════════════════ */
.info-box {{
  background: var(--blue-dim);
  border: 1px solid rgba(59,130,246,.2);
  border-radius: var(--radius-sm);
  padding: 12px 14px;
  font-size: 12px;
  color: #93c5fd;
  margin-top: 12px;
  line-height: 1.7;
}}
body[data-theme="light"] .info-box {{ color: #1d4ed8; }}
.warn-box {{
  background: var(--amber-dim);
  border: 1px solid rgba(245,158,11,.25);
  border-radius: var(--radius-sm);
  padding: 12px 14px;
  font-size: 12px;
  color: #fbbf24;
  margin-top: 12px;
  line-height: 1.7;
}}
body[data-theme="light"] .warn-box {{ color: #92400e; }}
.success-box {{
  background: var(--green-dim);
  border: 1px solid rgba(16,185,129,.25);
  border-radius: var(--radius-sm);
  padding: 12px 14px;
  font-size: 12px;
  color: #34d399;
  margin-top: 12px;
  line-height: 1.7;
}}
body[data-theme="light"] .success-box {{ color: #047857; }}
.error-box {{
  background: var(--red-dim);
  border: 1px solid rgba(239,68,68,.25);
  border-radius: var(--radius-sm);
  padding: 12px 14px;
  font-size: 12px;
  color: #fca5a5;
  margin-top: 12px;
  line-height: 1.7;
}}
body[data-theme="light"] .error-box {{ color: #b91c1c; }}

/* ════════════════════════════════════════════════════════════════
   P&L
════════════════════════════════════════════════════════════════ */
.pos {{ color: var(--green); font-weight: 700; }}
.neg {{ color: var(--red);   font-weight: 700; }}

/* ════════════════════════════════════════════════════════════════
   PROGRESS BAR
════════════════════════════════════════════════════════════════ */
.bar-track {{
  background: rgba(148,163,184,.18);
  border-radius: 4px;
  height: 6px;
  overflow: hidden;
  margin-top: 6px;
}}
.bar-fill {{
  height: 100%;
  border-radius: 4px;
  transition: width .4s ease;
}}

/* ════════════════════════════════════════════════════════════════
   TRADE TABLE
════════════════════════════════════════════════════════════════ */
.trade-table {{
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}}
.trade-table th {{
  text-align: left;
  color: var(--muted);
  font-weight: 600;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  font-size: 11px;
  letter-spacing: 0.3px;
  text-transform: uppercase;
}}
.trade-table td {{
  padding: 10px 10px;
  border-bottom: 1px solid rgba(30,58,95,.4);
  color: var(--text2);
}}
.trade-table tr:last-child td {{ border-bottom: 0; }}
.trade-table tr:hover td {{ background: rgba(59,130,246,.04); }}

/* ════════════════════════════════════════════════════════════════
   EVENT LOG
════════════════════════════════════════════════════════════════ */
.log-wrap {{
  background: #020810;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  max-height: 360px;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--border) transparent;
}}
body[data-theme="light"] .log-wrap {{ background: #f8fafc; }}
.log-wrap::-webkit-scrollbar {{ width: 4px; }}
.log-wrap::-webkit-scrollbar-track {{ background: transparent; }}
.log-wrap::-webkit-scrollbar-thumb {{ background: var(--border); border-radius: 4px; }}

.log-entry {{
  display: grid;
  grid-template-columns: 140px 160px 1fr;
  gap: 0;
  padding: 7px 14px;
  border-bottom: 1px solid rgba(30,58,95,.3);
  font-family: ui-monospace, "SF Mono", Menlo, monospace;
  font-size: 11.5px;
  line-height: 1.5;
  transition: background .1s;
}}
.log-entry:last-child {{ border-bottom: 0; }}
.log-entry:hover {{ background: rgba(59,130,246,.06); }}
.log-time  {{ color: var(--muted2); }}
.log-type  {{ color: var(--blue); font-weight: 700; }}
.log-type.warn  {{ color: var(--amber); }}
.log-type.error {{ color: var(--red); }}
.log-payload   {{ color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.log-empty {{
  padding: 28px 16px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
  font-family: inherit;
}}

/* ════════════════════════════════════════════════════════════════
   WORKFLOW STEPS
════════════════════════════════════════════════════════════════ */
.step {{
  display: flex;
  gap: 14px;
  padding: 14px 0;
  border-bottom: 1px solid rgba(30,58,95,.4);
  animation: fadeUp .3s ease;
}}
.step:last-child {{ border-bottom: 0; }}
.step-num {{
  width: 30px;
  height: 30px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: 800;
  flex-shrink: 0;
  color: #fff;
}}
.step-num.done    {{ background: var(--green); box-shadow: 0 0 10px rgba(16,185,129,.3); }}
.step-num.active  {{ background: var(--blue);  box-shadow: 0 0 10px rgba(59,130,246,.3); }}
.step-num.waiting {{ background: var(--surface3); color: var(--muted); }}
.step-body strong {{ display: block; font-size: 13px; color: #fff; margin-bottom: 4px; }}
body[data-theme="light"] .step-body strong {{ color: var(--text); }}
.step-body span   {{ font-size: 12px; color: var(--muted); line-height: 1.5; }}
.step-badge {{
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 10px;
  margin-left: 8px;
  vertical-align: middle;
}}
.step-badge.done    {{ background: var(--green-dim);  color: #34d399; }}
.step-badge.active  {{ background: var(--blue-dim);   color: #60a5fa; }}
.step-badge.waiting {{ background: rgba(255,255,255,.05); color: var(--muted); }}
body[data-theme="light"] .step-badge.waiting {{ background: rgba(100,116,139,.10); }}

/* ════════════════════════════════════════════════════════════════
   RISK ITEMS
════════════════════════════════════════════════════════════════ */
.risk-item {{
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 0;
  border-bottom: 1px solid rgba(30,58,95,.4);
}}
.risk-item:last-child {{ border-bottom: 0; }}
.risk-icon {{ font-size: 18px; flex-shrink: 0; width: 28px; text-align: center; }}
.risk-info {{ flex: 1; min-width: 0; }}
.risk-info strong {{ font-size: 13px; color: #fff; display: block; margin-bottom: 2px; }}
body[data-theme="light"] .risk-info strong {{ color: var(--text); }}
.risk-info span   {{ font-size: 11px; color: var(--muted); line-height: 1.4; }}
.risk-status {{ flex-shrink: 0; }}
.triggered-badge {{
  font-size: 11px;
  font-weight: 700;
  color: var(--red);
  background: var(--red-dim);
  border: 1px solid rgba(239,68,68,.3);
  border-radius: 8px;
  padding: 3px 9px;
}}
.ok-badge {{
  font-size: 11px;
  font-weight: 600;
  color: var(--green);
}}

/* ════════════════════════════════════════════════════════════════
   ROLE GRID (AI Governance)
════════════════════════════════════════════════════════════════ */
.role-grid {{
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 10px;
  margin-top: 12px;
}}
.role-chip {{
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 12px 14px;
  transition: var(--transition);
}}
.role-chip:hover {{ border-color: var(--border2); }}
.role-chip strong {{ display: block; font-size: 12px; color: #fff; margin-bottom: 4px; }}
body[data-theme="light"] .role-chip strong {{ color: var(--text); }}
.role-chip span   {{ display: block; font-size: 11px; color: var(--muted); line-height: 1.5; }}

/* ════════════════════════════════════════════════════════════════
   SPARKLINE SVG
════════════════════════════════════════════════════════════════ */
.sparkline-wrap {{
  background: rgba(0,0,0,.25);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 8px 4px 4px;
  margin-top: 12px;
}}
body[data-theme="light"] .sparkline-wrap {{ background: #f8fafc; }}
.sparkline {{ width: 100%; height: 64px; display: block; }}

/* ════════════════════════════════════════════════════════════════
   KIS CONNECTION CARD
════════════════════════════════════════════════════════════════ */
.kis-status-row {{
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 16px 0;
  border-bottom: 1px solid rgba(30,58,95,.4);
}}
.kis-status-row:last-child {{ border-bottom: 0; }}
.kis-icon {{ font-size: 24px; flex-shrink: 0; }}
.kis-info {{ flex: 1; }}
.kis-info strong {{ font-size: 14px; color: #fff; display: block; margin-bottom: 3px; }}
body[data-theme="light"] .kis-info strong {{ color: var(--text); }}
.kis-info span   {{ font-size: 12px; color: var(--muted); }}
.kis-state {{
  font-size: 13px;
  font-weight: 700;
  flex-shrink: 0;
}}

/* ════════════════════════════════════════════════════════════════
   AI COMMITTEE SIGNAL
════════════════════════════════════════════════════════════════ */
.signal-header {{
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px 0 16px;
  border-bottom: 1px solid rgba(30,58,95,.4);
  margin-bottom: 12px;
}}
.signal-badge {{
  font-size: 22px;
  font-weight: 800;
  padding: 6px 16px;
  border-radius: var(--radius-sm);
  letter-spacing: -0.5px;
}}
.signal-meta {{ flex: 1; }}
.signal-meta .ticker-name {{ font-size: 15px; font-weight: 700; color: #fff; }}
body[data-theme="light"] .signal-meta .ticker-name {{ color: var(--text); }}
.signal-meta .signal-detail {{ font-size: 12px; color: var(--muted); margin-top: 3px; }}

.agent-opinion {{
  border-left: 3px solid;
  padding: 10px 14px;
  margin-bottom: 8px;
  background: rgba(59,130,246,.04);
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
  transition: var(--transition);
}}
.agent-opinion:hover {{ background: rgba(59,130,246,.08); }}
.agent-opinion:last-child {{ margin-bottom: 0; }}
.agent-opinion-header {{
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}}
.agent-opinion-name {{ font-size: 12px; font-weight: 700; color: var(--text); }}
.agent-opinion-signal {{
  font-size: 11px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 6px;
}}
.agent-opinion-narrative {{ font-size: 11px; color: var(--muted); line-height: 1.55; }}

/* ════════════════════════════════════════════════════════════════
   ACCOUNT TABS
════════════════════════════════════════════════════════════════ */
.tab-bar {{
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  padding: 0 28px;
  display: flex;
  gap: 0;
}}
.tab-btn {{
  padding: 13px 20px;
  font-size: 13px;
  font-weight: 700;
  color: var(--muted);
  border: none;
  background: transparent;
  cursor: pointer;
  border-bottom: 3px solid transparent;
  transition: var(--transition);
  display: flex;
  align-items: center;
  gap: 8px;
  letter-spacing: -0.2px;
}}
.tab-btn:hover {{ color: var(--text); }}
.tab-btn.active {{ color: #fff; border-bottom-color: var(--blue); }}
body[data-theme="light"] .tab-btn.active {{ color: var(--blue); }}
.tab-badge {{
  font-size: 10px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 10px;
}}
.tab-badge-paper {{ background: rgba(245,158,11,.2); color: var(--amber); }}
.tab-badge-real  {{ background: rgba(239,68,68,.15); color: var(--red); }}
.tab-badge-off   {{ background: rgba(107,132,168,.15); color: var(--muted); }}

/* ════════════════════════════════════════════════════════════════
   DASHBOARD SECTION TABS
════════════════════════════════════════════════════════════════ */
.section-tabs {{
  position: sticky;
  top: 64px;
  z-index: 120;
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 14px;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: color-mix(in srgb, var(--surface) 92%, transparent);
  backdrop-filter: blur(16px);
  box-shadow: var(--shadow-card);
}}
.section-tab {{
  min-height: 46px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  font-weight: 800;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  transition: var(--transition);
  white-space: nowrap;
}}
.section-tab:hover {{
  color: var(--text);
  border-color: var(--border2);
  background: var(--surface2);
}}
.section-tab.active {{
  color: var(--text);
  border-color: rgba(59,130,246,.35);
  background: linear-gradient(180deg, var(--blue-dim), rgba(59,130,246,.04));
  box-shadow: inset 0 0 0 1px rgba(59,130,246,.08);
}}
.section-tab .section-ico {{
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 6px;
  background: var(--surface3);
  font-size: 12px;
}}
.dash-section {{ display: none; animation: fadeUp .18s ease; }}
.dash-section.active {{
  display: grid;
  gap: 16px;
}}
.section-grid {{
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}}
.section-grid > .card {{ margin-bottom: 0; }}
.overview-alert {{
  border: 1px solid rgba(20,184,166,.22);
  background: rgba(20,184,166,.06);
  border-radius: var(--radius-sm);
  padding: 12px 14px;
  margin-top: 10px;
}}
.overview-alert strong {{
  display: block;
  color: var(--text);
  font-size: 12px;
  margin-bottom: 4px;
}}
.overview-alert span {{
  display: block;
  color: var(--text2);
  font-size: 12px;
  line-height: 1.55;
}}

/* ════════════════════════════════════════════════════════════════
   POSITIONS TABLE (enhanced)
════════════════════════════════════════════════════════════════ */
.pos-table {{
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}}
.pos-table th {{
  text-align: left;
  color: var(--muted);
  font-weight: 600;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  font-size: 11px;
  letter-spacing: 0.3px;
  text-transform: uppercase;
}}
.pos-table td {{
  padding: 11px 10px;
  border-bottom: 1px solid rgba(30,58,95,.4);
  color: var(--text2);
  vertical-align: middle;
}}
.pos-table tr:last-child td {{ border-bottom: 0; }}
.pos-table tr:hover td {{ background: rgba(59,130,246,.04); }}
.pos-ticker {{ font-size: 13px; font-weight: 800; color: #fff; display: block; }}
body[data-theme="light"] .pos-ticker {{ color: var(--text); }}
.pos-name   {{ font-size: 11px; color: var(--muted); margin-top: 1px; }}
.pos-pnl-bar {{
  height: 3px;
  border-radius: 3px;
  margin-top: 5px;
  transition: width .4s;
}}

/* ════════════════════════════════════════════════════════════════
   RESPONSIVE
════════════════════════════════════════════════════════════════ */
@media (max-width: 1100px) {{
  .layout {{ grid-template-columns: 300px 1fr; }}
  .hero   {{ grid-template-columns: repeat(2, 1fr); }}
}}
@media (max-width: 900px) {{
  .layout {{ grid-template-columns: 1fr; }}
  .hero   {{ grid-template-columns: repeat(2, 1fr); padding: 16px 20px; }}
  .header {{ padding: 0 20px; }}
  .layout {{ padding: 16px 20px 40px; }}
  .tab-bar {{ padding: 0 20px; }}
  .section-tabs {{ top: 64px; grid-template-columns: repeat(3, minmax(0, 1fr)); }}
  .section-grid {{ grid-template-columns: 1fr; }}
}}
@media (max-width: 600px) {{
  .hero        {{ grid-template-columns: 1fr; }}
  .role-grid   {{ grid-template-columns: 1fr; }}
  .log-entry   {{ grid-template-columns: 100px 1fr; }}
  .log-type    {{ display: none; }}
  .section-tabs {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .section-tab {{ min-height: 42px; font-size: 11px; }}
}}
</style>
</head>
<body data-theme="light">

<!-- ════ HEADER ════ -->
<header class="header">
  <div class="brand">
    <div class="brand-mark">SP</div>
    <div class="brand-info">
      <div class="brand-name">StockPredict</div>
      <div class="brand-tag">자동매매 운영 대시보드</div>
    </div>
  </div>
  <div class="header-right">
    <div id="regime-badge-header" class="header-regime"></div>
    <button class="theme-toggle" type="button" onclick="toggleTheme()" aria-label="라이트/다크 모드 전환">라이트 모드</button>
    <div class="live-badge">
      <div class="live-dot"></div>
      실시간 · 3초 갱신
    </div>
  </div>
</header>

<!-- ════ HERO STATS ════ -->
<div class="hero" id="hero"></div>

<!-- ════ TAB BAR ════ -->
<div class="tab-bar" id="tab-bar"></div>

<!-- ════ BODY ════ -->
<div class="layout">
  <aside id="sidebar"></aside>
  <main id="main-content"></main>
</div>

<script>
let STATE = {state_json};
let currentTab = STATE.active_mode || 'paper';
let currentSection = localStorage.getItem('stockpredict-section') || 'overview';
let DAILY_REPORT = null;
let DAILY_REPORT_LOADING = false;

function applyTheme(theme) {{
  const next = theme === 'dark' ? 'dark' : 'light';
  document.body.dataset.theme = next;
  const btn = document.querySelector('.theme-toggle');
  if (btn) btn.textContent = next === 'dark' ? '다크 모드' : '라이트 모드';
}}

function toggleTheme() {{
  const current = document.body.dataset.theme === 'dark' ? 'dark' : 'light';
  const next = current === 'dark' ? 'light' : 'dark';
  localStorage.setItem('stockpredict-theme', next);
  applyTheme(next);
}}

applyTheme(localStorage.getItem('stockpredict-theme') || 'light');

window.addEventListener('message', (event) => {{
  const data = event.data || {{}};
  if (data.type === 'stockpredict-theme') {{
    applyTheme(data.theme);
  }}
}});

/* ════════════════════════════════════════════════════════════════
   UTILITIES
════════════════════════════════════════════════════════════════ */
function money(v) {{ return Number(v || 0).toLocaleString('ko-KR') + '원'; }}
function pct(v, d=1) {{ return Number(v || 0).toFixed(d) + '%'; }}
function pnlClass(v) {{ return Number(v) >= 0 ? 'pos' : 'neg'; }}
function pnlStr(v) {{
  const n = Number(v || 0);
  return (n >= 0 ? '+' : '') + n.toLocaleString('ko-KR') + '원';
}}
function esc(s) {{
  const d = document.createElement('div');
  d.textContent = String(s || '');
  return d.innerHTML;
}}
function tl(ok, warnCond) {{
  if (ok === null || ok === undefined) return '<span class="tl tl-gray"></span>';
  if (!ok) return '<span class="tl tl-red"></span>';
  if (warnCond) return '<span class="tl tl-yellow"></span>';
  return '<span class="tl tl-green"></span>';
}}

/* 현재 탭의 계좌 데이터 반환 */
function tabAccount() {{
  return currentTab === 'paper'
    ? (STATE.paper_account || STATE.account || {{}})
    : (STATE.real_account  || {{}});
}}

/* ════════════════════════════════════════════════════════════════
   TAB BAR
════════════════════════════════════════════════════════════════ */
function renderTabBar() {{
  const pa = STATE.paper_account || {{}};
  const ra = STATE.real_account  || {{}};
  const paperOk = pa.ok === true;
  const realOk  = ra.ok === true;
  const realNC  = ra.not_configured === true;

  function tabBtn(key, icon, label, badgeClass, badgeText) {{
    const active = currentTab === key ? 'active' : '';
    return `<button class="tab-btn ${{active}}" onclick="switchTab('${{key}}')">${{icon}} ${{label}} <span class="tab-badge ${{badgeClass}}">${{badgeText}}</span></button>`;
  }}

  return tabBtn('paper', '🟡', '모의투자', 'tab-badge-paper', paperOk ? '정상' : '오류')
       + tabBtn('real',  '🔴', '실전투자', realNC ? 'tab-badge-off' : 'tab-badge-real', realNC ? '미설정' : realOk ? '정상' : '비활성');
}}

function switchTab(tab) {{
  currentTab = tab;
  renderApp();
}}

function sectionClass(key) {{
  return `dash-section ${{currentSection === key ? 'active' : ''}}`;
}}

function switchSection(section) {{
  currentSection = section;
  localStorage.setItem('stockpredict-section', section);
  renderApp();
}}

function renderSectionTabs() {{
  const sections = [
    ['overview', '●', '핵심'],
    ['trading',  '↕', '매매진단'],
    ['market',   '◇', '시장'],
    ['risk',     '!', '리스크'],
    ['ai',       'A', 'AI'],
    ['report',   'R', '일일리포트'],
    ['logs',     '#', '로그'],
  ];
  return `<div class="section-tabs" role="tablist" aria-label="운영 대시보드 섹션">
    ${{sections.map(([key, icon, label]) => `
      <button class="section-tab ${{currentSection === key ? 'active' : ''}}" type="button" onclick="switchSection('${{key}}')" role="tab" aria-selected="${{currentSection === key}}">
        <span class="section-ico">${{icon}}</span><span>${{label}}</span>
      </button>
    `).join('')}}
  </div>`;
}}

/* ════════════════════════════════════════════════════════════════
   REGIME BADGE
════════════════════════════════════════════════════════════════ */
function regimeBadge(r, small) {{
  const reg = (r || {{}}).regime || 'UNKNOWN';
  const labels = {{
    BULL:     '강세장 (BULL)',
    BEAR:     '약세장 (BEAR)',
    SIDEWAYS: '횡보장',
    UNKNOWN:  '판단 불가',
  }};
  const label = labels[reg] || labels.UNKNOWN;
  const style = small ? 'font-size:12px;padding:4px 11px' : '';
  return `<div class="regime regime-${{reg}}" style="${{style}}">${{label}}</div>`;
}}

/* ════════════════════════════════════════════════════════════════
   HERO
════════════════════════════════════════════════════════════════ */
function renderHero() {{
  const regime = STATE.regime || {{}};
  const port   = STATE.portfolio || {{}};
  const strat  = STATE.strategy || {{}};
  const acct   = tabAccount();
  const pnl    = port.today_pnl_krw || 0;
  const unrealPnl = acct.total_profit || 0;
  const tabLabel  = currentTab === 'paper' ? '🟡 모의투자' : '🔴 실전투자';

  return `
    <div class="hero-card">
      <div class="hc-label">오늘 실현 손익</div>
      <div class="hc-value ${{pnlClass(pnl)}}">${{pnlStr(pnl)}}</div>
      <div class="hc-hint">연속 손실 ${{port.consecutive_losses || 0}}회 / 한도 ${{(STATE.risk || {{}}).consecutive_loss_limit || 3}}회</div>
    </div>
    <div class="hero-card">
      <div class="hc-label">보유 평가손익</div>
      <div class="hc-value ${{pnlClass(unrealPnl)}}" style="font-size:22px">${{acct.ok ? pnlStr(unrealPnl) : '-'}}</div>
      <div class="hc-hint">총 평가 ${{money(acct.total_eval)}} · ${{(acct.positions || []).length}}종목</div>
    </div>
    <div class="hero-card">
      <div class="hc-label">예수금 (매수 가능)</div>
      <div class="hc-value" style="color:var(--green);font-size:22px">${{acct.ok ? money(acct.cash) : '-'}}</div>
      <div class="hc-hint">${{tabLabel}} ${{acct.fetched_at ? '· 조회 ' + acct.fetched_at : ''}}</div>
    </div>
    <div class="hero-card">
      <div class="hc-label">시장 레짐</div>
      <div style="margin-top:6px">${{regimeBadge(regime)}}</div>
      <div class="hc-hint" style="margin-top:8px">${{esc(regime.note || 'KOSPI 데이터 로딩 중...')}}</div>
    </div>
  `;
}}

/* ════════════════════════════════════════════════════════════════
   SIDEBAR
════════════════════════════════════════════════════════════════ */
function renderSidebar() {{
  const regime = STATE.regime || {{}};
  const strat  = STATE.strategy || {{}};
  const risk   = STATE.risk || {{}};
  const port   = STATE.portfolio || {{}};
  const acct   = tabAccount();
  const tabLabel = currentTab === 'paper' ? '모의투자' : '실전투자';

  const regimeExplain = {{
    BULL:     '📈 KOSPI가 60일 평균선 위에 있고 최근 20일 수익률이 +2% 이상입니다. 정상 매수 모드로 운영됩니다.',
    BEAR:     '📉 KOSPI가 하락 추세입니다. 손실 위험이 높아 신규 매수를 자동 차단합니다.',
    SIDEWAYS: '➡️ 방향이 불분명합니다. 매수 조건을 더 엄격하게 적용합니다 (포지션 70% 축소).',
    UNKNOWN:  '⏳ KOSPI 데이터를 불러오는 중입니다. 잠시 후 자동으로 판단합니다.',
  }};
  const regDesc = regimeExplain[regime.regime] || regimeExplain.UNKNOWN;
  const spark = sparklineSVG(port.recent_trades || []);

  return `
    <!-- KIS 연결 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">🔗</span>
        <h3>한국투자증권 연결</h3>
        <span class="desc">KIS API</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          const kis  = STATE.kis_diagnostics || {{}};
          const ok   = kis.paper_only_ready;
          const chk  = kis.latest_check;
          const hint = kis.last_error_hint || '';
          const stageText = chk
            ? esc(chk.payload.stage) + ' · ' + (chk.payload.ok ? '✅ 통과' : '❌ 실패')
            : '점검 기록 없음';
          return `
            <div class="kis-status-row">
              <div class="kis-icon">${{ok ? '✅' : '❌'}}</div>
              <div class="kis-info">
                <strong>API 연결 상태</strong>
                <span>${{ok ? '모의투자 계좌 정상 연결됨' : 'KIS API 연결 필요'}}</span>
              </div>
              <div class="kis-state" style="color:${{ok ? 'var(--green)' : 'var(--red)'}}">${{ok ? '정상' : '오류'}}</div>
            </div>
            <div class="kis-status-row">
              <div class="kis-icon">📋</div>
              <div class="kis-info">
                <strong>운용 모드</strong>
                <span>마지막 점검: ${{stageText}}</span>
              </div>
              <div class="kis-state">${{STATE.active_mode === 'paper' ? '🟡 모의' : '🔴 실전'}}</div>
            </div>
            ${{ok
              ? '<div class="success-box">✅ 장중에 조건이 충족되면 자동으로 주문이 실행됩니다.</div>'
              : `<div class="warn-box">⚠️ ${{esc(hint || 'KIS 연결을 확인하세요.')}}</div>`
            }}
          `;
        }})()}}
      </div>
    </div>

    <!-- 계좌 잔액 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">🏦</span>
        <h3>${{tabLabel}} 계좌</h3>
        <span class="desc">5분 갱신</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          if (acct.not_configured) return `<div class="warn-box">⚠️ ${{tabLabel}} API 키가 설정되지 않았습니다.<br>.env에 KIS_${{currentTab.toUpperCase()}}_APP_KEY 등을 설정하세요.</div>`;
          if (acct.ok === false && !acct.cash) return `<div style="text-align:center;padding:16px 0;color:var(--muted);font-size:12px">잔액 조회 실패<div class="error-box" style="text-align:left;margin-top:8px">❌ ${{esc(acct.error || 'KIS 연결 확인 필요')}}</div></div>`;
          return `
            ${{row('예수금 (매수 가능)', `<span style="font-size:16px;font-weight:800;color:var(--green)">${{money(acct.cash)}}</span>`, '지금 즉시 주문할 수 있는 현금')}}
            ${{row('총 평가금액', money(acct.total_eval), '현금 + 보유 종목 현재가 합계')}}
            ${{row('보유 평가손익', `<span class="${{pnlClass(acct.total_profit)}}">${{pnlStr(acct.total_profit)}}</span>`, '미실현 손익 합계')}}
            ${{row('보유 종목', `${{(acct.positions || []).length}}개`)}}
            ${{acct.fetched_at ? `<div style="font-size:10px;color:var(--muted2);margin-top:8px;text-align:right">마지막 조회: ${{acct.fetched_at}}</div>` : ''}}
          `;
        }})()}}
      </div>
    </div>

    <!-- 오늘 손익 + 스파크라인 -->
    <div class="card">
      <div class="card-head"><span class="icon">💰</span><h3>오늘 손익</h3></div>
      <div class="card-body">
        ${{row('오늘 실현 손익', `<span class="${{pnlClass(port.today_pnl_krw)}}" style="font-size:18px;font-weight:800">${{pnlStr(port.today_pnl_krw)}}</span>`)}}
        ${{row('연속 손실', `<span style="color:${{(port.consecutive_losses || 0) >= 3 ? 'var(--red)' : 'var(--text)'}};font-weight:700">${{port.consecutive_losses || 0}}회</span>`, '3회 연속 손실 시 당일 매수 자동 중단')}}
        <div class="sparkline-wrap">${{spark}}</div>
        <div style="font-size:11px;color:var(--muted2);margin-top:6px;text-align:center">누적 손익 곡선</div>
      </div>
    </div>

    <!-- 전략 파라미터 -->
    <div class="card">
      <div class="card-head"><span class="icon">⚙️</span><h3>전략 파라미터</h3></div>
      <div class="card-body">
        ${{row('갭다운 기준', strat.gap_down_threshold + '%', '시초가가 전날 대비 이 수치 이하로 급락한 종목만 스캔')}}
        ${{row('RSI 기준', `RSI(${{strat.rsi_period}}) ≤ ${{strat.rsi_buy_threshold}}`, '과매도 기준: 낮을수록 반등 가능성 증가')}}
        ${{row('익절', '+' + strat.take_profit_pct + '%', '도달 시 자동 매도로 수익 확정')}}
        ${{row('손절', strat.stop_loss_pct + '%', '도달 시 자동 매도로 손실 제한')}}
        ${{row('최대 보유', strat.max_positions + '개', '동시 보유 가능 최대 종목 수')}}
        ${{row('종목당 투자금', money(strat.order_amount), '한 종목에 투자하는 금액')}}
        ${{row('팩터 점수', strat.use_factor_scoring ? `ON · 가중치 ${{Number(strat.factor_score_weight || 0).toFixed(2)}}` : 'OFF', '가치·퀄리티·모멘텀·유동성 기반 후보 랭킹 보정')}}
        ${{row('팩터 차단', strat.factor_block_below_min ? `ON · 최소 ${{strat.min_factor_score}}점` : 'OFF', '기본값은 매수 차단 없이 점수 보정만 적용')}}
        ${{row('포트폴리오 사이징', strat.use_portfolio_sizing ? `ON · 단일 ${{strat.sizing_max_single_position_pct}}% / 섹터 ${{strat.sizing_max_sector_pct}}%` : 'OFF', '팩터 품질·현금·섹터·유동성 기반 주문 수량 보정')}}
        ${{row('체결품질 보정', strat.use_execution_quality ? `ON · ${{strat.execution_quality_reduce_below}}점 미만 축소` : 'OFF', '호가 스프레드·잔량·거래대금 기반 시장가 주문 품질 점검')}}
        ${{row('데이터 품질', strat.use_data_quality_guard ? `ON · 지연 ${{strat.data_max_staleness_min}}분 초과 차단` : 'OFF', '후보 스냅샷·가격·거래대금 이상 여부를 주문 전 검증')}}
        <div class="info-box">💡 <strong>전략:</strong> ${{esc(((STATE.ai_cost_policy || {{}}).universe_name || 'KRX_TRADING_VALUE_TOP300'))}} ${{(STATE.ai_cost_policy || {{}}).universe_size || 300}}종목 중 갭다운 ${{Math.abs(strat.gap_down_threshold)}}% 이상 + RSI ${{strat.rsi_buy_threshold}} 이하 종목 매수 → +${{strat.take_profit_pct}}% 익절 / ${{strat.stop_loss_pct}}% 손절</div>
      </div>
    </div>

    <!-- 리스크 설정 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">🛡️</span>
        <h3>리스크 설정</h3>
        <span class="desc">자동 안전장치</span>
      </div>
      <div class="card-body">
        ${{riskItem('📉', '일일 손실 한도', risk.daily_loss_limit + '%', '오늘 총 손실이 초과하면 당일 매수 중단', risk.emergency_active)}}
        ${{riskItem('🚫', '연속 손실 차단', risk.consecutive_loss_limit + '회', '연속 손실 횟수 초과 시 추가 매수 차단', (STATE.portfolio || {{}}).consecutive_losses >= parseInt(risk.consecutive_loss_limit))}}
        ${{riskItem('📊', '단일 종목 한도', risk.single_position_limit + '%', '한 종목에 전체 자산의 최대 비율', false)}}
        ${{riskItem('🏭', '섹터 집중 한도', risk.sector_limit + '%', '같은 업종 집중도 초과 시 추가 매수 차단', false)}}
        ${{riskItem('⚡', '긴급 정지', risk.emergency_active ? '활성화 🔴' : '비활성', 'EMERGENCY_STOP 파일 생성 시 즉시 전체 차단', risk.emergency_active)}}
        ${{risk.emergency_active ? '<div class="warn-box">⚠️ 긴급 정지가 활성화되어 있습니다. 모든 신규 매수가 차단됩니다.</div>' : ''}}
      </div>
    </div>
  `;
}}

/* ════════════════════════════════════════════════════════════════
   MARKET ANALYSIS
════════════════════════════════════════════════════════════════ */
function renderMarketAnalysis() {{
  const ma = STATE.market_analysis || {{}};
  const signals = ma.signals || [];
  const overall = ma.overall || {{}};
  const g = ma.global || {{}};
  const k = ma.korean || {{}};

  if (ma.error && !signals.length) {{
    return `<div class="card">
      <div class="card-head"><span class="icon">🌐</span><h3>시장 환경 분석</h3></div>
      <div class="card-body"><div class="warn-box">⚠️ 시장 데이터 로딩 실패: ${{esc(ma.error)}}</div></div>
    </div>`;
  }}

  /* 종합 환경 색상 */
  const overallColor = overall.color || 'var(--muted)';
  const sentIcon = {{ bull:'🟢', neutral:'🟡', bear:'🔴' }};

  /* 글로벌 지수 요약 행 */
  function globalRow(item, fmt) {{
    if (!item) return '';
    const chg = item.change_pct;
    const chgStr = chg != null ? `<span class="${{pnlClass(chg)}}" style="font-size:11px;margin-left:6px">${{chg >= 0 ? '+' : ''}}${{chg.toFixed(2)}}%</span>` : '';
    return `<div style="display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid rgba(30,58,95,.35)">
      <span style="font-size:12px;color:var(--muted)">${{esc(item.label)}}</span>
      <span style="font-size:13px;font-weight:700;color:var(--text)">${{fmt(item.price)}}${{chgStr}}</span>
    </div>`;
  }}

  const globalGrid = `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:0 24px">
      <div>
        ${{globalRow(g.sp500,   v => v.toLocaleString('ko-KR', {{maximumFractionDigits:0}}) + 'pt')}}
        ${{globalRow(g.nasdaq,  v => v.toLocaleString('ko-KR', {{maximumFractionDigits:0}}) + 'pt')}}
        ${{globalRow(g.nikkei,  v => v.toLocaleString('ko-KR', {{maximumFractionDigits:0}}) + 'pt')}}
        ${{globalRow(g.vix,     v => v.toFixed(2))}}
      </div>
      <div>
        ${{globalRow(g.usd_krw, v => v.toLocaleString('ko-KR', {{maximumFractionDigits:0}}) + '원')}}
        ${{globalRow(g.wti,     v => '$' + v.toFixed(1))}}
        ${{globalRow(g.us10y,   v => v.toFixed(2) + '%')}}
        ${{k.kospi   ? `<div style="display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid rgba(30,58,95,.35)"><span style="font-size:12px;color:var(--muted)">KOSPI</span><span style="font-size:13px;font-weight:700;color:var(--text)">${{k.kospi.price.toLocaleString('ko-KR')}}<span class="${{pnlClass(k.kospi.change_pct)}}" style="font-size:11px;margin-left:6px">${{k.kospi.change_pct >= 0 ? '+' : ''}}${{k.kospi.change_pct.toFixed(2)}}%</span></span></div>` : ''}}
      </div>
    </div>`;

  /* 신호 목록 */
  const signalRows = signals.map(s => `
    <div style="display:flex;align-items:flex-start;gap:10px;padding:9px 0;border-bottom:1px solid rgba(30,58,95,.3)">
      <span style="font-size:14px;flex-shrink:0;margin-top:1px">${{sentIcon[s.sentiment] || '⚪'}}</span>
      <div style="flex:1;min-width:0">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <span style="font-size:12px;font-weight:700;color:var(--text2)">${{esc(s.label)}}</span>
          <span style="font-size:12px;font-weight:800;color:var(--text);flex-shrink:0">${{esc(s.value)}}</span>
        </div>
        <div style="font-size:11px;color:var(--muted);margin-top:2px">${{esc(s.note)}}</div>
      </div>
    </div>
  `).join('');

  /* 종합 판단 박스 */
  const bull = overall.bull || 0;
  const bear = overall.bear || 0;
  const total = bull + bear + (overall.neutral || 0);
  const bullPct = total > 0 ? (bull / total * 100).toFixed(0) : 0;
  const bearPct = total > 0 ? (bear / total * 100).toFixed(0) : 0;

  return `
  <div class="card">
    <div class="card-head">
      <span class="icon">🌐</span>
      <h3>시장 환경 분석</h3>
      <span class="desc">AI 없는 룰 기반 · ${{ma.fetched_at || ''}}</span>
    </div>
    <div class="card-body">

      <!-- 종합 판단 -->
      <div style="display:flex;align-items:center;gap:14px;padding:14px 16px;background:var(--surface2);border:1px solid var(--border);border-radius:var(--radius-sm);margin-bottom:16px">
        <div style="font-size:28px">${{overall.icon || '❓'}}</div>
        <div style="flex:1">
          <div style="font-size:15px;font-weight:800;color:${{overallColor}}">${{esc(overall.label || '판단 중')}}</div>
          <div style="font-size:11px;color:var(--muted);margin-top:3px">우호 신호 ${{bull}}개 · 비우호 ${{bear}}개 · 중립 ${{overall.neutral || 0}}개</div>
          <!-- 신호 바 -->
          <div style="display:flex;height:4px;border-radius:4px;overflow:hidden;margin-top:8px;gap:1px">
            <div style="background:var(--green);width:${{bullPct}}%;transition:width .4s"></div>
            <div style="background:var(--red);width:${{bearPct}}%;transition:width .4s"></div>
            <div style="background:var(--surface3);flex:1"></div>
          </div>
        </div>
      </div>

      <!-- 글로벌 지수 요약 -->
      <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;margin-bottom:6px">글로벌 시장</div>
      ${{globalGrid}}

      <!-- 개별 신호 -->
      <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;margin:14px 0 2px">신호 분석</div>
      ${{signalRows || '<div style="color:var(--muted);text-align:center;padding:16px 0;font-size:12px">데이터 수집 중...</div>'}}

      <!-- 면책 -->
      <div style="font-size:10px;color:var(--muted2);margin-top:10px;line-height:1.6">
        ※ 본 분석은 공개 시장 데이터의 정량적 임계값 판단으로, 투자 권유가 아닙니다.
        글로벌 15분 · 국내 5분 주기 갱신.
      </div>
    </div>
  </div>`;
}}

/* ════════════════════════════════════════════════════════════════
   MACRO INDICATORS
════════════════════════════════════════════════════════════════ */
function renderMacro() {{
  const mc = STATE.macro || {{}};
  const fg = mc.fear_greed || {{}};
  const yc = mc.yield_curve || {{}};
  const fred = mc.fred || {{}};
  const fredSeries = fred.series || {{}};

  /* Fear & Greed 게이지 */
  function fgGauge(val) {{
    if (!val && val !== 0) return '<span style="color:var(--muted)">-</span>';
    const pct = val;
    const col = val <= 25 ? '#ef4444' : val <= 45 ? '#f97316' : val <= 55 ? '#f59e0b' : val <= 75 ? '#10b981' : '#3b82f6';
    return `<div style="margin-top:8px">
      <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--muted);margin-bottom:4px">
        <span>극도공포 0</span><span>50 중립</span><span>100 극도탐욕</span>
      </div>
      <div style="background:rgba(255,255,255,.07);border-radius:8px;height:10px;overflow:hidden;position:relative">
        <div style="position:absolute;left:50%;top:0;bottom:0;width:1px;background:rgba(255,255,255,.15)"></div>
        <div style="background:${{col}};width:${{pct}}%;height:100%;border-radius:8px;transition:width .5s"></div>
      </div>
    </div>`;
  }}

  /* 수익률 곡선 시각화 */
  function curveViz(rates) {{
    const keys = [['3m','3M'],['10y','10Y'],['30y','30Y']];
    const vals = keys.map(([k]) => rates[k]).filter(v => v != null);
    if (!vals.length) return '';
    const max = Math.max(...vals) + 0.5;
    return '<div style="display:flex;align-items:flex-end;gap:6px;height:50px;margin-top:10px">'
      + keys.map(([k, label]) => {{
          const v = rates[k];
          if (v == null) return '';
          const h = Math.max(8, (v / max * 44));
          const col = '#3b82f6';
          return `<div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:3px">
            <span style="font-size:10px;color:var(--muted)">${{v.toFixed(2)}}%</span>
            <div style="width:100%;background:${{col}};height:${{h}}px;border-radius:3px 3px 0 0;opacity:.8"></div>
            <span style="font-size:10px;color:var(--muted)">${{label}}</span>
          </div>`;
        }}).join('')
      + '</div>';
  }}

  /* FRED 데이터 행 */
  const fredRows = Object.values(fredSeries).map(s => {{
    const si = {{'bull':'🟢','bear':'🔴','neutral':'🟡'}}[s.sentiment] || '⚪';
    return `<div class="row"><div class="row-left">
      <div class="row-label">${{esc(s.label)}}</div>
      <div class="row-explain">${{esc(s.note || '')}}</div>
    </div><div class="row-val">${{si}} ${{s.value}}${{s.unit || ''}}</div></div>`;
  }}).join('');

  const fgVal = fg.value;
  const fgIcon = fgVal <= 25 ? '😱' : fgVal <= 45 ? '😰' : fgVal <= 55 ? '😐' : fgVal <= 75 ? '😄' : '🤩';
  const ycSent = {{'bull':'🟢','neutral':'🟡','bear':'🔴'}}[yc.curve_sentiment] || '⚪';

  return `
  <div class="card">
    <div class="card-head">
      <span class="icon">📊</span>
      <h3>거시 경제 지표</h3>
      <span class="desc">${{mc.fetched_at || ''}}</span>
    </div>
    <div class="card-body">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">

        <!-- Fear & Greed -->
        <div style="background:var(--surface2);border:1px solid var(--border);border-radius:var(--radius-sm);padding:14px">
          <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;margin-bottom:8px">공포·탐욕 지수</div>
          <div style="display:flex;align-items:center;gap:10px">
            <span style="font-size:26px">${{fgIcon}}</span>
            <div>
              <div style="font-size:22px;font-weight:800;color:var(--text);line-height:1">${{fgVal != null ? fgVal : '-'}}</div>
              <div style="font-size:12px;color:var(--muted);margin-top:2px">${{esc(fg.label || '-')}}</div>
            </div>
            ${{fg.diff != null ? `<div style="font-size:11px;margin-left:auto" class="${{pnlClass(fg.diff)}}">${{fg.diff >= 0 ? '+' : ''}}${{fg.diff}}</div>` : ''}}
          </div>
          ${{fgGauge(fgVal)}}
        </div>

        <!-- 수익률 곡선 -->
        <div style="background:var(--surface2);border:1px solid var(--border);border-radius:var(--radius-sm);padding:14px">
          <div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;margin-bottom:4px">수익률 곡선</div>
          ${{yc.curve_note ? `<div style="font-size:12px;margin-bottom:2px">${{ycSent}} ${{esc(yc.curve_note)}}</div>` : '<div style="font-size:12px;color:var(--muted)">데이터 로딩 중</div>'}}
          ${{yc.rates ? curveViz(yc.rates) : ''}}
          ${{yc.spread_10y_3m != null ? `<div style="font-size:10px;color:var(--muted2);margin-top:6px">10Y-3M 스프레드: ${{yc.spread_10y_3m > 0 ? '+' : ''}}${{yc.spread_10y_3m.toFixed(2)}}%p${{yc.spread_10y_3m < 0 ? ' ⚠️ 역전' : ''}}</div>` : ''}}
        </div>
      </div>

      ${{fredRows ? `<div style="margin-top:14px"><div style="font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;margin-bottom:4px">FRED 경제 지표</div>${{fredRows}}</div>` : `<div class="info-box" style="margin-top:12px">💡 <strong>FRED 경제 지표</strong>(CPI, 실업률 등)를 보려면 <a href="https://fred.stlouisfed.org/docs/api/api_key.html" style="color:var(--blue)">무료 API 키 발급</a> 후 .env에 <code>FRED_API_KEY=...</code> 추가</div>`}}
    </div>
  </div>`;
}}

/* ════════════════════════════════════════════════════════════════
   NEWS DIGEST
════════════════════════════════════════════════════════════════ */
function renderNewsDigest() {{
  const nd = STATE.news_digest || {{}};
  const news = nd.news || [];
  const ai   = nd.ai_summary;
  const aiModel = nd.ai_model || 'claude-3-5-haiku-latest';
  const sentIcon = {{'bull':'🟢','neutral':'🟡','bear':'🔴'}};
  const sentBg   = {{
    bull:    'rgba(16,185,129,.08)',
    neutral: 'rgba(245,158,11,.06)',
    bear:    'rgba(239,68,68,.08)',
  }};
  const overallIcon = sentIcon[nd.overall_sentiment] || '⚪';

  const newsRows = news.slice(0, 10).map(n => `
    <div style="display:flex;gap:10px;padding:8px 0;border-bottom:1px solid rgba(30,58,95,.3)">
      <span style="flex-shrink:0;margin-top:1px">${{sentIcon[n.sentiment] || '⚪'}}</span>
      <div style="flex:1;min-width:0">
        <div style="font-size:12px;font-weight:600;color:var(--text2);line-height:1.4">${{esc(n.title)}}</div>
        <div style="font-size:10px;color:var(--muted2);margin-top:2px">${{esc(n.source)}}</div>
      </div>
    </div>
  `).join('');

  const header = nd.total
    ? `${{overallIcon}} 우호 ${{nd.bull_count}}건 · 비우호 ${{nd.bear_count}}건 · 중립 ${{nd.total - nd.bull_count - nd.bear_count}}건`
    : '뉴스 수집 중...';

  return `
  <div class="card">
    <div class="card-head">
      <span class="icon">📰</span>
      <h3>경제 뉴스 브리핑</h3>
      <span class="desc">2시간 갱신 · ${{nd.fetched_at || ''}}</span>
    </div>
    <div class="card-body">

      ${{ai ? `
      <!-- AI 요약 -->
      <div style="background:linear-gradient(135deg,rgba(59,130,246,.08),rgba(168,139,250,.06));border:1px solid rgba(59,130,246,.2);border-radius:var(--radius-sm);padding:14px;margin-bottom:14px">
        <div style="font-size:11px;font-weight:700;color:var(--blue);text-transform:uppercase;letter-spacing:.8px;margin-bottom:8px">🤖 AI 시장 브리핑 (${{esc(aiModel)}})</div>
        <div style="font-size:13px;color:var(--text2);line-height:1.7">${{esc(ai)}}</div>
      </div>` : `
      ${{!nd.ai_available ? `<div class="info-box" style="margin-bottom:12px">💡 <strong>AI 뉴스 요약</strong>을 활성화하려면 .env에 <code>ANTHROPIC_API_KEY=sk-ant-...</code> 추가<br>활성화 전까지는 키워드 기반 감성 분석만 표시됩니다.</div>` : ''}}
      ${{nd.ai_available && nd.ai_error ? `<div class="warn-box" style="margin-bottom:12px">⚠️ <strong>AI 뉴스 요약 실패</strong><br>${{esc(nd.ai_error)}}</div>` : ''}}
      `}}

      <!-- 헤드라인 감성 요약 -->
      <div style="font-size:12px;color:var(--muted);margin-bottom:10px">${{header}}</div>

      ${{newsRows || '<div style="color:var(--muted);text-align:center;padding:20px 0;font-size:12px">RSS 피드 수집 실패 또는 뉴스 없음</div>'}}

      <div style="font-size:10px;color:var(--muted2);margin-top:8px;line-height:1.6">
        ※ 키워드 기반 감성 분류는 맥락을 완전히 반영하지 못할 수 있습니다.
      </div>
    </div>
  </div>`;
}}

/* ════════════════════════════════════════════════════════════════
   MAIN CONTENT
════════════════════════════════════════════════════════════════ */
function renderMain() {{
  const port      = STATE.portfolio || {{}};
  const trades    = port.recent_trades || [];   /* DB 체결 이력 */
  const acct      = tabAccount();
  const positions = acct.positions || [];        /* KIS API 실시간 보유 종목 */

  /* 오늘 체결 내역: EventStore 'order' 이벤트 (trader.py 기록) */
  const orderEvents = (STATE.events || []).filter(e => e.event_type === 'order');

  return `
    ${{renderSectionTabs()}}
    <section class="${{sectionClass('overview')}}">
    <!-- 현재 보유 종목 (KIS API 실시간) -->
    <div class="card">
      <div class="card-head">
        <span class="icon">📦</span>
        <h3>현재 보유 종목</h3>
        <span class="desc">${{currentTab === 'paper' ? '🟡 모의' : '🔴 실전'}} · ${{positions.length}}개 포지션</span>
      </div>
      <div class="card-body" style="padding:${{positions.length ? '0' : '16px 18px'}}">
        ${{(function() {{
          if (acct.not_configured) return `<div style="color:var(--muted);text-align:center;padding:24px 0;font-size:13px">계좌 미설정 — API 키를 먼저 등록하세요</div>`;
          if (!positions.length) return `<div style="color:var(--muted);text-align:center;padding:24px 0;font-size:13px">현재 보유 중인 종목이 없습니다<div style="font-size:11px;margin-top:6px;color:var(--muted2)">조건 충족 시 자동 매수됩니다</div></div>`;
          return `<table class="pos-table">
            <thead><tr>
              <th>종목</th>
              <th>수량</th>
              <th>평균단가</th>
              <th>현재가</th>
              <th>평가손익</th>
              <th>수익률</th>
            </tr></thead>
            <tbody>
              ${{positions.map(p => {{
                const pnlPct = p.avg_price > 0 ? ((p.current_price - p.avg_price) / p.avg_price * 100) : 0;
                const barColor = p.eval_profit >= 0 ? 'var(--green)' : 'var(--red)';
                const barW = Math.min(Math.abs(pnlPct) * 5, 100);
                return `<tr>
                  <td>
                    <span class="pos-ticker">${{esc(p.ticker)}}</span>
                    <span class="pos-name">${{esc(p.name || '')}}</span>
                  </td>
                  <td style="font-weight:700">${{(p.qty || 0).toLocaleString()}}주</td>
                  <td>${{Number(p.avg_price || 0).toLocaleString('ko-KR')}}원</td>
                  <td style="font-weight:700;color:var(--text)">${{Number(p.current_price || 0).toLocaleString('ko-KR')}}원</td>
                  <td>
                    <span class="${{pnlClass(p.eval_profit)}}">${{pnlStr(p.eval_profit)}}</span>
                    <div class="pos-pnl-bar" style="background:${{barColor}};width:${{barW}}%;max-width:80px"></div>
                  </td>
                  <td><span class="${{pnlClass(pnlPct)}}">${{pnlPct >= 0 ? '+' : ''}}${{pnlPct.toFixed(2)}}%</span></td>
                </tr>`;
              }}).join('')}}
            </tbody>
          </table>`;
        }})()}}
      </div>
    </div>

    <!-- 오늘 체결 내역 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">📋</span>
        <h3>오늘 체결 내역</h3>
        <span class="desc">${{orderEvents.length}}건</span>
      </div>
      <div class="card-body" style="padding:${{orderEvents.length ? '0' : '16px 18px'}}">
        ${{orderEvents.length ? `
          <table class="trade-table">
            <thead><tr>
              <th>시각</th>
              <th>종목</th>
              <th>구분</th>
              <th>수량</th>
              <th>체결가</th>
              <th>상태</th>
            </tr></thead>
            <tbody>
              ${{orderEvents.map(e => {{
                const p = e.payload || {{}};
                const side = p.side === 'BUY'
                  ? '<span style="color:var(--blue);font-weight:700">매수</span>'
                  : '<span style="color:var(--red);font-weight:700">매도</span>';
                const price = p.avg_fill_price || p.price || 0;
                const qty   = p.filled_qty || p.requested_qty || p.quantity || 0;
                const isDryRun = p.dry_run ? ' <span style="color:var(--amber);font-size:10px">[DRY]</span>' : '';
                const statusStr = (p.status || '').toUpperCase();
                const statusHtml = statusStr === 'FILLED'
                  ? '<span style="color:var(--green);font-size:11px">✅ 체결</span>'
                  : statusStr === 'SUBMITTED'
                    ? '<span style="color:var(--blue);font-size:11px">📤 접수</span>'
                    : statusStr === 'DUPLICATE_REJECTED'
                      ? '<span style="color:var(--muted);font-size:11px">중복</span>'
                      : `<span style="color:var(--muted);font-size:11px">${{esc(p.status || '-')}}</span>`;
                const timeStr = (e.created_at || '').substring(11, 19);
                return `<tr>
                  <td style="color:var(--muted);font-size:11px">${{esc(timeStr)}}</td>
                  <td><strong style="color:var(--text)">${{esc(p.ticker || '-')}}</strong>${{esc(p.name ? ' ' + p.name : '')}}</td>
                  <td>${{side}}${{isDryRun}}</td>
                  <td>${{Number(qty).toLocaleString()}}주</td>
                  <td>${{price ? Number(price).toLocaleString('ko-KR') + '원' : '-'}}</td>
                  <td>${{statusHtml}}</td>
                </tr>`;
              }}).join('')}}
            </tbody>
          </table>
        ` : `<div style="color:var(--muted);text-align:center;padding:24px 0;font-size:13px">
               아직 체결된 거래가 없습니다
               <div style="font-size:11px;margin-top:6px;color:var(--muted2)">장중(09:00~15:20) 조건 충족 시 자동 체결됩니다</div>
             </div>`}}
      </div>
    </div>

    <!-- 오픈 포지션 히트맵 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">▦</span>
        <h3>오픈 포지션 히트맵</h3>
        <span class="desc">실시간 포지션 모니터</span>
      </div>
      <div class="card-body" id="pos-heatmap">
        <div style="color:var(--muted);padding:12px 0">포지션 데이터 로딩 중...</div>
      </div>
    </div>

    <!-- 핵심 매수 진단 요약 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">◎</span>
        <h3>핵심 매수 진단</h3>
        <span class="desc">운영자가 바로 볼 항목</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          const diag = STATE.buy_diagnostics || {{}};
          const scan = diag.scan_explanation || {{}};
          const orderCount = ((STATE.events || []).filter(e => e.event_type === 'order')).length;
          return `
            ${{row('현재 모드', currentTab === 'paper' ? '<span class="pos">모의투자</span>' : '<span class="neg">실전투자 화면</span>', '상단 계좌 탭 기준')}}
            ${{row('오늘 주문 이벤트', `${{orderCount}}건`, '매수/매도 주문 로그 기준')}}
            ${{row('최종 후보', `${{scan.candidate_count ?? '-'}}개`, '300개 스캔 이후 남은 후보 수')}}
            <div class="overview-alert">
              <strong>${{esc(scan.headline || '최근 매수 진단 대기')}}</strong>
              <span>${{esc(scan.summary || diag.last_blocking_reason || '장중 스캔 후 여기에 이유가 표시됩니다.')}}</span>
            </div>
            ${{diag.last_blocking_reason ? `<div class="warn-box" style="margin-top:10px">${{esc(diag.last_blocking_reason)}}</div>` : ''}}
          `;
        }})()}}
      </div>
    </div>
    </section>

    <section class="${{sectionClass('market')}}">

    <!-- 시장 환경 분석 -->
    ${{renderMarketAnalysis()}}

    <!-- 거시 경제 지표 -->
    ${{renderMacro()}}

    <!-- 경제 뉴스 브리핑 -->
    ${{renderNewsDigest()}}
    </section>

    <section class="${{sectionClass('trading')}}">

    <!-- 오늘 매매 흐름 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">🔄</span>
        <h3>오늘 매매 흐름</h3>
        <span class="desc">자동 실행 현황</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          const evts  = STATE.events || [];
          const strat = STATE.strategy || {{}};
          const diag  = STATE.buy_diagnostics || {{}};
          const latestSkip = (diag.latest_skip || {{}}).payload || {{}};
          const latestRisk = (diag.latest_risk_assessment || {{}}).payload || {{}};
          const latestUnfilled = (diag.latest_order_unfilled || {{}}).payload || {{}};
          const latestDecision = (diag.latest_trade_decision || {{}}).payload || {{}};
          const scanExp = diag.scan_explanation || {{}};

          const screenEvt  = evts.find(e => e.event_type === 'strategy_signal');
          const screenPay  = (screenEvt || {{}}).payload || {{}};
          const cands      = screenPay.candidates || [];
          const rejects    = screenPay.reject_reasons || {{}};
          const examples   = screenPay.reject_examples || [];
          const universeN  = screenPay.universe_size || (STATE.ai_cost_policy || {{}}).universe_size || 300;
          const screenDone = !!screenEvt;

          const buyEvts = evts.filter(e => e.event_type === 'order' && (e.payload || {{}}).side === 'BUY');
          const buyDone = buyEvts.length > 0;

          const openPositions = trades.filter(t => !t.exit_price);
          const monitoring    = openPositions.length > 0;

          const eodTrades = trades.filter(t => t.exit_reason === 'eod' || t.exit_reason === 'eod_forced');
          const eodDone   = eodTrades.length > 0;

          function stepNum(done, active) {{
            const cls   = done ? 'done' : active ? 'active' : 'waiting';
            const label = done ? '✓' : active ? '▶' : '·';
            return `<div class="step-num ${{cls}}">${{label}}</div>`;
          }}
          function stepBadge(done, active) {{
            if (done)   return '<span class="step-badge done">✅ 완료</span>';
            if (active) return '<span class="step-badge active">🔵 진행 중</span>';
            return '<span class="step-badge waiting">⏳ 대기</span>';
          }}

          return `
            <div class="step">
              ${{stepNum(screenDone, false)}}
              <div class="step-body">
                <strong>09:00 — 갭다운 종목 스캔 ${{stepBadge(screenDone, false)}}</strong>
                <span>${{screenDone
                  ? `${{universeN}}개 스캔 완료 · 갭통과 <b>${{screenPay.gap_passed || 0}}</b>종목 · 최종 후보 <b>${{cands.length}}</b>종목${{cands.length ? ' · ' + cands.slice(0, 3).map(c => esc(c.name || c.ticker || '')).join(', ') : ''}}`
                  : `장중 5분마다 상위 ${{universeN}}개 종목의 갭다운·거래량·ATR 조건을 자동 스캔합니다`
                }}</span>
                ${{screenDone && Object.keys(rejects).length ? `
                  <div style="margin-top:8px;font-size:11px;color:var(--muted)">
                    탈락 사유: ${{Object.entries(rejects).sort((a,b) => b[1]-a[1]).slice(0, 5).map(([k,v]) => `<b>${{esc(k)}}</b> ${{v}}`).join(' · ')}}
                  </div>
                ` : ''}}
                ${{screenDone && examples.length ? `
                  <div style="margin-top:6px;font-size:11px;color:var(--muted2)">
                    예시: ${{examples.slice(0, 3).map(x => `${{esc(x.ticker || '')}}/${{esc(x.reason || '')}}`).join(' · ')}}
                  </div>
                ` : ''}}
                ${{scanExp.headline ? `
                  <div style="margin-top:10px;border:1px solid rgba(20,184,166,.22);background:rgba(20,184,166,.06);border-radius:var(--radius-sm);padding:10px 12px">
                    <div style="display:flex;justify-content:space-between;gap:10px;align-items:center">
                      <div style="font-size:12px;font-weight:800;color:var(--text)">${{esc(scanExp.headline)}}</div>
                      <div style="font-size:10px;color:var(--muted);white-space:nowrap">${{esc(scanExp.created_at || '')}}</div>
                    </div>
                    <div style="font-size:12px;color:var(--text2);line-height:1.55;margin-top:5px">${{esc(scanExp.summary || '')}}</div>
                    ${{(scanExp.rejects || []).length ? `
                      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:6px;margin-top:9px">
                        ${{(scanExp.rejects || []).slice(0, 6).map(r => `
                          <div style="border:1px solid var(--border);background:var(--surface2);border-radius:6px;padding:7px 8px">
                            <div style="font-size:10px;color:var(--muted)">탈락</div>
                            <div style="font-size:12px;font-weight:700;color:var(--text)">${{esc(r.reason)}} <span style="color:var(--muted)">${{Number(r.count || 0)}}개</span></div>
                          </div>
                        `).join('')}}
                      </div>
                    ` : ''}}
                    ${{(scanExp.candidates || []).length ? `
                      <div style="font-size:11px;color:var(--muted);margin-top:8px">
                        후보: ${{(scanExp.candidates || []).slice(0, 5).map(c => `${{esc(c.name || c.ticker || '')}}(${{esc(c.ticker || '')}}) 갭 ${{Number(c.gap_pct || 0).toFixed(1)}}%`).join(' · ')}}
                      </div>
                    ` : ''}}
                    ${{(scanExp.skips || []).length ? `
                      <div style="font-size:11px;color:var(--muted);margin-top:8px">
                        매수 전 차단: ${{(scanExp.skips || []).slice(0, 5).map(s => {{
                          const p = s.payload || {{}};
                          return `${{esc(p.name || p.ticker || '')}}/${{esc(p.reason || 'unknown')}}`;
                        }}).join(' · ')}}
                      </div>
                    ` : ''}}
                  </div>
                ` : ''}}
              </div>
            </div>
            <div class="step">
              ${{stepNum(buyDone, screenDone && !buyDone)}}
              <div class="step-body">
                <strong>09:10 — RSI 확인 후 매수 ${{stepBadge(buyDone, screenDone && !buyDone)}}</strong>
                <span>${{buyDone
                  ? `<b>${{buyEvts.length}}</b>종목 매수 완료 · ${{buyEvts.slice(0, 3).map(e => esc((e.payload || {{}}).ticker || '')).join(', ')}}`
                  : `갭다운 후보 중 RSI(14) ≤ ${{strat.rsi_buy_threshold || 30}}인 종목을 종목당 ${{money(strat.order_amount)}} 시장가 매수합니다`
                }}</span>
                ${{!buyDone && diag.last_blocking_reason ? `
                  <div style="margin-top:8px;border:1px solid rgba(239,68,68,.22);background:rgba(239,68,68,.06);border-radius:var(--radius-sm);padding:10px 12px">
                    <div style="font-size:11px;font-weight:700;color:var(--red);margin-bottom:5px">최근 매수 진단</div>
                    <div style="font-size:12px;color:var(--text2);line-height:1.55">${{esc(diag.last_blocking_reason)}}</div>
                    ${{latestDecision.action ? `<div style="font-size:11px;color:var(--muted);margin-top:5px">최종판단: <b>${{esc(latestDecision.ticker || '')}}</b> · ${{esc(latestDecision.action || '')}} · ${{Number(latestDecision.final_qty || 0)}}주 · 확신도 ${{esc(latestDecision.conviction_score ?? '-')}}</div>` : ''}}
                    ${{latestSkip.reason ? `<div style="font-size:11px;color:var(--muted);margin-top:5px">스킵: <b>${{esc(latestSkip.ticker || '')}}</b> · ${{esc(latestSkip.reason || '')}}</div>` : ''}}
                    ${{latestRisk.summary ? `<div style="font-size:11px;color:var(--muted);margin-top:4px">리스크: ${{esc(latestRisk.summary || '')}}</div>` : ''}}
                    ${{latestUnfilled.status ? `<div style="font-size:11px;color:var(--muted);margin-top:4px">미체결: ${{esc(latestUnfilled.ticker || '')}} · ${{esc(latestUnfilled.status || '')}}</div>` : ''}}
                  </div>
                ` : ''}}
              </div>
            </div>
            <div class="step">
              ${{stepNum(eodDone, monitoring)}}
              <div class="step-body">
                <strong>09:10 ~ 15:20 — 30초마다 손익 모니터링 ${{stepBadge(eodDone, monitoring)}}</strong>
                <span>${{monitoring
                  ? `현재 <b>${{openPositions.length}}</b>개 포지션 보유 중 · +${{strat.take_profit_pct}}% 익절 / ${{strat.stop_loss_pct}}% 손절 감시 중`
                  : eodDone
                    ? '모든 포지션 청산 완료'
                    : `+${{strat.take_profit_pct}}% 익절 또는 ${{strat.stop_loss_pct}}% 손절 조건 달성 시 즉시 자동 매도합니다`
                }}</span>
              </div>
            </div>
            <div class="step">
              ${{stepNum(eodDone, false)}}
              <div class="step-body">
                <strong>15:20 — 잔여 포지션 전량 청산 ${{stepBadge(eodDone, false)}}</strong>
                <span>${{eodDone
                  ? `장마감 청산 완료 · <b>${{eodTrades.length}}</b>개 포지션 청산`
                  : '장마감 전 조건 미충족 포지션은 강제 매도합니다'
                }}</span>
              </div>
            </div>
          `;
        }})()}}
      </div>
    </div>
    </section>

    <section class="${{sectionClass('risk')}}">

    <!-- 퀀트 성숙도 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">📊</span>
        <h3>퀀트 성숙도</h3>
        <span class="desc">전문가급 진행률</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          const qm = STATE.quant_maturity || {{}};
          const checks = qm.checks || [];
          const passed = checks.filter(c => c.passed).length;
          return `
            ${{row('코드 성숙도', `<span style="font-size:18px;font-weight:800;color:var(--green)">${{qm.code_maturity_pct || 0}}%</span>`, '퀀트 엔진·리스크·사이징·체결품질·검증 로직 구현 기준')}}
            ${{row('실시간 운용 준비도', `<span style="font-size:18px;font-weight:800;color:var(--amber)">${{qm.live_readiness_pct || 0}}%</span>`, 'KIS 점검·실시간 호가/체결·최근 전략 이벤트까지 포함한 운영 기준')}}
            ${{row('검증 항목', `${{passed}}/${{checks.length}} 통과`, '목표 코드 성숙도 95% 이상')}}
            <div class="info-box">${{esc(qm.phase || '퀀트 성숙도 산정 대기')}}</div>
            ${{(qm.missing || []).length ? `<div class="warn-box" style="margin-top:10px">남은 항목: ${{(qm.missing || []).map(esc).join(' · ')}}</div>` : ''}}
          `;
        }})()}}
      </div>
    </div>

    <!-- 시장 레짐 상세 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">🌍</span>
        <h3>시장 레짐 상세</h3>
        <span class="desc">KOSPI 분석</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          const regime = STATE.regime || {{}};
          const regimeExplain = {{
            BULL:     '📈 KOSPI가 60일 평균선 위에 있고 최근 20일 수익률이 +2% 이상입니다. 상승 추세로 정상 매수합니다.',
            BEAR:     '📉 KOSPI가 하락 추세입니다. 손실 위험이 높아 신규 매수를 자동 차단합니다.',
            SIDEWAYS: '➡️ 방향이 불분명합니다. 매수 조건을 더 엄격하게 적용합니다 (포지션 70%).',
            UNKNOWN:  '⏳ KOSPI 데이터를 불러오는 중입니다. 잠시 후 자동으로 판단합니다.',
          }};
          const regDesc = regimeExplain[regime.regime] || regimeExplain.UNKNOWN;
          return `
            <div style="display:flex;align-items:center;gap:12px;margin-bottom:14px">
              ${{regimeBadge(regime)}}
            </div>
            <div class="info-box">${{regDesc}}</div>
            <div style="margin-top:16px">
              ${{row('KOSPI 20일 수익률', regime.change_20d != null ? `<span class="${{pnlClass(regime.change_20d)}}">${{pct(regime.change_20d)}}</span>` : '-', '최근 20거래일 KOSPI 지수 변동률')}}
              ${{row('60일 평균선 위', regime.above_ma60 != null ? (regime.above_ma60 ? '<span class="pos">✅ 상승 추세</span>' : '<span class="neg">❌ 하락 추세</span>') : '-', '지수가 60일 평균보다 높으면 상승 신호')}}
              ${{row('골든/데드크로스', regime.ma20_above_ma60 != null ? (regime.ma20_above_ma60 ? '<span class="pos">✅ 골든크로스</span>' : '<span class="neg">❌ 데드크로스</span>') : '-', '20일 평균이 60일 평균보다 높으면 상승 신호')}}
              ${{row('포지션 배율', (regime.position_size_multiplier || 1) + 'x', 'BULL=100%, SIDEWAYS=70%, BEAR=매수 차단')}}
            </div>
          `;
        }})()}}
      </div>
    </div>
    </section>

    <section class="${{sectionClass('ai')}}">

    <!-- AI 투자위원회 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">🤖</span>
        <h3>AI 투자위원회</h3>
        <span class="desc">전문가 시뮬레이션</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          const aiPolicy = STATE.ai_cost_policy || {{}};
          const policyBox = `
            <div class="info-box" style="margin-bottom:12px">
              💡 AI는 기본적으로 저빈도 자문/감사 로그입니다. 매수 결정권은 로컬 퀀트·리스크 엔진에 있으며,
              AI 매수확인 ${{aiPolicy.use_ai_trade_confirm ? 'ON' : 'OFF'}} · 차단권 ${{aiPolicy.ai_trade_confirm_can_block ? 'ON' : 'OFF'}} · 일일 분석한도 ${{aiPolicy.max_analyses_per_day || 0}}종목
            </div>
          `;
          const dec = STATE.ai_decision;
          if (!dec) return `
            ${{policyBox}}
            <div style="color:var(--muted);text-align:center;padding:20px 0;font-size:13px">
              최근 AI 분석 없음
              <div style="font-size:11px;margin-top:8px;color:var(--muted2)">터미널에서 <code style="background:var(--surface3);border:1px solid var(--border);padding:2px 7px;border-radius:5px;font-size:11px">python3 main.py --ai-candidates</code> 실행</div>
            </div>
          `;

          const d = dec.payload || {{}};
          const sigColors = {{
            BUY:       {{ bg: 'var(--green-dim)',  color: 'var(--green)',  border: 'rgba(16,185,129,.3)'  }},
            SELL:      {{ bg: 'var(--red-dim)',    color: 'var(--red)',    border: 'rgba(239,68,68,.3)'   }},
            HOLD:      {{ bg: 'var(--amber-dim)',  color: 'var(--amber)',  border: 'rgba(245,158,11,.3)'  }},
            NO_SIGNAL: {{ bg: 'rgba(255,255,255,.04)', color: 'var(--muted)', border: 'var(--border)' }},
          }};
          const sc = sigColors[d.final_signal] || sigColors.NO_SIGNAL;

          return `
            ${{policyBox}}
            <div class="signal-header">
              <div class="signal-badge" style="background:${{sc.bg}};color:${{sc.color}};border:1px solid ${{sc.border}}">${{d.final_signal || '?'}}</div>
              <div class="signal-meta">
                <div class="ticker-name">${{esc(d.ticker)}}</div>
                <div class="signal-detail">확신도 ${{d.confidence || 0}}% · 리스크 점수 ${{d.composite_risk_score || 0}}/10</div>
              </div>
            </div>
            ${{(d.signals || []).map(s => {{
              const sc2 = sigColors[s.signal] || sigColors.NO_SIGNAL;
              return `<div class="agent-opinion" style="border-color:${{sc2.color}}">
                <div class="agent-opinion-header">
                  <span class="agent-opinion-name">${{esc(s.title)}}</span>
                  <span class="agent-opinion-signal" style="background:${{sc2.bg}};color:${{sc2.color}};border:1px solid ${{sc2.border}}">${{s.signal}}</span>
                </div>
                <div class="agent-opinion-narrative">${{esc(s.narrative || '')}}</div>
              </div>`;
            }}).join('')}}
          `;
        }})()}}
      </div>
    </div>

    <!-- 사업화·AI 거버넌스 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">🏛️</span>
        <h3>AI 거버넌스</h3>
        <span class="desc">사업화·컴플라이언스</span>
      </div>
      <div class="card-body">
        ${{(function() {{
          const roles = (((STATE.ai_governance || {{}}).committee_roles) || []);
          const biz = roles.filter(r => [
            'investment_product_phd','ai_compliance_officer',
            'ai_business_operator','ai_modeling_phd','risk_cio'
          ].includes(r.role_id));
          return `
            <div class="info-box" style="margin-top:0;margin-bottom:12px">자동매매를 서비스로 운영하려면 수익률뿐 아니라 고객 적합성, 설명 책임, 데이터 권리, 장애 대응, 모델 변경 이력을 함께 관리해야 합니다.</div>
            <div class="role-grid">
              ${{biz.map(r => `
                <div class="role-chip">
                  <strong>${{esc(r.title)}}</strong>
                  <span>${{esc(r.mandate)}}</span>
                </div>
              `).join('')}}
            </div>
          `;
        }})()}}
      </div>
    </div>
    </section>

    <section class="${{sectionClass('report')}}">
    <div class="card">
      <div class="card-head">
        <span class="icon">R</span>
        <h3>일일 운용 리포트</h3>
        <span class="desc">손익 · 포지션 · 체결 품질</span>
      </div>
      <div class="card-body" id="daily-report-panel">
        <div style="color:var(--muted);padding:18px 0">일일 리포트 로딩 중...</div>
      </div>
    </div>
    </section>

    <section class="${{sectionClass('logs')}}">

    <!-- 이벤트 로그 -->
    <div class="card">
      <div class="card-head">
        <span class="icon">📡</span>
        <h3>실시간 이벤트 로그</h3>
        <span class="desc">최근 40건</span>
      </div>
      <div class="card-body" style="padding:0">
        <div class="log-wrap">
          ${{STATE.events && STATE.events.length
            ? STATE.events.map(e => {{
                const pay = JSON.stringify(e.payload || {{}}, null, 0).slice(0, 140);
                const sev = (e.severity || '').toUpperCase();
                const isErr  = sev === 'ERROR' || sev === 'CRITICAL';
                const isWarn = sev === 'WARN' || sev === 'WARNING';
                const typeClass = isErr ? 'error' : isWarn ? 'warn' : '';
                return `<div class="log-entry">
                  <span class="log-time">${{esc(e.created_at || '')}}</span>
                  <span class="log-type ${{typeClass}}">${{esc(e.event_type || '')}}</span>
                  <span class="log-payload">${{esc(pay)}}</span>
                </div>`;
              }}).join('')
            : '<div class="log-empty">이벤트 로그가 없습니다. 봇이 실행되면 매수·매도·리스크 이벤트가 여기에 기록됩니다.</div>'
          }}
        </div>
      </div>
    </div>
    </section>
  `;
}}

/* ════════════════════════════════════════════════════════════════
   HELPERS
════════════════════════════════════════════════════════════════ */
function row(label, value, explain) {{
  return `<div class="row">
    <div class="row-left">
      <div class="row-label">${{esc(label)}}</div>
      ${{explain ? `<div class="row-explain">${{esc(explain)}}</div>` : ''}}
    </div>
    <div class="row-val">${{value}}</div>
  </div>`;
}}

function riskItem(emoji, name, value, explain, triggered) {{
  return `<div class="risk-item">
    <div class="risk-icon">${{emoji}}</div>
    <div class="risk-info">
      <strong>${{esc(name)}} <span style="color:${{triggered ? 'var(--red)' : 'var(--muted)'}};font-weight:600;font-size:12px">(${{esc(value)}})</span></strong>
      <span>${{esc(explain)}}</span>
    </div>
    <div class="risk-status">
      ${{triggered
        ? '<span class="triggered-badge">⚡ 발동</span>'
        : '<span class="ok-badge">✅</span>'
      }}
    </div>
  </div>`;
}}

function sparklineSVG(trades) {{
  if (!trades || !trades.length) {{
    return '<div style="color:var(--muted2);font-size:12px;text-align:center;padding:16px 0">거래 이력이 쌓이면 손익 곡선이 표시됩니다</div>';
  }}
  let cum = 0;
  const pts = trades.slice().reverse().map(t => {{ cum += (t.pnl_krw || 0); return cum; }});
  const mn = Math.min(...pts, 0);
  const mx = Math.max(...pts, 1);
  const w = 300, h = 60, p = 4;
  const xs = pts.map((_, i) => p + (i / Math.max(pts.length - 1, 1)) * (w - p * 2));
  const ys = pts.map(v => h - p - ((v - mn) / (mx - mn || 1)) * (h - p * 2));
  const d  = xs.map((x, i) => `${{i === 0 ? 'M' : 'L'}}${{x.toFixed(1)}},${{ys[i].toFixed(1)}}`).join(' ');
  const col = pts[pts.length - 1] >= 0 ? '#10b981' : '#ef4444';
  const z   = h - p - ((0 - mn) / (mx - mn || 1)) * (h - p * 2);

  // Area fill path
  const areaD = d + ` L${{xs[xs.length-1].toFixed(1)}},${{z.toFixed(1)}} L${{xs[0].toFixed(1)}},${{z.toFixed(1)}} Z`;

  return `<svg class="sparkline" viewBox="0 0 ${{w}} ${{h}}" preserveAspectRatio="none">
    <defs>
      <linearGradient id="sg" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${{col}}" stop-opacity=".25"/>
        <stop offset="100%" stop-color="${{col}}" stop-opacity="0"/>
      </linearGradient>
    </defs>
    <line x1="${{p}}" y1="${{z.toFixed(1)}}" x2="${{w - p}}" y2="${{z.toFixed(1)}}" stroke="rgba(255,255,255,.08)" stroke-width="1" stroke-dasharray="3,3"/>
    <path d="${{areaD}}" fill="url(#sg)"/>
    <path d="${{d}}" fill="none" stroke="${{col}}" stroke-width="2"/>
    <circle cx="${{xs[xs.length-1].toFixed(1)}}" cy="${{ys[ys.length-1].toFixed(1)}}" r="3" fill="${{col}}" stroke="var(--bg)" stroke-width="1.5"/>
  </svg>`;
}}

/* ════════════════════════════════════════════════════════════════
   RENDER + REFRESH
════════════════════════════════════════════════════════════════ */
function renderApp() {{
  const rh = document.getElementById('regime-badge-header');
  if (rh) rh.innerHTML = regimeBadge(STATE.regime, true);
  document.getElementById('hero').innerHTML = renderHero();
  document.getElementById('tab-bar').innerHTML = renderTabBar();
  document.getElementById('sidebar').innerHTML = renderSidebar();
  document.getElementById('main-content').innerHTML = renderMain();
  renderPositionsHeatmap();
  if (currentSection === 'report') refreshDailyReport();
}}

async function refreshState() {{
  try {{
    const res = await fetch('/api/state', {{ cache: 'no-store' }});
    if (!res.ok) return;
    STATE = await res.json();
    renderApp();
  }} catch (_) {{}}
}}

/* ════════════════════════════════════════════════════════════════
   POSITIONS HEATMAP — /api/positions 실시간 폴링
════════════════════════════════════════════════════════════════ */
let POSITIONS = {{ positions: [], summary: {{}}, ws_monitor_active: false }};

function pnlColor(pct) {{
  if (pct >= 2) return 'var(--green)';
  if (pct >= 0) return '#6ee7b7';
  if (pct >= -1) return '#fca5a5';
  return 'var(--red)';
}}

function scoreBar(score) {{
  const pct = Math.max(0, Math.min(100, score));
  const col = pct >= 60 ? 'var(--green)' : pct >= 35 ? 'var(--amber)' : 'var(--red)';
  return `<div style="background:var(--surface3);border-radius:4px;height:6px;width:80px;overflow:hidden">
    <div style="background:${{col}};height:100%;width:${{pct}}%"></div>
  </div>`;
}}

function renderPositionsHeatmap() {{
  const el = document.getElementById('pos-heatmap');
  if (!el) return;
  const {{ positions, summary, ws_monitor_active }} = POSITIONS;
  const wsTag = ws_monitor_active
    ? '<span style="background:var(--green-dim);color:var(--green);border-radius:4px;padding:1px 6px;font-size:10px">WS 실시간</span>'
    : '<span style="background:var(--amber-dim);color:var(--amber);border-radius:4px;padding:1px 6px;font-size:10px">REST 폴링</span>';

  if (positions.length === 0) {{
    el.innerHTML = `<div style="color:var(--muted);padding:12px 0">오픈 포지션 없음 ${{wsTag}}</div>`;
    return;
  }}

  const rows = positions.map(p => {{
    const pnlCol = pnlColor(p.pnl_pct);
    const pnlSign = p.pnl_pct >= 0 ? '+' : '';
    const tranche = p.tranche1_sold
      ? '<span style="color:var(--green);font-size:10px">1차익절✓</span>'
      : '<span style="color:var(--muted);font-size:10px">대기</span>';
    const trail = p.trail_stop
      ? `<span style="color:var(--blue);font-size:10px">트레일</span>`
      : '';
    const pos52 = p.position_52w !== null && p.position_52w !== undefined
      ? `<span style="font-size:10px;color:var(--muted)">52w:${{(p.position_52w*100).toFixed(0)}}%</span>`
      : '';
    return `<tr style="border-bottom:1px solid var(--border)">
      <td style="padding:8px 6px;font-weight:600">${{p.name}}<br><span style="font-size:11px;color:var(--muted)">${{p.ticker}} | ${{p.sector||'—'}}</span></td>
      <td style="padding:8px 6px;text-align:right;color:${{pnlCol}};font-weight:700">${{pnlSign}}${{p.pnl_pct}}%<br><span style="font-size:11px">${{pnlSign}}${{(p.pnl_amount||0).toLocaleString()}}원</span></td>
      <td style="padding:8px 6px;text-align:right">${{p.hold_hours}}h<br>${{pos52}}</td>
      <td style="padding:8px 6px">${{scoreBar(p.signal_score||0)}}<br><span style="font-size:10px;color:var(--muted)">${{p.signal_score||0}}pt</span></td>
      <td style="padding:8px 6px;text-align:center">${{tranche}} ${{trail}}<br><span style="font-size:10px;color:var(--muted)">잔여${{p.qty}}주</span></td>
      <td style="padding:8px 6px;text-align:right;font-size:11px;color:var(--muted)">손절:${{(p.stop_price||0).toLocaleString()}}<br>${{p.stop_dist_pct!==null?'하방'+p.stop_dist_pct+'%':''}}</td>
    </tr>`;
  }}).join('');

  const totalPnl = summary.total_pnl_amount || 0;
  const pnlSign = totalPnl >= 0 ? '+' : '';
  el.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
      <span style="font-weight:700;color:var(--text)">오픈 포지션 히트맵</span>
      <span style="display:flex;gap:8px;align-items:center">
        ${{wsTag}}
        <span style="font-size:12px;color:var(--muted)">${{summary.open_count}}개 | 평가손익:
          <b style="color:${{pnlColor(totalPnl>0?1:-1)}}">${{pnlSign}}${{totalPnl.toLocaleString()}}원</b>
        </span>
      </span>
    </div>
    <div style="overflow-x:auto">
    <table style="width:100%;border-collapse:collapse;font-size:13px">
      <thead><tr style="color:var(--muted);font-size:11px;border-bottom:1px solid var(--border)">
        <th style="padding:4px 6px;text-align:left;font-weight:400">종목</th>
        <th style="padding:4px 6px;text-align:right;font-weight:400">손익</th>
        <th style="padding:4px 6px;text-align:right;font-weight:400">보유시간</th>
        <th style="padding:4px 6px;font-weight:400">신호점수</th>
        <th style="padding:4px 6px;text-align:center;font-weight:400">트랜치</th>
        <th style="padding:4px 6px;text-align:right;font-weight:400">손절</th>
      </tr></thead>
      <tbody>${{rows}}</tbody>
    </table>
    </div>`;
}}

async function refreshPositions() {{
  try {{
    const res = await fetch('/api/positions', {{ cache: 'no-store' }});
    if (!res.ok) return;
    POSITIONS = await res.json();
    renderPositionsHeatmap();
  }} catch (_) {{}}
}}

function todayKst() {{
  const now = new Date();
  const kst = new Date(now.getTime() + (9 * 60 + now.getTimezoneOffset()) * 60000);
  return kst.toISOString().slice(0, 10);
}}

function selectedReportDate() {{
  const input = document.getElementById('daily-report-date');
  return (input && input.value) || (DAILY_REPORT && DAILY_REPORT.date) || todayKst();
}}

function renderDailyReport() {{
  const el = document.getElementById('daily-report-panel');
  if (!el) return;
  if (!DAILY_REPORT) {{
    el.innerHTML = '<div style="color:var(--muted);padding:18px 0">일일 리포트 로딩 중...</div>';
    return;
  }}

  const exec = DAILY_REPORT.execution_report || {{}};
  const posPayload = DAILY_REPORT.positions || {{}};
  const positions = posPayload.positions || [];
  const summary = posPayload.summary || {{}};
  const tickers = exec.by_ticker || [];
  const errors = DAILY_REPORT.errors || [];

  function metric(label, value, klass='') {{
    return `<div style="background:var(--surface2);border:1px solid var(--border);border-radius:var(--radius-sm);padding:13px">
      <div style="font-size:11px;color:var(--muted);font-weight:800">${{label}}</div>
      <div class="${{klass}}" style="font-size:19px;font-weight:900;margin-top:5px">${{value}}</div>
    </div>`;
  }}
  function num(v) {{ return Number(v || 0).toLocaleString('ko-KR'); }}
  function bps(v) {{ return v === null || v === undefined ? '-' : Number(v).toFixed(2) + 'bps'; }}
  function ms(v) {{ return v === null || v === undefined ? '-' : Number(v).toFixed(0) + 'ms'; }}

  el.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px">
      <div>
        <div style="font-size:15px;font-weight:900;color:var(--text)">운용 일자 ${{esc(DAILY_REPORT.date || selectedReportDate())}}</div>
        <div style="font-size:11px;color:var(--muted);margin-top:2px">체결 DB와 현재 오픈 포지션 기준</div>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <input id="daily-report-date" type="date" value="${{esc(DAILY_REPORT.date || todayKst())}}" style="border:1px solid var(--border);background:var(--surface2);color:var(--text);border-radius:8px;padding:7px 9px;font:inherit;font-size:12px">
        <button type="button" onclick="refreshDailyReport(true)" style="border:1px solid var(--blue);background:var(--blue);color:#fff;border-radius:8px;padding:7px 11px;font:inherit;font-size:12px;font-weight:800;cursor:pointer">조회</button>
      </div>
    </div>

    <div style="display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:12px">
      ${{metric('총 주문', num(exec.total_orders) + '건')}}
      ${{metric('체결률', exec.fill_rate === null || exec.fill_rate === undefined ? '-' : (exec.fill_rate * 100).toFixed(1) + '%')}}
      ${{metric('총 체결금액', money(exec.total_volume_krw))}}
      ${{metric('오픈 평가손익', pnlStr(summary.total_pnl_amount), pnlClass(summary.total_pnl_amount))}}
      ${{metric('체결 / 부분 / 실패', `${{num(exec.filled_orders)}} / ${{num(exec.partial_fills)}} / ${{num(exec.failed_orders)}}`)}}
      ${{metric('총 수수료', money(exec.total_commission_krw))}}
      ${{metric('평균 슬리피지', bps(exec.avg_slippage_bps))}}
      ${{metric('평균 체결지연', ms(exec.avg_order_to_fill_ms))}}
    </div>

    <div class="section-grid">
      <div class="card" style="margin:0">
        <div class="card-head"><span class="icon">📦</span><h3>오픈 포지션</h3><span class="desc">${{positions.length}}개</span></div>
        <div class="card-body" style="padding:${{positions.length ? '0' : '14px 18px'}}">
          ${{positions.length ? `<table class="pos-table">
            <thead><tr><th>종목</th><th>수량</th><th>현재가</th><th>평가손익</th><th>상태</th></tr></thead>
            <tbody>${{positions.map(p => `
              <tr>
                <td><span class="pos-ticker">${{esc(p.ticker)}}</span><span class="pos-name">${{esc(p.name || '')}}</span></td>
                <td>${{num(p.qty)}}주</td>
                <td>${{money(p.current_price)}}</td>
                <td><span class="${{pnlClass(p.pnl_amount)}}">${{Number(p.pnl_pct || 0).toFixed(2)}}%<br>${{pnlStr(p.pnl_amount)}}</span></td>
                <td>${{p.tranche1_sold ? '1차익절' : '보유중'}}${{p.trail_stop ? '<br><span style="font-size:11px;color:var(--blue)">트레일</span>' : ''}}</td>
              </tr>
            `).join('')}}</tbody>
          </table>` : '<div style="color:var(--muted);text-align:center;padding:20px 0">오픈 포지션 없음</div>'}}
        </div>
      </div>

      <div class="card" style="margin:0">
        <div class="card-head"><span class="icon">↕</span><h3>종목별 체결 품질</h3><span class="desc">${{tickers.length}}종목</span></div>
        <div class="card-body" style="padding:${{tickers.length ? '0' : '14px 18px'}}">
          ${{tickers.length ? `<table class="pos-table">
            <thead><tr><th>종목</th><th>체결</th><th>수량</th><th>금액</th><th>슬리피지</th></tr></thead>
            <tbody>${{tickers.map(t => `
              <tr>
                <td><span class="pos-ticker">${{esc(t.ticker)}}</span></td>
                <td>${{num(t.filled_orders)}}건</td>
                <td>${{num(t.total_qty)}}</td>
                <td>${{money(t.total_value_krw)}}</td>
                <td>${{bps(t.avg_slippage_bps)}}</td>
              </tr>
            `).join('')}}</tbody>
          </table>` : '<div style="color:var(--muted);text-align:center;padding:20px 0">체결 데이터 없음</div>'}}
        </div>
      </div>
    </div>

    ${{DAILY_REPORT.execution_report_text ? `<div class="card" style="margin-top:12px">
      <div class="card-head"><span class="icon">#</span><h3>체결 리포트 원문</h3></div>
      <div class="card-body">
        <pre style="white-space:pre-wrap;overflow:auto;background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:12px;color:var(--text);font-size:12px;line-height:1.55">${{esc(DAILY_REPORT.execution_report_text)}}</pre>
      </div>
    </div>` : ''}}
    ${{errors.length ? `<div class="warn-box" style="margin-top:12px">${{esc(errors.join('\\n'))}}</div>` : ''}}
  `;
}}

async function refreshDailyReport(force=false) {{
  if (DAILY_REPORT_LOADING) return;
  if (!force && DAILY_REPORT && DAILY_REPORT.date === selectedReportDate()) {{
    renderDailyReport();
    return;
  }}
  DAILY_REPORT_LOADING = true;
  try {{
    const date = selectedReportDate();
    const res = await fetch('/api/daily-report?date=' + encodeURIComponent(date), {{ cache: 'no-store' }});
    if (res.ok) {{
      DAILY_REPORT = await res.json();
      renderDailyReport();
    }}
  }} catch (_) {{
  }} finally {{
    DAILY_REPORT_LOADING = false;
  }}
}}

renderApp();
refreshPositions();
setInterval(refreshState, 3000);
setInterval(refreshPositions, 5000);
</script>
</body>
</html>
"""


def write_dashboard(path: str | Path = "dashboard.html") -> Path:
    output = Path(path)
    output.write_text(render_dashboard(build_dashboard_state()), encoding="utf-8")
    return output
