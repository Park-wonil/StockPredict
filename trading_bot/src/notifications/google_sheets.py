"""
Google Sheets 매매일지 자동 기록
시트 구조: Date | Ticker | Name | Buy Price | Sell Price | Qty | P&L (원) | P&L (%) | Reason | RSI | Gap%
"""
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

HEADERS = [
    '날짜', '종목코드', '종목명', '매수가', '매도가', '수량',
    '손익(원)', '손익(%)', '매수/매도시간', '청산사유', 'RSI', '갭(%)',
]


class SheetsLogger:
    def __init__(self, credentials_file: str, sheet_id: str):
        self.sheet_id = sheet_id
        self._ws = None
        self._init(credentials_file)

    def _init(self, credentials_file: str):
        try:
            import gspread
            from google.oauth2.service_account import Credentials

            scopes = [
                'https://spreadsheets.google.com/feeds',
                'https://www.googleapis.com/auth/drive',
            ]
            creds = Credentials.from_service_account_file(credentials_file, scopes=scopes)
            gc = gspread.authorize(creds)
            sh = gc.open_by_key(self.sheet_id)

            # 'Trading Log' 시트 찾거나 생성
            try:
                self._ws = sh.worksheet('Trading Log')
            except gspread.WorksheetNotFound:
                self._ws = sh.add_worksheet(title='Trading Log', rows=1000, cols=len(HEADERS))
                self._ws.append_row(HEADERS)
                logger.info("Google Sheets 'Trading Log' 시트 생성")

            logger.info("Google Sheets 연결 완료")
        except Exception as e:
            logger.error("Google Sheets 초기화 실패: %s", e)
            self._ws = None

    def log_trade(self, pos) -> bool:
        if not self._ws:
            logger.warning("Sheets 연결 없음 — 로그 스킵")
            return False
        try:
            exit_price = pos.exit_price or 0
            pnl_amount = int((exit_price - pos.buy_price) * pos.qty)
            pnl_pct = (exit_price - pos.buy_price) / pos.buy_price * 100 if pos.buy_price else 0
            reason_kr = {'take_profit': '익절', 'stop_loss': '손절', 'eod': '장마감'}.get(
                pos.exit_reason, pos.exit_reason or '-'
            )
            row = [
                datetime.now().strftime('%Y-%m-%d'),
                pos.ticker,
                pos.name,
                pos.buy_price,
                exit_price,
                pos.qty,
                pnl_amount,
                round(pnl_pct, 2),
                f"{pos.buy_time.strftime('%H:%M')} → {pos.exit_time.strftime('%H:%M') if pos.exit_time else '-'}",
                reason_kr,
                pos.rsi_at_buy,
                pos.gap_pct,
            ]
            self._ws.append_row(row, value_input_option='USER_ENTERED')
            logger.info("[%s] Google Sheets 기록 완료", pos.ticker)
            return True
        except Exception as e:
            logger.error("Sheets 기록 실패: %s", e)
            return False

    def log_daily_summary(self, summary: dict) -> bool:
        if not self._ws:
            return False
        try:
            # 요약 행 (빈 구분선 뒤에 추가)
            self._ws.append_row([''])
            wins = summary['wins']
            losses = summary['losses']
            row = [
                f"📊 일일요약 {summary['date']}",
                '', '', '', '', '',
                summary['total_pnl'],
                '',
                f"거래 {summary['trades']}건 (승 {wins} / 패 {losses})",
                f"승률 {summary['win_rate']:.0f}%",
                '', '',
            ]
            self._ws.append_row(row, value_input_option='USER_ENTERED')
            return True
        except Exception as e:
            logger.error("Sheets 요약 기록 실패: %s", e)
            return False
