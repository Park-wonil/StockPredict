"""
매매 로직 — RSI 확인 후 매수, 포지션 모니터링(익절/손절)
"""
import logging
import math
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional

from config import cfg
from src.strategy.indicators import build_rsi_series

logger = logging.getLogger(__name__)


@dataclass
class Position:
    ticker: str
    name: str
    qty: int
    buy_price: float
    buy_time: datetime
    gap_pct: float
    rsi_at_buy: float
    order_no: str = ''
    exit_price: Optional[float] = None
    exit_time: Optional[datetime] = None
    exit_reason: Optional[str] = None  # 'take_profit' | 'stop_loss' | 'eod'

    @property
    def is_open(self) -> bool:
        return self.exit_price is None

    def pnl_pct(self, current_price: float) -> float:
        return (current_price - self.buy_price) / self.buy_price * 100

    def pnl_amount(self, current_price: float) -> int:
        return int((current_price - self.buy_price) * self.qty)


class Trader:
    def __init__(self, kis_client, sheets_logger=None, slack=None):
        self.client = kis_client
        self.sheets = sheets_logger
        self.slack = slack
        self.positions: list[Position] = []

    # ── 진입 ─────────────────────────────────────────────────────────────────

    def evaluate_and_buy(self, candidates: list[dict]) -> list[Position]:
        """
        갭다운 후보 종목에 대해 RSI 계산 후 조건 충족 시 매수.
        MAX_POSITIONS 한도를 초과하면 갭다운 크기 순으로 우선 선택.
        """
        open_count = sum(1 for p in self.positions if p.is_open)
        slots = cfg.MAX_POSITIONS - open_count
        if slots <= 0:
            logger.info("최대 포지션(%d) 도달 — 추가 매수 없음", cfg.MAX_POSITIONS)
            return []

        buy_list = []
        for candidate in candidates:
            if len(buy_list) >= slots:
                break

            ticker = candidate['ticker']
            name = candidate['name']

            try:
                rsi, bar_count = build_rsi_series(
                    self.client, ticker, period=cfg.RSI_PERIOD
                )
            except Exception as e:
                logger.warning("[%s] RSI 계산 실패: %s", ticker, e)
                continue

            if math.isnan(rsi):
                logger.info("[%s] RSI 계산 불가 (봉 부족)", ticker)
                continue

            if rsi > cfg.RSI_BUY_THRESHOLD:
                logger.info("[%s] RSI=%.1f > %.1f → 패스", ticker, rsi, cfg.RSI_BUY_THRESHOLD)
                continue

            # 매수 수량 계산
            price_info = self.client.get_price(ticker)
            current_price = price_info['current']
            if current_price <= 0:
                continue

            qty = max(1, cfg.ORDER_AMOUNT // current_price)

            try:
                order = self.client.place_order(ticker, qty, price=0, is_buy=True)
                pos = Position(
                    ticker=ticker,
                    name=name,
                    qty=qty,
                    buy_price=float(current_price),
                    buy_time=datetime.now(),
                    gap_pct=candidate['gap_pct'],
                    rsi_at_buy=round(rsi, 2),
                    order_no=order.get('ODNO', ''),
                )
                self.positions.append(pos)
                buy_list.append(pos)

                logger.info(
                    "✅ 매수 완료 | %s(%s) | %d주 | RSI=%.1f | 갭=%.1f%%",
                    name, ticker, qty, rsi, candidate['gap_pct']
                )

                if self.slack:
                    self.slack.send(
                        f"🟢 *매수* | {name}({ticker})\n"
                        f"가격: {current_price:,}원 | 수량: {qty}주\n"
                        f"RSI: {rsi:.1f} | 갭: {candidate['gap_pct']:+.1f}%"
                    )

            except Exception as e:
                logger.error("[%s] 매수 주문 실패: %s", ticker, e)

        return buy_list

    # ── 모니터링 ──────────────────────────────────────────────────────────────

    def monitor(self) -> list[Position]:
        """
        오픈 포지션 모니터링 — 익절(+3%) / 손절(-2%) 조건 체크.
        반환: 청산된 포지션 목록
        """
        closed = []
        for pos in self.positions:
            if not pos.is_open:
                continue
            try:
                info = self.client.get_price(pos.ticker)
                current_price = info['current']
                pnl = pos.pnl_pct(current_price)

                if pnl >= cfg.TAKE_PROFIT_PCT:
                    reason = 'take_profit'
                elif pnl <= cfg.STOP_LOSS_PCT:
                    reason = 'stop_loss'
                else:
                    continue

                self._close_position(pos, current_price, reason)
                closed.append(pos)

            except Exception as e:
                logger.warning("[%s] 모니터링 오류: %s", pos.ticker, e)

        return closed

    def close_all_eod(self):
        """장 종료 전 잔여 포지션 전량 시장가 청산"""
        for pos in self.positions:
            if not pos.is_open:
                continue
            try:
                info = self.client.get_price(pos.ticker)
                self._close_position(pos, info['current'], 'eod')
            except Exception as e:
                logger.error("[%s] 장마감 청산 실패: %s", pos.ticker, e)

    def _close_position(self, pos: Position, current_price: int, reason: str):
        try:
            self.client.place_order(pos.ticker, pos.qty, price=0, is_buy=False)
        except Exception as e:
            logger.error("[%s] 매도 주문 실패: %s", pos.ticker, e)
            return

        pos.exit_price = float(current_price)
        pos.exit_time = datetime.now()
        pos.exit_reason = reason

        pnl_pct = pos.pnl_pct(current_price)
        pnl_amt = pos.pnl_amount(current_price)
        emoji = '💰' if pnl_pct > 0 else '🔴'
        reason_kr = {'take_profit': '익절', 'stop_loss': '손절', 'eod': '장마감'}.get(reason, reason)

        logger.info(
            "%s %s | %s(%s) | %+.2f%% | %+d원 | %s",
            emoji, reason_kr, pos.name, pos.ticker, pnl_pct, pnl_amt, reason_kr
        )

        if self.sheets:
            self.sheets.log_trade(pos)

        if self.slack:
            self.slack.send(
                f"{emoji} *{reason_kr}* | {pos.name}({pos.ticker})\n"
                f"매수: {pos.buy_price:,.0f}원 → 매도: {current_price:,}원\n"
                f"손익: {pnl_pct:+.2f}% ({pnl_amt:+,}원) | 수량: {pos.qty}주"
            )

    # ── 일일 손익 집계 ─────────────────────────────────────────────────────────

    def daily_summary(self) -> dict:
        today = datetime.now().date()
        today_positions = [
            p for p in self.positions
            if p.buy_time.date() == today
        ]
        closed = [p for p in today_positions if not p.is_open]
        total_pnl = sum(p.pnl_amount(p.exit_price) for p in closed if p.exit_price)
        wins = sum(1 for p in closed if p.exit_price and p.exit_price > p.buy_price)
        losses = len(closed) - wins

        return {
            'date': today.isoformat(),
            'trades': len(closed),
            'wins': wins,
            'losses': losses,
            'win_rate': wins / len(closed) * 100 if closed else 0,
            'total_pnl': total_pnl,
            'positions': today_positions,
        }
