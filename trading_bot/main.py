#!/usr/bin/env python3
"""
StockPredict 자동매매 봇 — 한국투자증권 KIS API
전략: KOSPI 시총 상위 30 갭다운(-2%) + RSI(14)≤30 매수 → +3% 익절 / -2% 손절

실행:
  python main.py            # 실제 스케줄러 (매일 09:00-15:40)
  python main.py --test     # 즉시 1회 실행 (기능 테스트용)
  python main.py --dry-run  # 주문 없이 시뮬레이션
"""
import sys
import logging
import argparse
from datetime import datetime
import pytz

from config import cfg

# ── 로깅 설정 ────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler('trading_bot.log', encoding='utf-8'),
    ],
)
logger = logging.getLogger(__name__)
KST = pytz.timezone('Asia/Seoul')

# ── 전역 상태 ─────────────────────────────────────────────────────────────────
_candidates: list[dict] = []


def build_components(dry_run: bool = False):
    """클라이언트 및 전략 컴포넌트 초기화"""
    from src.api.kis_client import KISClient
    from src.strategy.screener import GapDownScreener
    from src.strategy.trader import Trader
    from src.notifications.google_sheets import SheetsLogger
    from src.notifications.slack_notifier import SlackNotifier

    kis = KISClient(
        app_key=cfg.APP_KEY,
        app_secret=cfg.APP_SECRET,
        account_no=cfg.ACCOUNT_NO,
        is_paper=cfg.IS_PAPER,
    )
    screener = GapDownScreener(kis)

    sheets = None
    if cfg.GOOGLE_SHEET_ID and cfg.GOOGLE_CREDENTIALS_FILE:
        try:
            sheets = SheetsLogger(cfg.GOOGLE_CREDENTIALS_FILE, cfg.GOOGLE_SHEET_ID)
        except Exception as e:
            logger.warning("Google Sheets 비활성화: %s", e)

    slack = None
    if cfg.SLACK_BOT_TOKEN:
        slack = SlackNotifier(cfg.SLACK_BOT_TOKEN, cfg.SLACK_CHANNEL)

    trader = Trader(kis, sheets_logger=sheets, slack=slack)

    return kis, screener, trader, slack


# ── 스케줄 작업 ───────────────────────────────────────────────────────────────

def job_morning_screen(screener, slack):
    """09:00 갭다운 후보 종목 선별"""
    global _candidates
    logger.info("=" * 60)
    logger.info("09:00 — 갭다운 스크리닝 시작")
    logger.info("=" * 60)

    _candidates = screener.screen(threshold_pct=cfg.GAP_DOWN_THRESHOLD)

    if slack:
        if _candidates:
            lines = [f"🔍 *갭다운 후보 {len(_candidates)}종목* (임계값 {cfg.GAP_DOWN_THRESHOLD:+.1f}%)"]
            for c in _candidates:
                lines.append(f"  • {c['name']}({c['ticker']}) 갭: {c['gap_pct']:+.1f}%")
            slack.send('\n'.join(lines))
        else:
            slack.send(f"🔍 갭다운 후보 없음 (임계값 {cfg.GAP_DOWN_THRESHOLD:+.1f}%)")


def job_rsi_and_buy(trader):
    """09:10 — RSI 확인 후 매수"""
    global _candidates
    if not _candidates:
        logger.info("09:10 — 매수 후보 없음, 스킵")
        return

    logger.info("09:10 — RSI 분석 및 매수 시작 (%d후보)", len(_candidates))
    bought = trader.evaluate_and_buy(_candidates)
    logger.info("09:10 — 매수 완료: %d종목", len(bought))


def job_monitor(trader):
    """익절/손절 모니터링 (30초 간격)"""
    now = datetime.now(KST).time()
    from datetime import time as dtime
    if now < dtime(9, 10) or now > dtime(15, 20):
        return

    open_count = sum(1 for p in trader.positions if p.is_open)
    if open_count == 0:
        return

    closed = trader.monitor()
    if closed:
        logger.info("모니터링: %d포지션 청산", len(closed))


def job_eod_close(trader):
    """15:20 — 잔여 포지션 강제 청산"""
    logger.info("15:20 — 장마감 전 잔여 포지션 청산")
    trader.close_all_eod()


def job_daily_report(trader, sheets, slack):
    """15:40 — 일일 손익 보고서 발송"""
    logger.info("15:40 — 일일 손익 보고서 생성")
    summary = trader.daily_summary()

    logger.info(
        "일일 결과 | 거래 %d건 | 승: %d 패: %d | 손익: %+,d원",
        summary['trades'], summary['wins'], summary['losses'], summary['total_pnl']
    )

    if sheets:
        sheets.log_daily_summary(summary)
    if slack:
        slack.send_daily_report(summary)


