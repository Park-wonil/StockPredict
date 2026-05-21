import re
import html as html_escape_lib


def _md_to_html(text: str) -> str:
    text = html_escape_lib.escape(text)

    # Bold
    text = re.sub(r'\*\*(.*?)\*\*', r'<strong>\1</strong>', text)
    # Inline code
    text = re.sub(r'`([^`]+)`', r'<code>\1</code>', text)

    lines = text.split('\n')
    result = []
    in_ul = False
    in_ol = False

    for line in lines:
        stripped = line.strip()

        # H3
        if stripped.startswith('### '):
            if in_ul: result.append('</ul>'); in_ul = False
            if in_ol: result.append('</ol>'); in_ol = False
            result.append(f'<h4>{stripped[4:]}</h4>')
        # H2
        elif stripped.startswith('## '):
            if in_ul: result.append('</ul>'); in_ul = False
            if in_ol: result.append('</ol>'); in_ol = False
            result.append(f'<h3>{stripped[3:]}</h3>')
        # H1
        elif stripped.startswith('# '):
            if in_ul: result.append('</ul>'); in_ul = False
            if in_ol: result.append('</ol>'); in_ol = False
            result.append(f'<h3>{stripped[2:]}</h3>')
        # Unordered list
        elif re.match(r'^[-*] ', stripped):
            if in_ol: result.append('</ol>'); in_ol = False
            if not in_ul: result.append('<ul>'); in_ul = True
            result.append(f'<li>{stripped[2:]}</li>')
        # Ordered list
        elif re.match(r'^\d+\. ', stripped):
            if in_ul: result.append('</ul>'); in_ul = False
            if not in_ol: result.append('<ol>'); in_ol = True
            content = re.sub(r'^\d+\. ', '', stripped)
            result.append(f'<li>{content}</li>')
        # Empty line
        elif not stripped:
            if in_ul: result.append('</ul>'); in_ul = False
            if in_ol: result.append('</ol>'); in_ol = False
            result.append('')
        # Normal paragraph
        else:
            if in_ul: result.append('</ul>'); in_ul = False
            if in_ol: result.append('</ol>'); in_ol = False
            result.append(f'<p>{stripped}</p>')

    if in_ul: result.append('</ul>')
    if in_ol: result.append('</ol>')
    return '\n'.join(result)


def _metric_item(label: str, value, fmt: str = '{}', change: float = None) -> str:
    if value is None:
        return ''
    display = fmt.format(value) if fmt != '{}' else str(value)
    change_html = ''
    if change is not None:
        cls = 'positive' if change >= 0 else 'negative'
        change_html = f'<div class="metric-change {cls}">{change:+.1f}%</div>'
    return f'''
<div class="metric-item">
  <div class="metric-label">{label}</div>
  <div class="metric-value">{display}</div>
  {change_html}
</div>'''


def _build_metrics_bar(metrics: dict) -> str:
    parts = []

    price = metrics.get('current_price')
    if price:
        parts.append(_metric_item('현재가', f'{price:,.0f}원', change=metrics.get('change_1y')))

    mktcap = metrics.get('market_cap_formatted')
    if mktcap and mktcap != 'N/A':
        parts.append(_metric_item('시가총액', mktcap))

    pe = metrics.get('pe_ratio')
    if pe:
        parts.append(_metric_item('PER', f'{pe:.1f}x'))

    pb = metrics.get('pb_ratio')
    if pb:
        parts.append(_metric_item('PBR', f'{pb:.2f}x'))

    eveb = metrics.get('ev_ebitda')
    if eveb:
        parts.append(_metric_item('EV/EBITDA', f'{eveb:.1f}x'))

    h52 = metrics.get('price_52w_high')
    if h52:
        parts.append(_metric_item('52주 최고', f'{h52:,.0f}원'))

    l52 = metrics.get('price_52w_low')
    if l52:
        parts.append(_metric_item('52주 최저', f'{l52:,.0f}원'))

    dy = metrics.get('dividend_yield')
    if dy:
        parts.append(_metric_item('배당수익률', f'{dy*100:.2f}%'))

    return ''.join(parts)


