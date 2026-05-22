"""
투자 분석 보고서 HTML 생성기.

레이아웃:
  [헤더 + 시장 데이터 바]
  [의사결정 대시보드]      ← 최종 신호, 표결, 리스크, 이견 게이지
  [에이전트 신호 카드] ← 각 전문가의 신호 + 핵심 근거
  [상세 분석 피드]         ← 각 에이전트 전체 분석 텍스트
"""
from __future__ import annotations

import html as _he
import re
from typing import Optional


# ── Markdown → HTML ──────────────────────────────────────────────────────────

def _md(text: str) -> str:
    text = _he.escape(text)
    text = re.sub(r"\*\*(.*?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)

    lines, result, in_ul, in_ol = text.split("\n"), [], False, False
    for line in lines:
        s = line.strip()
        if s.startswith("### "):
            _close(result, in_ul, in_ol); in_ul = in_ol = False
            result.append(f"<h4>{s[4:]}</h4>")
        elif s.startswith("## "):
            _close(result, in_ul, in_ol); in_ul = in_ol = False
            result.append(f"<h3>{s[3:]}</h3>")
        elif s.startswith("# "):
            _close(result, in_ul, in_ol); in_ul = in_ol = False
            result.append(f"<h3>{s[2:]}</h3>")
        elif re.match(r"^[-*] ", s):
            if in_ol: result.append("</ol>"); in_ol = False
            if not in_ul: result.append("<ul>"); in_ul = True
            result.append(f"<li>{s[2:]}</li>")
        elif re.match(r"^\d+\. ", s):
            if in_ul: result.append("</ul>"); in_ul = False
            if not in_ol: result.append("<ol>"); in_ol = True
            result.append(f"<li>{re.sub(r'^\\d+\\. ', '', s)}</li>")
        elif not s:
            _close(result, in_ul, in_ol); in_ul = in_ol = False
            result.append("")
        else:
            _close(result, in_ul, in_ol); in_ul = in_ol = False
            result.append(f"<p>{s}</p>")
    _close(result, in_ul, in_ol)
    return "\n".join(result)


def _close(result, in_ul, in_ol):
    if in_ul: result.append("</ul>")
    if in_ol: result.append("</ol>")


# ── 신호 색상 / 레이블 ────────────────────────────────────────────────────────

_SIG = {
    "BUY":       ("매수",    "#276749", "#f0fff4", "#38a169"),
    "SELL":      ("매도",    "#9b2335", "#fff5f5", "#e53e3e"),
    "HOLD":      ("보류",    "#744210", "#fffff0", "#b7791f"),
    "NO_SIGNAL": ("판단유보", "#4a5568", "#f7fafc", "#718096"),
}

_DISAGREE = {
    "NONE":    ("#276749", "이견 없음"),
    "LOW":     ("#2b6cb0", "이견 낮음"),
    "MEDIUM":  ("#744210", "이견 보통"),
    "HIGH":    ("#9b2335", "이견 높음"),
    "EXTREME": ("#63171b", "극도 이견"),
}


def _badge(signal: str, lg: bool = False) -> str:
    label, tc, bg, bd = _SIG.get(signal, _SIG["NO_SIGNAL"])
    pad = "8px 18px" if lg else "5px 12px"
    fs  = "0.95rem"  if lg else "0.72rem"
    return (
        f'<span style="display:inline-block;padding:{pad};border-radius:6px;'
        f'background:{bg};color:{tc};border:2px solid {bd};'
        f'font-weight:700;font-size:{fs};letter-spacing:.3px">{label}</span>'
    )


# ── 시장 지표 ─────────────────────────────────────────────────────────────────

def _metric(label: str, val, fmt: str = "{}") -> str:
    if val is None:
        return ""
    disp = fmt.format(val) if fmt != "{}" else str(val)
    return (
        f'<div class="metric-item">'
        f'<div class="metric-label">{label}</div>'
        f'<div class="metric-value">{disp}</div></div>'
    )


# ── 결정 대시보드 ─────────────────────────────────────────────────────────────

def _dashboard(d) -> str:
    if d is None:
        return ""
    label, tc, sig_bg, sig_bd = _SIG.get(d.final_signal, _SIG["NO_SIGNAL"])
    dis_color, dis_label = _DISAGREE.get(d.disagreement_level, ("#4a5568", ""))
    risk_pct = d.composite_risk_score * 10
    risk_color = "#e53e3e" if risk_pct >= 70 else "#b7791f" if risk_pct >= 50 else "#38a169"
    total = max(d.buy_count + d.sell_count + d.hold_count + d.no_signal_count, 1)

    def vw(n):
        return f"{n / total * 100:.0f}"

    warn = ""
    if not d.is_actionable:
        warn = (
            '<div class="warn-box">'
            '⚠ 실행 불가 조건 — 이견 과다 또는 리스크 임계값 초과. 관망 권장.</div>'
        )

    bull = "".join(f"<li>{_he.escape(t)}</li>" for t in d.bull_thesis[:3]) or \
           '<li style="color:#718096">매수 근거 없음</li>'
    bear = "".join(f"<li>{_he.escape(t)}</li>" for t in d.bear_thesis[:3]) or \
           '<li style="color:#718096">매도 근거 없음</li>'

    return f"""
<div class="dashboard">
  <div class="dash-grid">
    <div class="dash-card" style="background:{sig_bg};border:2px solid {sig_bd}">
      <div class="dc-lbl">최종 투자 신호</div>
      <div class="dc-sig" style="color:{tc}">{label}</div>
      <div style="font-size:.75rem;color:{tc};opacity:.75;margin-top:4px">
        가중점수 {d.weighted_score:+.3f}
      </div>
    </div>
    <div class="dash-card">
      <div class="dc-lbl">합의 확신도</div>
      <div class="dc-val">{d.consensus_confidence:.0f}%</div>
      <div class="gauge"><div class="gfill" style="width:{d.consensus_confidence:.0f}%;background:#2b6cb0"></div></div>
    </div>
    <div class="dash-card">
      <div class="dc-lbl">복합 리스크</div>
      <div class="dc-val" style="color:{risk_color}">{d.composite_risk_score:.1f}/10</div>
      <div class="gauge"><div class="gfill" style="width:{risk_pct:.0f}%;background:{risk_color}"></div></div>
    </div>
    <div class="dash-card">
      <div class="dc-lbl">최대 포지션</div>
      <div class="dc-val">{d.max_position_pct:.1f}%</div>
      <div style="font-size:.7rem;color:#718096;margin-top:4px">포트폴리오 대비</div>
    </div>
  </div>

  <div class="vote-section">
    <div class="dc-lbl" style="margin-bottom:8px">전문가 표결 분포</div>
    <div class="vote-bar">
      {'<div style="flex:' + vw(d.buy_count) + ';background:#38a169" title="매수"></div>' if d.buy_count else ''}
      {'<div style="flex:' + vw(d.hold_count) + ';background:#b7791f" title="보류"></div>' if d.hold_count else ''}
      {'<div style="flex:' + vw(d.no_signal_count) + ';background:#718096" title="유보"></div>' if d.no_signal_count else ''}
      {'<div style="flex:' + vw(d.sell_count) + ';background:#e53e3e" title="매도"></div>' if d.sell_count else ''}
    </div>
    <div class="vote-legend">
      <span style="color:#38a169">매수 {d.buy_count}명</span>
      <span style="color:#b7791f">보류 {d.hold_count}명</span>
      <span style="color:#718096">유보 {d.no_signal_count}명</span>
      <span style="color:#e53e3e">매도 {d.sell_count}명</span>
      <span style="color:{dis_color};font-weight:700;margin-left:auto">⚡ {dis_label}</span>
    </div>
  </div>

  <div class="thesis-grid">
    <div class="thesis-card">
      <div class="thesis-ttl" style="color:#276749">📈 상승 근거</div>
      <ul>{bull}</ul>
    </div>
    <div class="thesis-card">
      <div class="thesis-ttl" style="color:#9b2335">📉 하락 위험</div>
      <ul>{bear}</ul>
    </div>
  </div>
  {warn}
</div>"""


# ── 에이전트 신호 그리드 ──────────────────────────────────────────────────────

def _signal_grid(conversation: list) -> str:
    cards = []
    for msg in conversation:
        sig = msg.get("signal", "NO_SIGNAL")
        _, _, _, bd = _SIG.get(sig, _SIG["NO_SIGNAL"])
        conf = msg.get("confidence", 0)
        risk = msg.get("risk_score", 5)
        pos  = msg.get("max_position_pct", 0)
        horizon_kr = {"SHORT": "단기", "MEDIUM": "중기", "LONG": "장기"}
        hz = horizon_kr.get(msg.get("time_horizon", "MEDIUM"), "중기")
        thesis_li = "".join(
            f'<li>{_he.escape(t[:90])}{"…" if len(t) > 90 else ""}</li>'
            for t in (msg.get("thesis") or [])[:2]
        )
        cards.append(f"""
<div class="sig-card" style="border-top:4px solid {bd}">
  <div class="sc-hdr">
    <span class="sc-em">{msg['emoji']}</span>
    <div>
      <div class="sc-name" style="color:{msg['color']}">{msg['name']}</div>
      <div class="sc-role">{msg.get('role','')}</div>
    </div>
    <div style="margin-left:auto">{_badge(sig)}</div>
  </div>
  <div class="sc-stats">
    <div class="sc-stat"><span>확신도</span><strong>{conf:.0f}%</strong></div>
    <div class="sc-stat"><span>리스크</span><strong>{risk:.1f}</strong></div>
    <div class="sc-stat"><span>프레임</span><strong>{hz}</strong></div>
    <div class="sc-stat"><span>비중</span><strong>{pos:.1f}%</strong></div>
  </div>
  <ul class="sc-thesis">{thesis_li}</ul>
  <a href="#msg-{msg['agent_id']}" class="sc-more">상세 분석 ↓</a>
</div>""")
    return '<div class="sig-grid">' + "".join(cards) + "</div>"


# ── 상세 분석 피드 ────────────────────────────────────────────────────────────

def _feed(conversation: list) -> str:
    msgs = []
    for i, msg in enumerate(conversation):
        sig = msg.get("signal", "NO_SIGNAL")
        _, _, _, bd = _SIG.get(sig, _SIG["NO_SIGNAL"])
        delay = 0.15 + i * 0.1

        opp_html = ""
        if msg.get("opposing_scenarios"):
            items = "".join(
                f"<li>{_he.escape(s)}</li>"
                for s in msg["opposing_scenarios"][:3]
            )
            opp_html = f'<div class="opposing"><strong>⚠ 반대 시나리오</strong><ul>{items}</ul></div>'

        msgs.append(f"""
<div class="msg-card" id="msg-{msg['agent_id']}"
     style="border-left:4px solid {bd};animation-delay:{delay:.2f}s">
  <div class="msg-hdr" style="background:linear-gradient(90deg,{msg['bg']} 0%,transparent 100%)">
    <div class="msg-av" style="background:{msg['bg']};color:{msg['color']}">{msg['emoji']}</div>
    <div class="msg-meta">
      <div class="msg-name" style="color:{msg['color']}">{msg['name']}</div>
      <div class="msg-role">{msg.get('role','')}</div>
    </div>
    <div style="margin-left:auto;display:flex;align-items:center;gap:10px">
      {_badge(sig)}
      <span class="msg-num">#{i+1}</span>
    </div>
  </div>
  <div class="msg-body">
    {_md(msg['content'])}
    {opp_html}
  </div>
</div>""")
    return "".join(msgs)


# ── 사이드바 ──────────────────────────────────────────────────────────────────

def _sidebar(conversation: list) -> str:
    items = []
    for msg in conversation:
        sig = msg.get("signal", "NO_SIGNAL")
        items.append(f"""
<div class="p-item" onclick="document.getElementById('msg-{msg['agent_id']}').scrollIntoView({{behavior:'smooth'}})">
  <div class="p-av" style="background:{msg['bg']};color:{msg['color']}">{msg['emoji']}</div>
  <div class="p-info">
    <div class="p-name" style="color:{msg['color']}">{msg['name']}</div>
  </div>
  <div style="margin-left:auto">{_badge(sig)}</div>
</div>""")
    return "".join(items)


# ── 시장 지표 바 ──────────────────────────────────────────────────────────────

def _metrics_bar(metrics: dict) -> str:
    parts = []
    p = metrics.get("current_price")
    if p:
        parts.append(_metric("현재가", f"{p:,.0f}원"))
    mc = metrics.get("market_cap_formatted")
    if mc and mc != "N/A":
        parts.append(_metric("시가총액", mc))
    if metrics.get("pe_ratio"):
        parts.append(_metric("PER", f"{metrics['pe_ratio']:.1f}x"))
    if metrics.get("pb_ratio"):
        parts.append(_metric("PBR", f"{metrics['pb_ratio']:.2f}x"))
    if metrics.get("ev_ebitda"):
        parts.append(_metric("EV/EBITDA", f"{metrics['ev_ebitda']:.1f}x"))
    h52 = metrics.get("price_52w_high")
    l52 = metrics.get("price_52w_low")
    if h52:
        parts.append(_metric("52주 최고", f"{h52:,.0f}원"))
    if l52:
        parts.append(_metric("52주 최저", f"{l52:,.0f}원"))
    dy = metrics.get("dividend_yield")
    if dy:
        parts.append(_metric("배당수익률", f"{dy*100:.2f}%"))
    return "".join(parts)


# ── CSS ──────────────────────────────────────────────────────────────────────

CSS = """
:root{--bg:#0f1117;--card:#1a1d27;--card2:#21263a;--text:#e2e8f0;--muted:#718096;
  --border:#2d3748;--accent:#2b6cb0}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif;
  background:var(--bg);color:var(--text);min-height:100vh;font-size:14px}
a{color:var(--accent)}

/* Header */
.site-header{background:linear-gradient(135deg,#0a0d14 0%,#1a1d27 100%);
  border-bottom:1px solid #2d3748;padding:16px 32px;
  display:flex;justify-content:space-between;align-items:center}
.hdr-t{font-size:1.25rem;font-weight:700;color:#e2e8f0}
.hdr-s{font-size:.78rem;color:#718096;margin-top:3px}
.hdr-r{text-align:right;font-size:.72rem;color:#4a5568;line-height:1.6}

/* Metrics bar */
.metrics-bar{background:#0d0f18;padding:8px 32px;display:flex;gap:28px;
  overflow-x:auto;scrollbar-width:none;border-bottom:1px solid #2d3748}
.metrics-bar::-webkit-scrollbar{display:none}
.metric-item{display:flex;flex-direction:column;gap:2px;flex-shrink:0}
.metric-label{font-size:.62rem;color:#4a5568;text-transform:uppercase;letter-spacing:.5px}
.metric-value{font-size:.9rem;font-weight:600;color:#e2e8f0;white-space:nowrap}

/* Dashboard */
.dashboard{max-width:1280px;margin:20px auto;padding:0 20px}
.dash-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:12px}
.dash-card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:16px}
.dc-lbl{font-size:.63rem;color:#718096;text-transform:uppercase;letter-spacing:.5px;margin-bottom:6px}
.dc-sig{font-size:1.9rem;font-weight:800;letter-spacing:-.5px}
.dc-val{font-size:1.5rem;font-weight:700;margin-bottom:8px}
.gauge{height:4px;background:#2d3748;border-radius:2px;overflow:hidden}
.gfill{height:100%;border-radius:2px}

/* Vote */
.vote-section{background:var(--card);border:1px solid var(--border);
  border-radius:10px;padding:14px 16px;margin-bottom:10px}
.vote-bar{display:flex;height:8px;border-radius:4px;overflow:hidden;gap:2px;margin-bottom:8px}
.vote-bar div{border-radius:4px;min-width:4px}
.vote-legend{display:flex;gap:14px;font-size:.72rem;flex-wrap:wrap}

/* Thesis */
.thesis-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px}
.thesis-card{background:var(--card);border:1px solid var(--border);
  border-radius:10px;padding:14px}
.thesis-ttl{font-size:.78rem;font-weight:700;margin-bottom:8px}
.thesis-card ul{list-style:none;font-size:.8rem;color:#a0aec0;line-height:1.7}
.thesis-card li::before{content:"▸ ";opacity:.5}

.warn-box{margin-top:10px;padding:10px 14px;background:#1a0a0a;
  border-left:4px solid #e53e3e;border-radius:0 6px 6px 0;
  font-size:.8rem;color:#fc8181}

/* Signal grid */
.sec-title{max-width:1280px;margin:20px auto 10px;padding:0 20px;
  font-size:.68rem;color:#4a5568;text-transform:uppercase;letter-spacing:1px;font-weight:600}
.sig-grid{max-width:1280px;margin:0 auto 20px;padding:0 20px;
  display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.sig-card{background:var(--card);border:1px solid var(--border);
  border-radius:10px;padding:14px;display:flex;flex-direction:column;gap:8px}
.sc-hdr{display:flex;align-items:center;gap:8px}
.sc-em{font-size:1.3rem}
.sc-name{font-size:.85rem;font-weight:700}
.sc-role{font-size:.63rem;color:#718096}
.sc-stats{display:grid;grid-template-columns:repeat(4,1fr);gap:4px}
.sc-stat{background:var(--card2);border-radius:5px;padding:5px 6px;text-align:center}
.sc-stat span{display:block;font-size:.58rem;color:#718096;margin-bottom:1px}
.sc-stat strong{font-size:.8rem;color:#e2e8f0}
.sc-thesis{list-style:none;font-size:.76rem;color:#a0aec0;line-height:1.6}
.sc-thesis li::before{content:"▸ ";opacity:.45}
.sc-more{font-size:.7rem;color:var(--accent);text-decoration:none}

/* Page body */
.page-body{max-width:1280px;margin:0 auto;padding:0 20px 48px;
  display:grid;grid-template-columns:200px 1fr;gap:14px}

/* Sidebar */
.sidebar{position:sticky;top:14px}
.sb-card{background:var(--card);border:1px solid var(--border);border-radius:10px;overflow:hidden}
.sb-hdr{background:#0d0f18;padding:9px 12px;font-size:.65rem;font-weight:700;
  color:#718096;text-transform:uppercase;letter-spacing:.5px;border-bottom:1px solid var(--border)}
.p-item{display:flex;align-items:center;gap:7px;padding:9px 11px;
  border-bottom:1px solid var(--border);cursor:pointer;transition:background .15s}
.p-item:hover{background:var(--card2)}
.p-item:last-child{border-bottom:none}
.p-av{width:30px;height:30px;border-radius:50%;display:flex;align-items:center;
  justify-content:center;font-size:1rem;flex-shrink:0}
.p-info{min-width:0;flex:1}
.p-name{font-size:.74rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

/* Feed */
.feed{display:flex;flex-direction:column;gap:10px}
.msg-card{background:var(--card);border-radius:10px;overflow:hidden;
  opacity:0;animation:fu .45s ease forwards}
@keyframes fu{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:translateY(0)}}
.msg-hdr{display:flex;align-items:center;gap:10px;padding:12px 15px;
  border-bottom:1px solid var(--border)}
.msg-av{width:36px;height:36px;border-radius:50%;display:flex;
  align-items:center;justify-content:center;font-size:1.1rem;flex-shrink:0}
.msg-meta{flex:1;min-width:0}
.msg-name{font-size:.88rem;font-weight:700}
.msg-role{font-size:.64rem;color:#718096;margin-top:1px}
.msg-num{font-size:.65rem;color:#4a5568;font-weight:500}
.msg-body{padding:13px 15px 15px;line-height:1.75;font-size:.85rem;color:#a0aec0}
.msg-body h3,.msg-body h4{color:#e2e8f0;margin:10px 0 5px;font-size:.92rem;font-weight:700}
.msg-body p{margin:4px 0}
.msg-body ul,.msg-body ol{margin:5px 0 5px 16px}
.msg-body li{margin:2px 0}
.msg-body strong{color:#e2e8f0;font-weight:600}
.msg-body code{background:#2d3748;padding:1px 4px;border-radius:3px;font-size:.78rem;font-family:monospace}
.opposing{margin-top:12px;padding:9px 13px;background:#1a0a0a;
  border-left:3px solid #e53e3e;border-radius:0 5px 5px 0;font-size:.8rem}
.opposing strong{color:#fc8181}
.opposing ul{margin-top:5px;list-style:none;color:#fc8181}
.opposing li::before{content:"▸ "}

/* Footer */
.site-footer{text-align:center;padding:20px;color:#4a5568;font-size:.68rem}

/* Responsive */
@media(max-width:960px){
  .dash-grid{grid-template-columns:repeat(2,1fr)}
  .thesis-grid{grid-template-columns:1fr}
  .sig-grid{grid-template-columns:repeat(2,1fr)}
  .page-body{grid-template-columns:1fr}
  .sidebar{position:static}
}
@media(max-width:600px){
  .sig-grid,.dash-grid{grid-template-columns:1fr}
  .site-header,.metrics-bar{padding-left:14px;padding-right:14px}
}
"""


# ── 공개 API ──────────────────────────────────────────────────────────────────

def generate_html_report(
    ticker: str,
    company_name: str,
    conversation: list,
    metrics: dict,
    current_date: str,
    decision=None,
) -> str:
    sector = metrics.get("sector", "")
    sector_tag = f" · {sector}" if sector and sector != "N/A" else ""

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_he.escape(company_name)} ({ticker}) — AI 투자 분석</title>
<style>{CSS}</style>
</head>
<body>

<header class="site-header">
  <div>
    <div class="hdr-t">AI 투자 라운드테이블</div>
    <div class="hdr-s">{_he.escape(company_name)} ({ticker}){_he.escape(sector_tag)} · {current_date}</div>
  </div>
  <div class="hdr-r">
    <div>기관투자·AI·사업화 전문가 독립 분석</div>
    <div>Powered by Claude Opus 4.7</div>
  </div>
</header>

<div class="metrics-bar">{_metrics_bar(metrics)}</div>

{_dashboard(decision)}

<div class="sec-title">전문가 신호 요약</div>
{_signal_grid(conversation)}

<div class="page-body">
  <aside class="sidebar">
    <div class="sb-card">
      <div class="sb-hdr">참여자 ({len(conversation)}인)</div>
      {_sidebar(conversation)}
    </div>
  </aside>
  <main class="feed">{_feed(conversation)}</main>
</div>

<footer class="site-footer">
  <p>본 보고서는 AI가 생성한 투자 분석 자료이며 실제 투자 권유가 아닙니다. 투자 판단과 책임은 투자자 본인에게 있습니다.</p>
  <p>StockPredict · Claude Opus 4.7 · {current_date}</p>
</footer>

</body>
</html>"""
