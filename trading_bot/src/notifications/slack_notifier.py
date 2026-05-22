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
                logger.warning("Slack 초기화 실패, 알림 비활성화: %s", e)

    def send(self, text: str) -> bool:
        if not self._client:
            logger.debug("Slack 클라이언트 없음 — 메시지 스킵: %s", text[:60])
            return False
        try:
            self._client.chat_postMessage(channel=self.channel, text=text)
            return True
        except Exception as e:
            logger.warning("Slack 전송 실패, 알림 스킵: %s", e)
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

        reason_kr_map = {
            'take_profit': '익절',
            'stop_loss': '손절',
            'trail_stop': '트레일스탑',
            'time_stop': '시간스탑',
            'breakeven_stop': '손익분기스탑',
            'tp1_partial': '1차익절',
            'eod': '장마감',
        }

        lines = [
            f"{emoji} *{date_str} 자동매매 일일 리포트*",
            f"━━━━━━━━━━━━━━━━━━━━━━",
            f"총 거래: {trades}건  |  승: {wins}  패: {losses}  승률: {win_rate:.0f}%",
            f"*일일 손익: {sign}{total_pnl:,}원*",
            f"━━━━━━━━━━━━━━━━━━━━━━",
        ]

        # 청산된 포지션 상세
        positions = summary.get('positions', [])
        tp1_count = sum(1 for p in positions if getattr(p, 'tranche1_sold', False))
        if tp1_count:
            lines.append(f"2트랜치 익절: {tp1_count}건")

        for pos in positions:
            if pos.exit_price:
                pnl = pos.pnl_amount(pos.exit_price)
                pnl_pct = pos.pnl_pct(pos.exit_price)
                reason_kr = reason_kr_map.get(pos.exit_reason or '', pos.exit_reason or '-')
                em = '✅' if pnl > 0 else '❌'
                sig = f" 신호={getattr(pos, 'signal_score', 0)}" if getattr(pos, 'signal_score', 0) else ""
                pos52 = getattr(pos, 'position_52w', None)
                pos52_str = f" 52w:{pos52*100:.0f}%" if pos52 is not None else ""
                lines.append(
                    f"{em} {pos.name}({pos.ticker}) | {pnl_pct:+.1f}% ({pnl:+,}원) | {reason_kr}{sig}{pos52_str}"
                )

        # 미청산 포지션 (EOD 미처리된 경우)
        open_positions = [p for p in positions if p.is_open]
        if open_positions:
            lines.append(f"\n미청산 포지션: {len(open_positions)}개")
            for pos in open_positions:
                hold_h = pos.hold_hours()
                status = "1차익절완료" if getattr(pos, 'tranche1_sold', False) else "보유중"
                trail_str = " 트레일활성" if getattr(pos, 'trail_stop', None) else ""
                pos52 = getattr(pos, 'position_52w', None)
                pos52_str = f" 52w:{pos52*100:.0f}%" if pos52 is not None else ""
                lines.append(
                    f"  • {pos.name}({pos.ticker}) | RSI={pos.rsi_at_buy:.0f} | {status}{trail_str} | {hold_h:.1f}h{pos52_str}"
                )

        lines.append(f"\n_Powered by StockPredict AutoTrader · {datetime.now().strftime('%H:%M')}_")
        return self.send('\n'.join(lines))