# ── 스케줄러 설정 ─────────────────────────────────────────────────────────────

def run_scheduler(dry_run: bool = False):
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    cfg.validate()
    kis, screener, trader, slack = build_components(dry_run=dry_run)

    scheduler = BlockingScheduler(timezone=KST)

    # 09:00 갭다운 스크리닝
    scheduler.add_job(
        lambda: job_morning_screen(screener, slack),
        CronTrigger(day_of_week='mon-fri', hour=9, minute=0, timezone=KST),
        id='morning_screen',
    )
    # 09:10 RSI & 매수
    scheduler.add_job(
        lambda: job_rsi_and_buy(trader),
        CronTrigger(day_of_week='mon-fri', hour=9, minute=10, timezone=KST),
        id='rsi_buy',
    )
    # 09:10 ~ 15:20 포지션 모니터링 (30초 간격)
    scheduler.add_job(
        lambda: job_monitor(trader),
        'interval', seconds=30,
        id='monitor',
    )
    # 15:20 장마감 전 청산
    scheduler.add_job(
        lambda: job_eod_close(trader),
        CronTrigger(day_of_week='mon-fri', hour=15, minute=20, timezone=KST),
        id='eod_close',
    )
    # 15:40 일일 보고서
    scheduler.add_job(
        lambda: job_daily_report(trader, None, slack),
        CronTrigger(day_of_week='mon-fri', hour=15, minute=40, timezone=KST),
        id='daily_report',
    )

    mode = "모의투자" if cfg.IS_PAPER else "🚨 실전투자"
    logger.info("=" * 60)
    logger.info("  StockPredict 자동매매 봇 시작")
    logger.info("  모드: %s", mode)
    logger.info("  계좌: %s", cfg.ACCOUNT_NO)
    logger.info("  전략: 갭다운 %.1f%% + RSI(%d)≤%.0f → +%.0f%% / %.0f%%",
                cfg.GAP_DOWN_THRESHOLD, cfg.RSI_PERIOD, cfg.RSI_BUY_THRESHOLD,
                cfg.TAKE_PROFIT_PCT, cfg.STOP_LOSS_PCT)
    logger.info("  최대 종목: %d  |  종목당 금액: %s원",
                cfg.MAX_POSITIONS, f"{cfg.ORDER_AMOUNT:,}")
    logger.info("=" * 60)

    if slack:
        slack.send(
            f"🤖 *StockPredict 자동매매 봇 시작*\n"
            f"모드: {mode} | 계좌: {cfg.ACCOUNT_NO}\n"
            f"전략: 갭다운 {cfg.GAP_DOWN_THRESHOLD:+.1f}% + RSI≤{cfg.RSI_BUY_THRESHOLD:.0f}"
        )

    try:
        scheduler.start()
    except KeyboardInterrupt:
        logger.info("봇 종료 (KeyboardInterrupt)")
        scheduler.shutdown()


# ── 즉시 테스트 모드 ──────────────────────────────────────────────────────────

def run_test():
    """--test 플래그: 스케줄 없이 전 과정 1회 즉시 실행"""
    cfg.validate()
    logger.info("=== TEST MODE: 즉시 1회 실행 ===")
    kis, screener, trader, slack = build_components()

    # 잔고 확인
    try:
        bal = kis.get_balance()
        logger.info("예수금: %s원 | 총평가: %s원",
                    f"{bal['cash']:,}", f"{bal['total_eval']:,}")
    except Exception as e:
        logger.error("잔고 조회 실패: %s", e)

    # 스크리닝
    job_morning_screen(screener, slack)
    logger.info("후보: %d종목", len(_candidates))

    # RSI & 매수
    job_rsi_and_buy(trader)

    # 모니터링 1회
    job_monitor(trader)

    # 일일 요약
    job_daily_report(trader, None, slack)

    logger.info("=== TEST MODE 완료 ===")


# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description='StockPredict KIS 자동매매 봇')
    parser.add_argument('--test', action='store_true', help='즉시 1회 실행 테스트')
    parser.add_argument('--dry-run', action='store_true', help='주문 없이 시뮬레이션')
    args = parser.parse_args()

    if args.test:
        run_test()
    else:
        run_scheduler(dry_run=args.dry_run)


if __name__ == '__main__':
    main()
