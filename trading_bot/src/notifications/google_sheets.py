"""
Google Sheets 매매일지 자동 기록
시트 구조: Date | Ticker | Name | Buy Price | Sell Price | Qty | P&L (원) | P&L (%) | Reason | RSI | Gap%
          | 신호점수 | ATR | 1차목표가 | 1차익절 | 보유시간 | 섹터 | 52W위치 | VWRSI | CMF
"""
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

HEADERS = [
    '날짜', '종목코드', '종목명', '매수가', '매도가', '수량',
    '손익(원)', '손익(%)', '매수/매도시간', '청산사유', 'RSI', '갭(%)',
    '신호점수', 'ATR', '1차목표가', '1차익절완료', '보유시간(h)',
    '섹터', '52W위치', 'VWRSI', 'CMF',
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
                self._ws = sh.add_worksheet(title='Trading Log', rows=2000, cols=len(HEADERS))
                self._ws.append_row(HEADERS)
                logger.info("Google Sheets 'Trading Log' 시트 생성")

            logger.info("Google Sheets 연결 완료")
        except Exception as e:
            logger.warning("Google Sheets 초기화 실패, 기록 비활성화: %s", e)
            self._ws = None

    def log_trade(self, pos) -> bool:
        if not self._ws:
            logger.warning("Sheets 연결 없음 — 로그 스킵")
            return False
        try:
            exit_price = pos.exit_price or 0
            # qty 기준: 부분익절 포지션은 initial_qty 기준으로 손익 계산
            qty_for_pnl = getattr(pos, 'initial_qty', 0) or pos.qty
            pnl_amount = int((exit_price - pos.buy_price) * qty_for_pnl)
            pnl_pct = (exit_price - pos.buy_price) / pos.buy_price * 100 if pos.buy_price else 0
            reason_kr = {
                'take_profit': '익절', 'stop_loss': '손절', 'eod': '장마감',
                'trail_stop': '트레일스탑', 'time_stop': '시간스탑',
                'breakeven_stop': '손익분기스탑', 'tp1_partial': '1차익절',
            }.get(pos.exit_reason, pos.exit_reason or '-')
            hold_h = round(pos.hold_hours(), 2) if hasattr(pos, 'hold_hours') else None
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
                # ── 퀀트 전문가 필드 ──────────────────────────────────────
                getattr(pos, 'signal_score', ''),
                round(getattr(pos, 'atr', 0), 0) if getattr(pos, 'atr', 0) else '',
                round(getattr(pos, 'atr_tp1_price', 0), 0) if getattr(pos, 'atr_tp1_price', 0) else '',
                'Y' if getattr(pos, 'tranche1_sold', False) else 'N',
                hold_h or '',
                # ── 퀀트 II 필드 (섹터·52W·VWRSI·CMF) ────────────────────
                getattr(pos, 'sector', '') or '',
                round(getattr(pos, 'position_52w', None) or 0, 3) if getattr(pos, 'position_52w', None) is not None else '',
                round(getattr(pos, 'vwrsi_at_buy', None) or 0, 1) if getattr(pos, 'vwrsi_at_buy', None) is not None else '',
                round(getattr(pos, 'cmf_at_buy', None) or 0, 3) if getattr(pos, 'cmf_at_buy', None) is not None else '',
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