def _build_participant_sidebar(conversation: list) -> str:
    items = []
    for msg in conversation:
        items.append(f'''
<div class="participant-item" onclick="document.getElementById('msg-{msg["agent_id"]}').scrollIntoView({{behavior:'smooth'}})">
  <div class="participant-avatar" style="background:{msg["bg"]};color:{msg["color"]}">
    {msg["emoji"]}
  </div>
  <div class="participant-info">
    <div class="participant-name" style="color:{msg["color"]}">{msg["name"]}</div>
    <div class="participant-role">{msg["role"]}</div>
  </div>
</div>''')
    return ''.join(items)


def _build_messages(conversation: list) -> str:
    msgs = []
    for i, msg in enumerate(conversation):
        delay = 0.3 + i * 0.15
        body_html = _md_to_html(msg['content'])
        msgs.append(f'''
<div class="message-card" id="msg-{msg["agent_id"]}"
     style="border-left-color:{msg["accent"]};animation-delay:{delay:.2f}s">
  <div class="message-header" style="background:linear-gradient(90deg,{msg["bg"]} 0%,#fff 100%)">
    <div class="message-avatar" style="background:{msg["bg"]};color:{msg["color"]}">
      {msg["emoji"]}
    </div>
    <div class="message-meta">
      <div class="message-name" style="color:{msg["color"]}">{msg["name"]}</div>
      <div class="message-role">{msg["role"]}</div>
    </div>
    <div class="message-order">#{i+1}</div>
  </div>
  <div class="message-body">
    {body_html}
  </div>
</div>''')
    return ''.join(msgs)


CSS = """
:root{--bg:#f0f4f8;--card:#fff;--text:#1a202c;--muted:#718096;--border:#e2e8f0;--header:#1a365d}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif;background:var(--bg);color:var(--text);min-height:100vh;font-size:15px}
/* ── Header ── */
.site-header{background:linear-gradient(135deg,#1a365d 0%,#2c5282 60%,#2b4c7e 100%);color:#fff;padding:20px 32px;display:flex;justify-content:space-between;align-items:center}
.header-left{}
.header-title{font-size:1.55rem;font-weight:700;letter-spacing:-.5px}
.header-sub{font-size:.85rem;opacity:.75;margin-top:4px}
.header-right{text-align:right;font-size:.8rem;opacity:.7;line-height:1.6}
/* ── Metrics bar ── */
.metrics-bar{background:#153e75;padding:10px 32px;display:flex;gap:28px;overflow-x:auto;scrollbar-width:none;border-top:1px solid rgba(255,255,255,.1)}
.metrics-bar::-webkit-scrollbar{display:none}
.metric-item{display:flex;flex-direction:column;gap:2px;flex-shrink:0}
.metric-label{font-size:.68rem;color:rgba(255,255,255,.55);text-transform:uppercase;letter-spacing:.5px}
.metric-value{font-size:.97rem;font-weight:600;color:#fff;white-space:nowrap}
.metric-change{font-size:.72rem}
.metric-change.positive{color:#68d391}
.metric-change.negative{color:#fc8181}
/* ── Layout ── */
.page-body{max-width:1360px;margin:24px auto;padding:0 20px;display:grid;grid-template-columns:240px 1fr;gap:20px;align-items:start}
/* ── Sidebar ── */
.sidebar{position:sticky;top:20px}
.sidebar-card{background:#fff;border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,.08);overflow:hidden}
.sidebar-header{background:#1a365d;color:#fff;padding:12px 16px;font-size:.82rem;font-weight:600;letter-spacing:.3px}
.participant-item{display:flex;align-items:center;gap:10px;padding:11px 14px;border-bottom:1px solid #f0f4f8;cursor:pointer;transition:background .15s}
.participant-item:hover{background:#f8fafc}
.participant-item:last-child{border-bottom:none}
.participant-avatar{width:38px;height:38px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:1.15rem;flex-shrink:0}
.participant-info{min-width:0}
.participant-name{font-size:.82rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.participant-role{font-size:.68rem;color:#718096;margin-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
/* ── Conversation ── */
.feed{display:flex;flex-direction:column;gap:14px}
/* ── Message card ── */
.message-card{background:#fff;border-radius:12px;border-left:4px solid;box-shadow:0 1px 4px rgba(0,0,0,.06);overflow:hidden;opacity:0;animation:fadeUp .55s ease forwards}
@keyframes fadeUp{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:translateY(0)}}
.message-header{display:flex;align-items:center;gap:12px;padding:13px 18px 11px;border-bottom:1px solid #f0f4f8}
.message-avatar{width:42px;height:42px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:1.3rem;flex-shrink:0}
.message-meta{flex:1;min-width:0}
.message-name{font-size:.97rem;font-weight:700}
.message-role{font-size:.72rem;color:#718096;margin-top:1px}
.message-order{font-size:.72rem;color:#a0aec0;font-weight:500;flex-shrink:0}
/* ── Message body ── */
.message-body{padding:15px 18px 18px;line-height:1.75;font-size:.92rem;color:#2d3748}
.message-body h3{font-size:1rem;font-weight:700;margin:14px 0 6px;color:#1a202c}
.message-body h4{font-size:.9rem;font-weight:600;margin:10px 0 4px;color:#2d3748}
.message-body p{margin:5px 0}
.message-body ul,.message-body ol{margin:6px 0 6px 20px}
.message-body li{margin:3px 0}
.message-body strong{font-weight:600}
.message-body code{font-family:monospace;background:#edf2f7;padding:1px 5px;border-radius:4px;font-size:.85rem}
/* ── Footer ── */
.site-footer{text-align:center;padding:28px 20px;color:#a0aec0;font-size:.72rem;max-width:1360px;margin:0 auto}
.site-footer p+p{margin-top:4px}
/* ── Responsive ── */
@media(max-width:820px){.page-body{grid-template-columns:1fr}.sidebar{position:static}.site-header,.metrics-bar{padding-left:16px;padding-right:16px}}
"""


