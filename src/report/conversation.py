import anthropic
from .agents import AGENTS


class ConversationOrchestrator:
    def __init__(self, api_key: str):
        self.client = anthropic.Anthropic(api_key=api_key)
        self.conversation: list[dict] = []

    # ------------------------------------------------------------------
    # Stock brief builder
    # ------------------------------------------------------------------

    def _stock_brief(self, ticker: str, company_data: dict, metrics: dict) -> str:
        info = company_data.get('info', {})
        name = metrics.get('company_name', ticker)
        sector = metrics.get('sector', 'N/A')
        industry = metrics.get('industry', 'N/A')

        lines = [
            f"## 분석 종목: {name} ({ticker})",
            f"섹터: {sector} | 산업: {industry}",
            "",
            "### 주가 및 시장 정보",
        ]

        def add(label, val, fmt=None, suffix=''):
            if val is not None:
                display = fmt.format(val) if fmt else str(val)
                lines.append(f"- {label}: {display}{suffix}")

        add("현재 주가", metrics.get('current_price'), "{:,.0f}원")
        add("시가총액", metrics.get('market_cap_formatted'))
        h52 = metrics.get('price_52w_high')
        l52 = metrics.get('price_52w_low')
        if h52 and l52:
            lines.append(f"- 52주 최고/최저: {h52:,.0f}원 / {l52:,.0f}원")
        add("1개월 수익률", metrics.get('change_1m'), "{:+.1f}%")
        add("3개월 수익률", metrics.get('change_3m'), "{:+.1f}%")
        add("1년 수익률", metrics.get('change_1y'), "{:+.1f}%")

        lines += ["", "### 밸류에이션"]
        add("PER", metrics.get('pe_ratio'), "{:.1f}x")
        add("선행PER", metrics.get('forward_pe'), "{:.1f}x")
        add("PBR", metrics.get('pb_ratio'), "{:.2f}x")
        add("PSR", metrics.get('ps_ratio'), "{:.2f}x")
        add("EV/EBITDA", metrics.get('ev_ebitda'), "{:.1f}x")
        dy = metrics.get('dividend_yield')
        if dy:
            lines.append(f"- 배당수익률: {dy*100:.2f}%")
        add("베타", metrics.get('beta'), "{:.2f}")

        lines += ["", "### 재무 성과"]
        add("연간 매출", metrics.get('revenue_formatted') or metrics.get('ttm_revenue_formatted'))
        add("매출 성장률(YoY)", metrics.get('revenue_growth_yoy'), "{:+.1f}%")
        add("매출총이익률", metrics.get('gross_margin'), "{:.1f}%")
        add("영업이익률", metrics.get('operating_margin'), "{:.1f}%")
        add("순이익률", metrics.get('net_margin'), "{:.1f}%")
        add("FCF", metrics.get('fcf_formatted'))

        lines += ["", "### 재무 건전성"]
        add("부채비율(D/E)", metrics.get('de_ratio'), "{:.2f}")
        add("유동비율", metrics.get('current_ratio'), "{:.2f}")
        add("현금성 자산", metrics.get('cash_formatted'))
        add("임직원 수", metrics.get('employees'), "{:,}명")

        desc = metrics.get('description', '')
        if desc:
            lines += ["", "### 기업 개요", desc]

        return '\n'.join(lines)

    # ------------------------------------------------------------------
    # Conversation context
    # ------------------------------------------------------------------

    def _context_block(self) -> str:
        if not self.conversation:
            return ""
        parts = []
        for msg in self.conversation:
            parts.append(f"**{msg['name']}** ({msg['role']}):\n{msg['content']}")
        return "\n\n---\n\n".join(parts)

    # ------------------------------------------------------------------
    # Single agent turn
    # ------------------------------------------------------------------

    def _run_turn(self, agent: dict, stock_brief: str, on_text=None) -> str:
        context = self._context_block()
        if context:
            user_msg = (
                f"아래는 분석 대상 종목의 핵심 데이터입니다.\n\n{stock_brief}\n\n"
                f"---\n\n## 지금까지의 전문가 토론\n\n{context}\n\n---\n\n"
                "이제 당신 차례입니다. 위 종목 데이터와 앞선 전문가들의 의견을 바탕으로 "
                "당신의 전문적 관점에서 의견을 제시하세요."
            )
        else:
            user_msg = (
                f"아래는 분석 대상 종목의 핵심 데이터입니다.\n\n{stock_brief}\n\n---\n\n"
                "당신이 오늘 투자 라운드테이블의 첫 번째 발언자입니다. "
                "위 종목 데이터를 바탕으로 시장 전문가의 시각에서 종목 개요와 "
                "핵심 투자 이슈를 제시하며 토론의 포문을 열어주세요."
            )

        response_text = ""
        with self.client.messages.stream(
            model="claude-opus-4-7",
            max_tokens=1500,
            thinking={"type": "adaptive"},
            system=[{
                "type": "text",
                "text": agent["system_prompt"],
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": user_msg}],
        ) as stream:
            for text in stream.text_stream:
                if on_text:
                    on_text(text)
                response_text += text

        self.conversation.append({
            "agent_id": agent["id"],
            "name": agent["name"],
            "short_name": agent["short_name"],
            "role": agent["role"],
            "emoji": agent["emoji"],
            "color": agent["color"],
            "accent": agent["accent"],
            "bg": agent["bg"],
            "content": response_text,
        })
        return response_text

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(
        self,
        ticker: str,
        company_data: dict,
        metrics: dict,
        on_agent_start=None,
        on_text=None,
        on_agent_done=None,
    ) -> list[dict]:
        brief = self._stock_brief(ticker, company_data, metrics)

        for agent in AGENTS:
            if on_agent_start:
                on_agent_start(agent)

            self._run_turn(
                agent,
                brief,
                on_text=lambda text, a=agent: on_text(a, text) if on_text else None,
            )

            if on_agent_done:
                on_agent_done(agent)

        return self.conversation
