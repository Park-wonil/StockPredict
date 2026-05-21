"""Slack 일일 손익 알림"""
import logging
from datetime import datetime

logger = logging.getLogger(__name__)


class SlackNotifier:
    def __init__(self, token: str, channel: str):
        self.channel = channel
        self._client = None
        if token:
            try:
                from slack_sdk import WebClient
                self._client = WebClient(token=token)
                logger.info("Slack 연결 완료 (채널: %s)", channel)
            except Exception as e:
                logger.error("Slack 초기화 실패: %s", e)

    def send(self, text: str) -> bool:
        if not self._client:
            logger.debug("Slack 클라이언트 없음 — 메시지 스킵: %s", text[:60])
            return False
        try:
            self._client.chat_postMessage(channel=self.channel, text=text)
            return True
        except Exception as e:
            logger.error("Slack 전송 실패: %s", e)
            return False

    def send_daily_report(self, summary: dict) -> bool:
        trades = summary['trades']
        wins = summary['wins']
        losses = summary['losses']
        win_rate = summary['win_rate']
        total_pnl = summary['total_pnl']
        date_str = summary['date']

        sign = '+' if total_pnl >= 0 else ''
        emoji = '📈' if total_pnl >= 0 else '📉'

        lines = [
            f"{emoji} *{date_str} 자동매매 일일 리포트*",
            f"━━━━━━━━━━━━━━━━━━━",
            f"총 거래: {trades}건  |  승: {wins}  패: {losses}  승률: {win_rate:.0f}%",
            f"*일일 손익: {sign}{total_pnl:,}원*",
            f"━━━━━━━━━━━━━━━━━━━",
        ]

        positions = summary.get('positions', [])
        for pos in positions:
            if pos.exit_price:
                pnl = pos.pnl_amount(pos.exit_price)
                pnl_pct = pos.pnl_pct(pos.exit_price)
                reason_kr = {'take_profit': '익절', 'stop_loss': '손절', 'eod': '장마감'}.get(
                    pos.exit_reason, pos.exit_reason or '-'
                )
                em = '✅' if pnl > 0 else '❌'
                lines.append(
                    f"{em} {pos.name}({pos.ticker}) | {pnl_pct:+.1f}% ({pnl:+,}원) | {reason_kr}"
                )

        lines.append(f"\n_Powered by StockPredict AutoTrader · {datetime.now().strftime('%H:%M')}_")
        return self.send('\n'.join(lines))