def generate_html_report(
    ticker: str,
    company_name: str,
    conversation: list,
    metrics: dict,
    current_date: str,
) -> str:
    metrics_bar = _build_metrics_bar(metrics)
    sidebar = _build_participant_sidebar(conversation)
    messages = _build_messages(conversation)

    sector = metrics.get('sector', '')
    sector_tag = f' · {sector}' if sector and sector != 'N/A' else ''

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html_escape_lib.escape(company_name)} ({ticker}) — AI 투자 라운드테이블</title>
<style>{CSS}</style>
</head>
<body>

<header class="site-header">
  <div class="header-left">
    <div class="header-title">🏛️ AI 투자 라운드테이블</div>
    <div class="header-sub">{html_escape_lib.escape(company_name)} ({ticker}){html_escape_lib.escape(sector_tag)} · {current_date}</div>
  </div>
  <div class="header-right">
    <div>6인 전문가 AI 심층 토론</div>
    <div>Powered by Claude Opus 4.7</div>
  </div>
</header>

<div class="metrics-bar">
  {metrics_bar}
</div>

<div class="page-body">
  <aside class="sidebar">
    <div class="sidebar-card">
      <div class="sidebar-header">👥 토론 참여자 ({len(conversation)}인)</div>
      {sidebar}
    </div>
  </aside>

  <main class="feed">
    {messages}
  </main>
</div>

<footer class="site-footer">
  <p>본 보고서는 AI가 생성한 투자 분석 자료이며 실제 투자 권유가 아닙니다. 투자 판단과 책임은 투자자 본인에게 있습니다.</p>
  <p>Generated by StockPredict · Powered by Claude Opus 4.7 (Anthropic) · {current_date}</p>
</footer>

</body>
</html>"""
