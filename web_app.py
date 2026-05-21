#!/usr/bin/env python3
"""
StockPredict 웹 서버 — 실시간 AI 투자 라운드테이블
브라우저에서 종목코드를 입력하면 6인 전문가 AI의 대화가 실시간으로 스트리밍됩니다.
"""
import os
import json
import queue
import threading
from flask import Flask, Response, stream_with_context, request
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# HTML (single-page app embedded — no templates folder needed)
# ─────────────────────────────────────────────────────────────────────────────

HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>StockPredict — AI 투자 라운드테이블</title>
<style>
:root{
  --navy:#1a365d;--navy2:#2c5282;
  --bg:#f0f4f8;--card:#fff;--text:#1a202c;--muted:#718096;--border:#e2e8f0;
}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif;background:var(--bg);color:var(--text);min-height:100vh}

/* ══ LANDING ══ */
#landing{min-height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:40px 20px;background:linear-gradient(135deg,#1a365d 0%,#2c5282 55%,#1e4080 100%)}
.hero-badge{display:inline-block;background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.2);padding:5px 14px;border-radius:99px;font-size:.75rem;letter-spacing:1.5px;text-transform:uppercase;color:rgba(255,255,255,.8);margin-bottom:24px}
.hero-title{font-size:3rem;font-weight:800;color:#fff;letter-spacing:-1.5px;text-align:center;line-height:1.15}
.hero-title span{color:#90cdf4}
.hero-sub{color:rgba(255,255,255,.7);font-size:1.05rem;text-align:center;margin:16px 0 36px;line-height:1.6;max-width:480px}

.ticker-form{display:flex;gap:10px;width:100%;max-width:460px}
.ticker-input{flex:1;padding:14px 18px;border:2px solid rgba(255,255,255,.2);background:rgba(255,255,255,.08);border-radius:10px;font-size:1.1rem;color:#fff;outline:none;transition:border .2s;font-family:inherit}
.ticker-input::placeholder{color:rgba(255,255,255,.4)}
.ticker-input:focus{border-color:rgba(255,255,255,.5);background:rgba(255,255,255,.12)}
.btn-analyze{padding:14px 26px;background:#fff;color:var(--navy);border:none;border-radius:10px;font-size:.95rem;font-weight:700;cursor:pointer;transition:transform .15s,box-shadow .15s;white-space:nowrap;font-family:inherit}
.btn-analyze:hover{transform:translateY(-1px);box-shadow:0 6px 20px rgba(0,0,0,.25)}
.btn-analyze:disabled{opacity:.5;cursor:not-allowed;transform:none}

.examples{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin-top:20px}
.example-chip{background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.15);color:rgba(255,255,255,.8);padding:5px 12px;border-radius:99px;font-size:.78rem;cursor:pointer;transition:background .15s}
.example-chip:hover{background:rgba(255,255,255,.2)}
.example-chip span{color:rgba(255,255,255,.5);margin-right:4px;font-size:.7rem}

.agents-preview{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:40px;max-width:600px;width:100%}
.ap-card{background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.1);border-radius:10px;padding:12px 14px;display:flex;align-items:center;gap:10px}
.ap-emoji{font-size:1.4rem}
.ap-name{font-size:.8rem;font-weight:600;color:#fff}
.ap-role{font-size:.68rem;color:rgba(255,255,255,.5);margin-top:1px}
@media(max-width:500px){.agents-preview{grid-template-columns:1fr 1fr}.ticker-form{flex-direction:column}.hero-title{font-size:2.2rem}}

/* ══ ROUNDTABLE PAGE ══ */
#roundtable{display:none}
.rt-header{background:linear-gradient(135deg,var(--navy) 0%,var(--navy2) 100%);color:#fff;padding:16px 28px;display:flex;justify-content:space-between;align-items:center}
.rt-title{font-size:1.2rem;font-weight:700}
.rt-sub{font-size:.8rem;opacity:.7;margin-top:2px}
.rt-back{background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.2);color:#fff;padding:7px 14px;border-radius:8px;font-size:.8rem;cursor:pointer;font-family:inherit}
.rt-back:hover{background:rgba(255,255,255,.2)}

.metrics-bar{background:#153e75;padding:9px 28px;display:flex;gap:24px;overflow-x:auto;scrollbar-width:none;min-height:46px;align-items:center}
.metrics-bar::-webkit-scrollbar{display:none}
.metric-item{display:flex;flex-direction:column;gap:1px;flex-shrink:0}
.metric-label{font-size:.63rem;color:rgba(255,255,255,.5);text-transform:uppercase;letter-spacing:.5px}
.metric-value{font-size:.92rem;font-weight:600;color:#fff;white-space:nowrap}
.metric-change{font-size:.68rem}
.pos{color:#68d391}.neg{color:#fc8181}

.status-bar{background:#1a202c;color:rgba(255,255,255,.75);padding:8px 28px;font-size:.78rem;min-height:34px;display:flex;align-items:center;gap:8px;transition:all .3s}
.status-dot{width:7px;height:7px;border-radius:50%;background:#68d391;animation:pulse 1.2s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}
.status-bar.done .status-dot{background:#68d391;animation:none}
.status-bar.error .status-dot{background:#fc8181;animation:none}

.rt-body{max-width:1280px;margin:20px auto;padding:0 20px;display:grid;grid-template-columns:220px 1fr;gap:18px;align-items:start}
@media(max-width:800px){.rt-body{grid-template-columns:1fr}}

/* ══ SIDEBAR ══ */
.sidebar{position:sticky;top:16px}
.sidebar-card{background:var(--card);border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,.07);overflow:hidden;border:1px solid var(--border)}
.sidebar-hd{background:var(--navy);color:#fff;padding:10px 14px;font-size:.78rem;font-weight:600;letter-spacing:.3px}
.p-item{display:flex;align-items:center;gap:9px;padding:10px 12px;border-bottom:1px solid var(--border);cursor:pointer;transition:background .12s}
.p-item:hover{background:#f8fafc}
.p-item:last-child{border-bottom:none}
.p-item.active{background:#ebf4ff}
.p-avatar{width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:1.05rem;flex-shrink:0}
.p-name{font-size:.78rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.p-role{font-size:.66rem;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.p-status{width:8px;height:8px;border-radius:50%;margin-left:auto;flex-shrink:0}
.p-status.typing{background:#f6ad55;animation:pulse 1s infinite}
.p-status.done{background:#68d391}
.p-status.wait{background:#e2e8f0}

/* ══ CONVERSATION ══ */
.feed{display:flex;flex-direction:column;gap:13px}

.msg-card{background:var(--card);border-radius:12px;border-left:4px solid;box-shadow:0 1px 4px rgba(0,0,0,.06);overflow:hidden;border:1px solid var(--border);animation:fadeUp .45s ease}
@keyframes fadeUp{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:none}}

.msg-hd{display:flex;align-items:center;gap:11px;padding:12px 16px 10px;border-bottom:1px solid var(--border)}
.msg-avatar{width:40px;height:40px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:1.25rem;flex-shrink:0}
.msg-name{font-size:.93rem;font-weight:700}
.msg-role{font-size:.7rem;color:var(--muted);margin-top:1px}
.msg-num{font-size:.7rem;color:#a0aec0;margin-left:auto}

.msg-body{padding:13px 16px 16px;line-height:1.75;font-size:.9rem;color:#2d3748;min-height:32px}
.msg-body h3{font-size:.97rem;font-weight:700;margin:12px 0 5px;color:#1a202c}
.msg-body h4{font-size:.88rem;font-weight:600;margin:9px 0 4px}
.msg-body p{margin:4px 0}
.msg-body ul,.msg-body ol{margin:5px 0 5px 18px}
.msg-body li{margin:3px 0}
.msg-body strong{font-weight:600}
.msg-body code{background:#edf2f7;padding:1px 5px;border-radius:4px;font-size:.82rem;font-family:monospace}

/* typing cursor */
.cursor{display:inline-block;width:2px;height:1em;background:currentColor;margin-left:1px;animation:blink .7s infinite;vertical-align:text-bottom}
@keyframes blink{0%,100%{opacity:1}50%{opacity:0}}

/* ══ DONE BANNER ══ */
.done-banner{background:#f0fff4;border:1px solid #9ae6b4;border-radius:10px;padding:16px 20px;display:flex;align-items:center;gap:12px;font-size:.88rem;color:#276749}
.done-banner button{margin-left:auto;padding:7px 16px;background:#276749;color:#fff;border:none;border-radius:7px;cursor:pointer;font-size:.8rem;font-family:inherit}

/* ══ FOOTER ══ */
.rt-footer{text-align:center;padding:20px;color:#a0aec0;font-size:.7rem;max-width:1280px;margin:0 auto}

/* ══ LOADING SPINNER ══ */
.spinner{width:18px;height:18px;border:2px solid rgba(255,255,255,.2);border-top:2px solid #fff;border-radius:50%;animation:spin .7s linear infinite;flex-shrink:0}
@keyframes spin{to{transform:rotate(360deg)}}
</style>
</head>
<body>

<!-- ════ LANDING ════ -->
<div id="landing">
  <div class="hero-badge">🇰🇷 Korean Stock AI Platform</div>
  <h1 class="hero-title">AI 투자<br><span>라운드테이블</span></h1>
  <p class="hero-sub">6인의 전문가 AI가 실시간으로 토론하며<br>한국 주식을 심층 분석합니다</p>

  <div class="ticker-form">
    <input class="ticker-input" id="ticker-input" type="text" placeholder="종목코드 입력  (예: 005930)" maxlength="10"
           onkeydown="if(event.key==='Enter')startAnalysis()">
    <button class="btn-analyze" id="btn-analyze" onclick="startAnalysis()">분석 시작 →</button>
  </div>

  <div class="examples">
    <div class="example-chip" onclick="setTicker('005930')"><span>KOSPI</span>삼성전자</div>
    <div class="example-chip" onclick="setTicker('000660')"><span>KOSPI</span>SK하이닉스</div>
    <div class="example-chip" onclick="setTicker('035420')"><span>KOSPI</span>NAVER</div>
    <div class="example-chip" onclick="setTicker('005380')"><span>KOSPI</span>현대차</div>
    <div class="example-chip" onclick="setTicker('051910')"><span>KOSPI</span>LG화학</div>
    <div class="example-chip" onclick="setTicker('068270')"><span>KOSPI</span>셀트리온</div>
  </div>

  <div class="agents-preview">
    <div class="ap-card"><div class="ap-emoji">📊</div><div><div class="ap-name">한국주식 전문가</div><div class="ap-role">Market Specialist</div></div></div>
    <div class="ap-card"><div class="ap-emoji">📈</div><div><div class="ap-name">투자전문가</div><div class="ap-role">CFA Analyst</div></div></div>
    <div class="ap-card"><div class="ap-emoji">🎓</div><div><div class="ap-name">경제학 박사</div><div class="ap-role">PhD Economist</div></div></div>
    <div class="ap-card"><div class="ap-emoji">🚀</div><div><div class="ap-name">고위험투자자</div><div class="ap-role">Growth Investor</div></div></div>
    <div class="ap-card"><div class="ap-emoji">🛡️</div><div><div class="ap-name">저위험투자자</div><div class="ap-role">Value Investor</div></div></div>
    <div class="ap-card"><div class="ap-emoji">💰</div><div><div class="ap-name">고액투자자</div><div class="ap-role">Portfolio Mgr</div></div></div>
  </div>
</div>

<!-- ════ ROUNDTABLE ════ -->
<div id="roundtable">
  <header class="rt-header">
    <div>
      <div class="rt-title" id="rt-company-name">🏛️ AI 투자 라운드테이블</div>
      <div class="rt-sub" id="rt-company-sub">분석 준비 중...</div>
    </div>
    <button class="rt-back" onclick="goBack()">← 새 종목 분석</button>
  </header>

  <div class="metrics-bar" id="metrics-bar">
    <div style="color:rgba(255,255,255,.45);font-size:.78rem">데이터 수집 중...</div>
  </div>

  <div class="status-bar" id="status-bar">
    <div class="spinner"></div>
    <span id="status-text">초기화 중...</span>
  </div>

  <div class="rt-body">
    <aside class="sidebar">
      <div class="sidebar-card">
        <div class="sidebar-hd">👥 토론 참여자</div>
        <div id="participant-list"></div>
      </div>
    </aside>
    <main>
      <div class="feed" id="feed"></div>
      <div id="done-section" style="display:none;margin-top:12px"></div>
    </main>
  </div>

  <div class="rt-footer">
    본 보고서는 AI 생성 투자 분석 자료이며 실제 투자 권유가 아닙니다. 투자 판단과 책임은 투자자 본인에게 있습니다.<br>
    Powered by Claude Opus 4.7 (Anthropic) · StockPredict
  </div>
</div>

<script>
// ─── State ───────────────────────────────────────────
let currentAgentId = null;
let evtSource = null;
let agentOrder = 0;
const AGENTS = {
  korean_expert: { name:'한국주식 전문가', role:'Market Specialist', emoji:'📊', color:'#1a365d', accent:'#2b6cb0', bg:'#ebf8ff' },
  investment_pro:{ name:'투자전문가',     role:'CFA Analyst',        emoji:'📈', color:'#276749', accent:'#38a169', bg:'#f0fff4' },
  phd_economist: { name:'경제학 박사',   role:'PhD Economist',      emoji:'🎓', color:'#553c9a', accent:'#6b46c1', bg:'#faf5ff' },
  high_risk:     { name:'고위험투자자',  role:'Growth Investor',    emoji:'🚀', color:'#9b2335', accent:'#e53e3e', bg:'#fff5f5' },
  low_risk:      { name:'저위험투자자',  role:'Value Investor',     emoji:'🛡️', color:'#2c7a7b', accent:'#319795', bg:'#e6fffa' },
  hnw_investor:  { name:'고액투자자',    role:'Portfolio Manager',  emoji:'💰', color:'#744210', accent:'#b7791f', bg:'#fffff0' },
};

// ─── Landing → Roundtable ────────────────────────────
function setTicker(t) {
  document.getElementById('ticker-input').value = t;
  document.getElementById('ticker-input').focus();
}

function startAnalysis() {
  const ticker = document.getElementById('ticker-input').value.trim().toUpperCase();
  if (!ticker) { alert('종목코드를 입력하세요.'); return; }

  agentOrder = 0;
  currentAgentId = null;

  document.getElementById('landing').style.display = 'none';
  document.getElementById('roundtable').style.display = 'block';
  document.getElementById('rt-company-name').textContent = '🏛️ AI 투자 라운드테이블';
  document.getElementById('rt-company-sub').textContent = `${ticker} · 분석 시작 중...`;
  document.getElementById('metrics-bar').innerHTML = '<div style="color:rgba(255,255,255,.45);font-size:.78rem">데이터 수집 중...</div>';
  document.getElementById('feed').innerHTML = '';
  document.getElementById('participant-list').innerHTML = '';
  document.getElementById('done-section').style.display = 'none';
  setStatus('초기화 중...', false);

  // Build participant list skeleton
  Object.entries(AGENTS).forEach(([id, a]) => {
    const item = document.createElement('div');
    item.className = 'p-item';
    item.id = `p-${id}`;
    item.onclick = () => { const el = document.getElementById(`msg-${id}`); if(el) el.scrollIntoView({behavior:'smooth'}); };
    item.innerHTML = `
      <div class="p-avatar" style="background:${a.bg};color:${a.color}">${a.emoji}</div>
      <div style="min-width:0">
        <div class="p-name" style="color:${a.color}">${a.name}</div>
        <div class="p-role">${a.role}</div>
      </div>
      <div class="p-status wait" id="ps-${id}"></div>`;
    document.getElementById('participant-list').appendChild(item);
  });

  if (evtSource) evtSource.close();
  evtSource = new EventSource(`/analyze?ticker=${encodeURIComponent(ticker)}`);
  evtSource.onmessage = e => { try { handleEvent(JSON.parse(e.data)); } catch(err) { console.error(err); } };
  evtSource.onerror = () => { evtSource.close(); setStatus('연결 오류가 발생했습니다.', true); };
}

function goBack() {
  if (evtSource) { evtSource.close(); evtSource = null; }
  document.getElementById('roundtable').style.display = 'none';
  document.getElementById('landing').style.display = 'flex';
  document.getElementById('btn-analyze').disabled = false;
}

// ─── SSE Event Handlers ──────────────────────────────
function handleEvent(data) {
  switch (data.type) {
    case 'status':     setStatus(data.message, false); break;
    case 'company':    updateHeader(data.name, data.ticker); break;
    case 'metrics':    renderMetrics(data.data); break;
    case 'agent_start':onAgentStart(data.agent); break;
    case 'text':       onText(data.agent_id, data.text); break;
    case 'agent_done': onAgentDone(data.agent_id); break;
    case 'done':       onDone(); break;
    case 'error':      setStatus('오류: ' + data.message, true); break;
  }
}

function setStatus(msg, isError) {
  const bar = document.getElementById('status-bar');
  const txt = document.getElementById('status-text');
  txt.textContent = msg;
  bar.className = 'status-bar' + (isError ? ' error' : '');
  const spinner = bar.querySelector('.spinner');
  if (spinner) {
    if (isError) { spinner.style.display = 'none'; }
  }
}

function updateHeader(name, ticker) {
  document.getElementById('rt-company-name').textContent = `🏛️ ${name} (${ticker})`;
  document.getElementById('rt-company-sub').textContent = `${ticker} · AI 투자 전문가 라운드테이블`;
}

function renderMetrics(m) {
  const bar = document.getElementById('metrics-bar');
  let html = '';
  const add = (label, val, change) => {
    if (!val && val !== 0) return;
    let chg = '';
    if (change != null) {
      const cls = change >= 0 ? 'pos' : 'neg';
      chg = `<div class="metric-change ${cls}">${change >= 0 ? '+' : ''}${change.toFixed(1)}%</div>`;
    }
    html += `<div class="metric-item"><div class="metric-label">${label}</div><div class="metric-value">${val}</div>${chg}</div>`;
  };
  const p = m.current_price;
  if (p) add('현재가', p.toLocaleString('ko-KR') + '원', m.change_1y);
  if (m.market_cap_formatted && m.market_cap_formatted !== 'N/A') add('시가총액', m.market_cap_formatted);
  if (m.pe_ratio) add('PER', m.pe_ratio.toFixed(1) + 'x');
  if (m.pb_ratio) add('PBR', m.pb_ratio.toFixed(2) + 'x');
  if (m.ev_ebitda) add('EV/EBITDA', m.ev_ebitda.toFixed(1) + 'x');
  if (m.price_52w_high) add('52주 최고', m.price_52w_high.toLocaleString('ko-KR') + '원');
  if (m.price_52w_low) add('52주 최저', m.price_52w_low.toLocaleString('ko-KR') + '원');
  const dy = m.dividend_yield;
  if (dy) add('배당수익률', (dy*100).toFixed(2) + '%');
  bar.innerHTML = html || '<div style="color:rgba(255,255,255,.45);font-size:.78rem">재무 데이터를 불러오는 중...</div>';
}

function onAgentStart(agentData) {
  agentOrder++;
  currentAgentId = agentData.id;

  // Mark sidebar
  const ps = document.getElementById(`ps-${agentData.id}`);
  if (ps) { ps.className = 'p-status typing'; document.getElementById(`p-${agentData.id}`).classList.add('active'); }

  setStatus(`${agentData.emoji} ${agentData.name} 분석 중...`, false);

  // Create message card
  const card = document.createElement('div');
  card.className = 'msg-card';
  card.id = `msg-${agentData.id}`;
  card.style.borderLeftColor = agentData.accent;
  card.innerHTML = `
    <div class="msg-hd" style="background:linear-gradient(90deg,${agentData.bg} 0%,#fff 100%)">
      <div class="msg-avatar" style="background:${agentData.bg};color:${agentData.color}">${agentData.emoji}</div>
      <div class="msg-meta">
        <div class="msg-name" style="color:${agentData.color}">${agentData.name}</div>
        <div class="msg-role">${agentData.role}</div>
      </div>
      <div class="msg-num">#${agentOrder}</div>
    </div>
    <div class="msg-body" id="body-${agentData.id}"><span class="cursor"></span></div>`;
  document.getElementById('feed').appendChild(card);
  card.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

let rawTexts = {};  // agent_id → raw accumulated markdown text

function onText(agentId, text) {
  if (!rawTexts[agentId]) rawTexts[agentId] = '';
  rawTexts[agentId] += text;

  const body = document.getElementById(`body-${agentId}`);
  if (!body) return;

  // Render as HTML each chunk (lightweight: just show text with cursor)
  body.innerHTML = escapeAndFormat(rawTexts[agentId]) + '<span class="cursor"></span>';

  // Auto-scroll if near bottom
  const feed = document.getElementById('feed');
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
  if (ps) { ps.className = 'p-status done'; document.getElementById(`p-${agentId}`)?.classList.remove('active'); }
}

function onDone() {
  const bar = document.getElementById('status-bar');
  bar.className = 'status-bar done';
  bar.querySelector('.spinner')?.remove();
  const dot = document.createElement('div');
  dot.className = 'status-dot';
  bar.insertBefore(dot, bar.firstChild);
  document.getElementById('status-text').textContent = '✅ 분석 완료! 6인 전문가 토론이 모두 완료되었습니다.';

  const ds = document.getElementById('done-section');
  ds.style.display = 'block';
  ds.innerHTML = `
    <div class="done-banner">
      <span>🎉 <strong>분석 완료!</strong> 6인의 AI 전문가 토론이 모두 완료되었습니다.</span>
      <button onclick="goBack()">새 종목 분석</button>
    </div>`;
  window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
  if (evtSource) { evtSource.close(); evtSource = null; }
  rawTexts = {};
}

// ─── Markdown → HTML ─────────────────────────────────
function escapeAndFormat(text) {
  // Escape HTML then apply minimal formatting for streaming preview
  let t = text.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  t = t.replace(/\*\*(.*?)\*\*/g,'<strong>$1</strong>');
  t = t.replace(/\n/g,'<br>');
  return t;
}

function mdToHtml(text) {
  let t = text.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  t = t.replace(/\*\*(.*?)\*\*/g,'<strong>$1</strong>');
  t = t.replace(/`([^`]+)`/g,'<code>$1</code>');

  const lines = t.split('\n');
  const out = [];
  let inUl = false, inOl = false;

  for (const raw of lines) {
    const line = raw.trim();
    if (line.startsWith('### ')) {
      if(inUl){out.push('</ul>');inUl=false} if(inOl){out.push('</ol>');inOl=false}
      out.push(`<h4>${line.slice(4)}</h4>`);
    } else if (line.startsWith('## ')) {
      if(inUl){out.push('</ul>');inUl=false} if(inOl){out.push('</ol>');inOl=false}
      out.push(`<h3>${line.slice(3)}</h3>`);
    } else if (line.startsWith('# ')) {
      if(inUl){out.push('</ul>');inUl=false} if(inOl){out.push('</ol>');inOl=false}
      out.push(`<h3>${line.slice(2)}</h3>`);
    } else if (/^[-*] /.test(line)) {
      if(inOl){out.push('</ol>');inOl=false} if(!inUl){out.push('<ul>');inUl=true}
      out.push(`<li>${line.slice(2)}</li>`);
    } else if (/^\d+\. /.test(line)) {
      if(inUl){out.push('</ul>');inUl=false} if(!inOl){out.push('<ol>');inOl=true}
      out.push(`<li>${line.replace(/^\d+\. /,'')}</li>`);
    } else if (!line) {
      if(inUl){out.push('</ul>');inUl=false} if(inOl){out.push('</ol>');inOl=false}
      out.push('');
    } else {
      if(inUl){out.push('</ul>');inUl=false} if(inOl){out.push('</ol>');inOl=false}
      out.push(`<p>${line}</p>`);
    }
  }
  if(inUl) out.push('</ul>'); if(inOl) out.push('</ol>');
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
    return HTML, 200, {'Content-Type': 'text/html; charset=utf-8'}


@app.route('/analyze')
def analyze():
    ticker = request.args.get('ticker', '').strip().upper()
    if not ticker:
        return 'Missing ticker', 400

    api_key = os.getenv('ANTHROPIC_API_KEY')
    if not api_key:
        return 'ANTHROPIC_API_KEY not configured', 500

    q: queue.Queue = queue.Queue()

    def run():
        try:
            from src.data.fetcher import KoreanStockFetcher
            from src.analysis.metrics import compute_metrics
            from src.report.conversation import ConversationOrchestrator

            _put(q, 'status', message=f'📡 {ticker} 주식 데이터 수집 중...')

            fetcher = KoreanStockFetcher(ticker)
            company_data = fetcher.get_all_data()

            company_name = (
                company_data['info'].get('longName') or
                company_data['info'].get('shortName') or
                ticker
            )

            _put(q, 'company', name=company_name, ticker=ticker)
            _put(q, 'status', message='📊 재무 지표 계산 중...')

            metrics = compute_metrics(company_data)
            _put(q, 'metrics', data=_safe_metrics(metrics))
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
            import traceback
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


# ─────────────────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    print()
    print('═' * 52)
    print('  🏛️  StockPredict — AI 투자 라운드테이블 웹 서버')
    print('  ✅  http://localhost:5000  에서 실행 중')
    print('═' * 52)
    print()
    app.run(debug=False, threaded=True, host='0.0.0.0', port=5000)
