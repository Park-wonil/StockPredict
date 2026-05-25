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
from pathlib import Path

# trading_bot/ 로컬 src가 최우선, 부모 프로젝트 src는 fallback
_BOT = Path(__file__).resolve().parent   # trading_bot/  (로컬 src 우선)
_ROOT = Path(__file__).resolve().parent.parent  # StockPredict/  (risk, execution 등 공유 모듈)
for _p in (_ROOT, _BOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
# 실행 위치와 무관하게 trading_bot/ src가 항상 첫 번째
if str(_BOT) in sys.path and sys.path.index(str(_BOT)) != 0:
    sys.path.remove(str(_BOT))
    sys.path.insert(0, str(_BOT))
import argparse
import logging
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
import pytz

# pykrx 내부 logger가 % 포함 예외 메시지로 Logging error를 발생시키므로 차단
for _noisy in ("pykrx", "pykrx.website", "requests", "urllib3"):
    logging.getLogger(_noisy).setLevel(logging.CRITICAL)

from config import cfg
from src.market.clock import build_market_clock, is_buy_window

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
_last_offhours_phase_key: str | None = None
_last_scan_slack_key: str | None = None


def _format_scan_summary(
    signal: dict,
    *,
    bought_count: int | None = None,
    skips: list[dict] | None = None,
) -> str:
    payload = signal.get("payload", {}) if signal else {}
    rejects = payload.get("reject_reasons") or {}
    candidates = payload.get("candidates") or []
    reject_text = ", ".join(
        f"{k} {v}" for k, v in sorted(rejects.items(), key=lambda item: item[1], reverse=True)[:4]
    ) or "없음"
    candidate_text = ", ".join(
        f"{c.get('name') or c.get('ticker')}({c.get('ticker')}) {float(c.get('gap_pct') or 0):+.1f}%"
        for c in candidates[:5]
    ) or "없음"
    bought_text = "" if bought_count is None else f"\n• 모의매수 발생: {bought_count}건"
    skip_text = ""
    if skips:
        skip_text = "\n• 매수 전 차단: " + ", ".join(
            f"{(row.get('payload') or {}).get('name') or (row.get('payload') or {}).get('ticker')}"
            f"/{(row.get('payload') or {}).get('reason', 'unknown')}"
            for row in skips[:5]
        )
    return (
        "📊 *장중 스캔 요약*\n"
        f"• 대상: {payload.get('universe_name', cfg.UNIVERSE_NAME)} {payload.get('universe_size', cfg.UNIVERSE_SIZE)}개\n"
        f"• 갭다운 통과: {payload.get('gap_passed', 0)}개\n"
        f"• 최종 후보: {payload.get('candidate_count', len(candidates))}개\n"
        f"• 주요 탈락: {reject_text}\n"
        f"• 후보: {candidate_text}"
        f"{bought_text}"
        f"{skip_text}"
    )


def _maybe_send_scan_summary(slack, *, bought_count: int | None = None) -> None:
    """Send a throttled operator-visible scan explanation to Slack."""
    global _last_scan_slack_key
    if not slack:
        return
    try:
        from src.core import EventStore
        latest = EventStore().latest(limit=1, event_type="strategy_signal")
        signal = latest[0] if latest else None
        payload = signal.get("payload", {}) if signal else {}
        signal_id = int((signal or {}).get("id", 0) or 0)
        skips = [
            row for row in EventStore().latest(limit=8, event_type="buy_skip")
            if int(row.get("id", 0) or 0) > signal_id
        ]
        now_dt = datetime.now(KST)
        bucket = now_dt.strftime("%Y%m%d%H")
        candidate_count = int(payload.get("candidate_count") or 0)
        gap_passed = int(payload.get("gap_passed") or 0)
        # No-candidate scans are sent at most hourly. Candidate scans are sent
        # when the count changes, so the operator can distinguish "no signal"
        # from downstream buy blocking without watching SQLite.
        key = f"{bucket}:{gap_passed}:{candidate_count}:{bought_count}"
        if candidate_count == 0:
            key = f"{bucket}:no_candidates"
        if key == _last_scan_slack_key:
            return
        _last_scan_slack_key = key
        slack.send(_format_scan_summary(signal or {}, bought_count=bought_count, skips=skips))
    except Exception:
        logger.debug("장중 스캔 Slack 요약 전송 실패", exc_info=True)


def _init_telemetry() -> None:
    """execution telemetry 초기화 — 실패해도 봇 구동에 영향 없음."""
    try:
        from src.execution.telemetry import telemetry, start_metrics_server
        telemetry.init()
        start_metrics_server(port=9100)
        logger.info("[TELEMETRY] ExecutionTelemetryService initialized")
    except Exception as e:
        logger.warning("[TELEMETRY] init failed (non-fatal): %s", e)


def build_components(dry_run: bool = False):
    """클라이언트 및 전략 컴포넌트 초기화"""
    _init_telemetry()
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
    if _is_configured_google_sheets():
        try:
            sheets = SheetsLogger(cfg.GOOGLE_CREDENTIALS_FILE, cfg.GOOGLE_SHEET_ID)
        except Exception as e:
            logger.warning("Google Sheets 비활성화: %s", e)
    else:
        logger.info("Google Sheets 비활성화: 설정 없음 또는 예시값")

    slack = None
    if _is_configured_slack():
        slack = SlackNotifier(cfg.SLACK_BOT_TOKEN, cfg.SLACK_CHANNEL)
    else:
        logger.info("Slack 비활성화: 설정 없음 또는 예시값")

    trader = Trader(kis, sheets_logger=sheets, slack=slack, dry_run=dry_run)

    return kis, screener, trader, slack


def _is_configured_google_sheets() -> bool:
    if not cfg.GOOGLE_SHEET_ID or not cfg.GOOGLE_CREDENTIALS_FILE:
        return False
    if cfg.GOOGLE_SHEET_ID == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgVE2upms":
        return False
    return Path(cfg.GOOGLE_CREDENTIALS_FILE).exists()


def _is_configured_slack() -> bool:
    token = cfg.SLACK_BOT_TOKEN.strip()
    if not token:
        return False
    if "xxxxxxxx" in token.lower():
        return False
    return token.startswith("xoxb-") or token.startswith("xapp-")


# ── 스케줄 작업 ───────────────────────────────────────────────────────────────

def job_scan_and_buy(screener, trader, slack):
    """5분 간격 — 갭다운+RSI 스캔 후 즉시 매수 (09:00~15:00)"""
    global _candidates, _last_offhours_phase_key
    now_dt = datetime.now(KST)
    clock = build_market_clock(now_dt)
    if not clock["is_buy_window"]:
        phase_key = f"{now_dt.date()}:{clock['phase']}"
        if phase_key != _last_offhours_phase_key:
            _last_offhours_phase_key = phase_key
            try:
                from src.core import EventStore
                EventStore().append(
                    "offhours_status",
                    "job_scan_and_buy",
                    {
                        "phase": clock["phase"],
                        "label": clock["label"],
                        "next_buy_start": clock["next_buy_start"],
                        "reason": "outside_buy_window",
                        "action": clock["next_action"],
                    },
                    severity="INFO",
                )
            except Exception:
                logger.debug("장외 상태 이벤트 기록 실패", exc_info=True)
            logger.info("장외 상태: %s — %s", clock["label"], clock["next_action"])
        return

    prev_tickers = {c["ticker"] for c in _candidates}
    _candidates = screener.screen(threshold_pct=cfg.GAP_DOWN_THRESHOLD)

    new_candidates = [c for c in _candidates if c["ticker"] not in prev_tickers]
    if new_candidates and slack:
        lines = [f"🔍 *신규 갭다운 후보 {len(new_candidates)}종목* (임계값 {cfg.GAP_DOWN_THRESHOLD:+.1f}%)"]
        for c in new_candidates:
            lines.append(f"  • {c['name']}({c['ticker']}) 갭: {c['gap_pct']:+.1f}%")
        slack.send('\n'.join(lines))

    if not _candidates:
        logger.debug("스캔 %s — 후보 없음", now_dt.strftime("%H:%M"))
        _maybe_send_scan_summary(slack, bought_count=0)
        return

    logger.info("스캔 %s — %d종목 후보", now_dt.strftime("%H:%M"), len(_candidates))
    bought = trader.evaluate_and_buy(_candidates)
    _maybe_send_scan_summary(slack, bought_count=len(bought))
    if bought:
        logger.info("매수 완료: %d종목", len(bought))


def job_offhours_prepare(screener, slack=None) -> list[dict]:
    """장외 후보 준비. 주문은 하지 않고 다음 장 시작 후 재검증할 watchlist만 남긴다."""
    global _candidates
    clock = build_market_clock()
    _candidates = screener.screen(threshold_pct=cfg.GAP_DOWN_THRESHOLD)
    candidates = [
        {
            "ticker": c.get("ticker"),
            "name": c.get("name"),
            "gap_pct": c.get("gap_pct"),
            "volume_ratio": c.get("volume_ratio"),
            "atr": c.get("atr"),
            "score": c.get("score"),
            "sector": c.get("sector"),
        }
        for c in _candidates[:20]
    ]
    try:
        from src.core import EventStore
        EventStore().append(
            "offhours_plan",
            "job_offhours_prepare",
            {
                "phase": clock["phase"],
                "label": clock["label"],
                "next_buy_start": clock["next_buy_start"],
                "candidate_count": len(_candidates),
                "candidates": candidates,
                "policy": "no_orders_outside_buy_window_revalidate_at_open",
            },
            severity="INFO",
        )
    except Exception:
        logger.debug("장외 준비 이벤트 기록 실패", exc_info=True)
    logger.info("장외 준비 완료 | 후보=%d | 다음 매수창=%s", len(_candidates), clock["next_buy_start"])
    if candidates and slack:
        lines = [f"🧭 *장외 후보 준비 {len(_candidates)}종목* — 다음 장 시작 후 재검증"]
        for c in candidates[:5]:
            lines.append(f"  • {c.get('name')}({c.get('ticker')}) 갭: {float(c.get('gap_pct') or 0):+.1f}%")
        slack.send("\n".join(lines))
    return _candidates


def job_dart_prescan():
    """08:55 — 장 시작 직전 DART 공시 캐시 프리워밍.

    전날 밤 수집한 후보 종목(_candidates)의 DART 위험 분류를 미리 조회해
    6시간 캐시에 저장. 이후 09:00 매수 스캔에서 DART API 호출 없이 즉시 판단.
    DART API 키가 없으면 건너뜀.
    """
    if not cfg.DART_FILTER_ENABLED or not cfg.DART_API_KEY:
        return
    global _candidates
    tickers = [c.get("ticker") for c in _candidates if c.get("ticker")]
    if not tickers:
        return
    try:
        from src.market.dart_filter import check_dart_risk_batch
        results = check_dart_risk_batch(tickers, cfg.DART_API_KEY, cfg.DART_LOOKBACK_DAYS)
        blocked = [t for t, r in results.items() if not r.is_tradeable]
        caution = [t for t, r in results.items() if r.risk_level == 'CAUTION']
        logger.info(
            "DART 프리스캔 완료 | %d종목 | 차단=%d | 주의=%d",
            len(tickers), len(blocked), len(caution),
        )
    except Exception as e:
        logger.warning("DART 프리스캔 실패 (장 시작 시 온디맨드 조회로 대체): %s", e)


def job_ai_committee_candidates():
    """스크리닝 후보에 대해서만 비용 제한 AI 위원회 분석."""
    from src.ai import LocalInvestmentCommittee

    committee = LocalInvestmentCommittee()
    decisions = committee.analyze_strategy_candidates()
    logger.info("AI 위원회 후보 분석 완료: %d건", len(decisions))


def job_monitor(trader):
    """익절/손절 모니터링 (30초 간격)"""
    clock = build_market_clock()
    if not clock["is_monitor_window"]:
        return

    open_count = sum(1 for p in trader.positions if p.is_open)
    if open_count == 0:
        return

    closed = trader.monitor()
    if closed:
        logger.info("모니터링: %d포지션 청산", len(closed))


def job_eod_close(trader):
    """15:20 — 잔여 포지션 강제 청산"""
    clock = build_market_clock()
    if not clock["is_trading_day"]:
        logger.info("휴장일 — 장마감 청산 스킵 | %s", clock["label"])
        return
    logger.info("15:20 — 장마감 전 잔여 포지션 청산")
    trader.close_all_eod()


def job_daily_report(trader, sheets, slack):
    """15:40 — 일일 손익 보고서 발송"""
    clock = build_market_clock()
    if not clock["is_trading_day"]:
        logger.info("휴장일 — 일일 보고서 스킵 | %s", clock["label"])
        return
    logger.info("15:40 — 일일 손익 보고서 생성")
    summary = trader.daily_summary()

    pnl = summary['total_pnl']
    logger.info(
        "일일 결과 | 거래 %d건 | 승: %d 패: %d | 손익: %s원",
        summary['trades'], summary['wins'], summary['losses'],
        f"{pnl:+,}"
    )

    if sheets:
        sheets.log_daily_summary(summary)
    if slack:
        slack.send_daily_report(summary)


def job_slack_reliability(slack):
    """Retry queued Slack alerts and detect missing trade alerts."""
    if not slack:
        return
    try:
        slack.flush_pending()
        missing = slack.detect_missing_trade_alerts()
        if missing:
            logger.warning("Slack 매매 알림 누락 후보: %s", ",".join(missing[:10]))
    except Exception as exc:
        logger.warning("Slack reliability 점검 실패: %s", exc)


# ── 스케줄러 설정 ─────────────────────────────────────────────────────────────

def run_scheduler(dry_run: bool = False, realtime_monitor: bool = True):
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    cfg.validate()
    kis, screener, trader, slack = build_components(dry_run=dry_run)
    try:
        trader.validate_restart_state()
    except Exception as _recovery_err:
        logger.warning("재시작 상태 점검 실패: %s", _recovery_err)

    # ── 대시보드에 Trader 참조 주입 (실시간 포지션 API) ────────────────────────
    try:
        from src.dashboard.server import set_live_trader
        set_live_trader(trader)
    except Exception as _srv_err:
        logger.warning("대시보드 포지션 API 연결 실패: %s", _srv_err)

    # ── WebSocket 실시간 포지션 모니터 (daemon 스레드) ────────────────────────
    ws_monitor = None
    if realtime_monitor:
        try:
            from src.strategy.realtime_monitor import RealtimePositionMonitor
            ws_monitor = RealtimePositionMonitor(trader)
            ws_monitor.start()
            trader._ws_monitor_active = True
        except Exception as _ws_err:
            logger.warning("실시간 WS 모니터 시작 실패 (REST 폴링으로 대체): %s", _ws_err)

    scheduler = BlockingScheduler(timezone=KST)

    # 5분마다 갭다운+RSI 스캔 및 매수 (09:00~15:00, 함수 내 시간 가드)
    scheduler.add_job(
        lambda: job_scan_and_buy(screener, trader, slack),
        'interval', minutes=5,
        id='scan_and_buy',
    )
    scheduler.add_job(
        lambda: job_offhours_prepare(screener, slack),
        CronTrigger(day_of_week='mon-fri', hour=8, minute=50, timezone=KST),
        id='preopen_prepare',
    )
    scheduler.add_job(
        lambda: job_offhours_prepare(screener, slack),
        CronTrigger(day_of_week='mon-fri', hour=20, minute=30, timezone=KST),
        id='afterhours_prepare',
    )
    # 08:55 DART 공시 캐시 프리워밍 (장 시작 직전 — 09:00 매수 지연 방지)
    scheduler.add_job(
        job_dart_prescan,
        CronTrigger(day_of_week='mon-fri', hour=8, minute=55, timezone=KST),
        id='dart_prescan',
    )
    # 09:12 스크리닝 후보 AI 위원회 분석 (비용 제한)
    scheduler.add_job(
        job_ai_committee_candidates,
        CronTrigger(day_of_week='mon-fri', hour=9, minute=12, timezone=KST),
        id='ai_committee_candidates',
    )
    # 포지션 모니터링 — WS 활성 시 60초(이중 안전망), WS 비활성 시 30초(단독)
    monitor_interval = 60 if (ws_monitor is not None) else 30
    scheduler.add_job(
        lambda: job_monitor(trader),
        'interval', seconds=monitor_interval,
        id='monitor',
    )
    scheduler.add_job(
        lambda: job_slack_reliability(slack),
        'interval', minutes=1,
        id='slack_reliability',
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
    logger.info("=" * 70)
    logger.info("  StockPredict 퀀트 자동매매 봇 시작")
    logger.info("  모드: %s | 계좌: %s", mode, cfg.ACCOUNT_NO)
    logger.info("  전략: 갭다운 %.1f%% + RSI(%d)≤%.0f | 신호최소점수=%d",
                cfg.GAP_DOWN_THRESHOLD, cfg.RSI_PERIOD, cfg.RSI_BUY_THRESHOLD,
                cfg.MIN_SIGNAL_SCORE)
    logger.info("  손절: ATR×%.1f | 1차익절: ATR×%.1f | 2차: ATR×%.1f",
                cfg.ATR_STOP_MULT, cfg.ATR_TP1_MULT, cfg.ATR_TP2_MULT)
    logger.info("  Kelly: 기본=%.0f%% 최대=%.0f%% 최소거래=%d건",
                cfg.KELLY_FRACTION_DEFAULT * 100, cfg.KELLY_MAX_FRACTION * 100,
                cfg.KELLY_MIN_TRADES)
    logger.info("  리스크: 트레이드당=%.1f%% | 시간스탑=%.1fh | MA60이탈=-15%%",
                cfg.RISK_PER_TRADE_PCT, cfg.TIME_STOP_HOURS)
    order_mode = f"동적({cfg.DYNAMIC_ORDER_MAX_PCT:.0f}%포트 클램핑 {cfg.DYNAMIC_ORDER_MIN_KRW//10000}만~{cfg.DYNAMIC_ORDER_MAX_KRW//10000}만원)" if cfg.ORDER_AMOUNT_MODE == 'dynamic' else f"고정 {cfg.ORDER_AMOUNT//10000}만원"
    logger.info("  주문금액: %s | 지정가진입=%s | DART필터=%s",
                order_mode,
                f"O(할인{cfg.LIMIT_ENTRY_DISCOUNT_PCT:.1f}%)" if cfg.USE_LIMIT_ORDER_ENTRY else "X(시장가)",
                f"O({cfg.DART_API_KEY[:8]}...)" if cfg.DART_API_KEY else "X(API키없음)")
    logger.info("  최대 종목: %d | 섹터당: %d | 유니버스: %s %d종목",
                cfg.MAX_POSITIONS, cfg.MAX_SECTOR_STOCKS,
                cfg.UNIVERSE_NAME, cfg.UNIVERSE_SIZE)
    ws_mode = f"WS 실시간 모니터 활성 (REST 폴링 {monitor_interval}s 이중안전망)" if ws_monitor else "WS 비활성 → REST 폴링 30s 단독"
    logger.info("  포지션 모니터: %s", ws_mode)
    logger.info("=" * 70)

    if slack:
        slack.send(
            f"🤖 *StockPredict 퀀트 자동매매 봇 시작*\n"
            f"모드: {mode} | 계좌: {cfg.ACCOUNT_NO}\n"
            f"전략: 갭다운 {cfg.GAP_DOWN_THRESHOLD:+.1f}% + RSI≤{cfg.RSI_BUY_THRESHOLD:.0f}\n"
            f"손절: ATR×{cfg.ATR_STOP_MULT} | 1차익절: ATR×{cfg.ATR_TP1_MULT} | 2차: ATR×{cfg.ATR_TP2_MULT}\n"
            f"Kelly={cfg.KELLY_FRACTION_DEFAULT*100:.0f}%(기본) | 신호최소점수={cfg.MIN_SIGNAL_SCORE} | "
            f"유니버스={cfg.UNIVERSE_NAME} {cfg.UNIVERSE_SIZE}종목"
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

    # 스캔 + 매수 1회 (테스트는 시간 무관하게 강제 실행)
    global _candidates
    _candidates = screener.screen(threshold_pct=cfg.GAP_DOWN_THRESHOLD)
    logger.info("후보: %d종목", len(_candidates))
    if _candidates:
        bought = trader.evaluate_and_buy(_candidates)
        logger.info("매수 완료: %d종목", len(bought))

    # 모니터링 1회
    job_monitor(trader)

    # 일일 요약
    job_daily_report(trader, None, slack)

    logger.info("=== TEST MODE 완료 ===")


def run_scan_once() -> int:
    """주문 없이 현재 유니버스 스크리닝만 1회 실행."""
    cfg.validate()
    _, screener, _, _ = build_components(dry_run=True)
    candidates = screener.screen(threshold_pct=cfg.GAP_DOWN_THRESHOLD)
    logger.info(
        "스캔 완료 | 유니버스=%s %d종목 | 후보=%d종목",
        cfg.UNIVERSE_NAME,
        cfg.UNIVERSE_SIZE,
        len(candidates),
    )
    for c in candidates[:20]:
        logger.info(
            " - %s(%s) | 갭=%+.2f%% | 거래량=%.2fx | ATR=%s | 점수=%.3f",
            c.get("name") or c["ticker"],
            c["ticker"],
            c.get("gap_pct") or 0,
            c.get("volume_ratio") or 0,
            f"{c.get('atr'):,.0f}" if c.get("atr") else "N/A",
            c.get("score") or 0,
        )
    return 0


def run_offhours_prepare() -> int:
    """주문 없이 다음 장 준비용 후보 watchlist 생성."""
    cfg.validate()
    _, screener, _, slack = build_components(dry_run=True)
    candidates = job_offhours_prepare(screener, slack=None)
    clock = build_market_clock()
    logger.info(
        "장외 준비 결과 | 현재=%s | 다음매수창=%s | 후보=%d종목",
        clock["label"],
        clock["next_buy_start"],
        len(candidates),
    )
    return 0


def run_quant_optimize(
    *,
    start: str | None = None,
    end: str | None = None,
    top_n: int | None = None,
    strategy: str = 'baseline',
) -> int:
    """상위 유니버스 대상 갭다운 RSI 파라미터 최적화.

    strategy='quant'  → GapDownRSIQuantStrategy (MACD/BB/ATR 다중지표 필터)
    strategy='baseline' → GapDownRSIStrategy (기본 갭+RSI)
    """
    from src.backtest import optimize_gapdown_rsi, GapDownRSIQuantStrategy

    end_date = _parse_iso_date(end) if end else date.today()
    start_date = _parse_iso_date(start) if start else end_date - timedelta(days=365 * 2)
    top_n = top_n or cfg.UNIVERSE_SIZE
    tickers = _quant_universe_tickers(top_n)
    if not tickers:
        logger.error("퀀트 최적화 실패: 유니버스 종목이 없습니다.")
        return 1

    strategy_cls = GapDownRSIQuantStrategy if strategy == 'quant' else None
    strategy_label = "gapdown_rsi_quant (MACD+BB+ATR)" if strategy == 'quant' else "gapdown_rsi (기본)"
    logger.info(
        "퀀트 최적화 시작 | %s~%s | %d종목 | 전략=%s",
        start_date,
        end_date,
        len(tickers),
        strategy_label,
    )
    from src.backtest.engine import BacktestEngine
    from src.backtest.metrics import monte_carlo_simulation

    rows = optimize_gapdown_rsi(
        tickers,
        start_date,
        end_date,
        initial_capital=50_000_000,
        order_amount=cfg.ORDER_AMOUNT,
        max_positions=cfg.MAX_POSITIONS,
        strategy_cls=strategy_cls,
    )
    if not rows:
        logger.error("퀀트 최적화 결과 없음")
        return 1

    logger.info("상위 파라미터 TOP 5")
    for row in rows[:5]:
        p = row.params
        logger.info(
            "#%d score=%.2f | gap<=%.1f%% RSI<=%.0f TP=%.1f%% SL=%.1f%% | "
            "CAGR=%+.2f%% MDD=%.2f%% Sharpe=%.2f PF=%.2f 승률=%.1f%% 거래=%d",
            row.rank, row.score,
            p.gap_threshold_pct, p.rsi_buy_threshold,
            p.take_profit_pct, p.stop_loss_pct,
            row.cagr_pct, row.mdd_pct, row.sharpe_ratio,
            row.profit_factor, row.win_rate_pct, row.total_trades,
        )

    # ── Monte Carlo 강건성 검증 (최우수 파라미터 기준 5,000회 시뮬레이션) ─────
    logger.info("Monte Carlo 검증 시작 (최우수 파라미터, 5,000회 순열 시뮬레이션)...")
    try:
        best = rows[0]
        p = best.params
        StrategyCls = strategy_cls or __import__(
            'src.backtest.strategy', fromlist=['GapDownRSIStrategy']
        ).GapDownRSIStrategy
        strategy_inst = StrategyCls(
            gap_threshold_pct=p.gap_threshold_pct,
            rsi_buy_threshold=p.rsi_buy_threshold,
            take_profit_pct=p.take_profit_pct,
            stop_loss_pct=p.stop_loss_pct,
        )
        from src.backtest.optimizer import _load_ohlcv_once
        ohlcv_map = _load_ohlcv_once(tickers, start_date, end_date)
        engine = BacktestEngine(
            strategy=strategy_inst,
            initial_capital=50_000_000,
            order_amount=cfg.ORDER_AMOUNT,
            max_positions=cfg.MAX_POSITIONS,
            tickers=tickers,
        )
        bt_result = engine.run_from_ohlcv(ohlcv_map, start_date, end_date)
        mc = monte_carlo_simulation(bt_result.trades, n_sims=5_000, initial_capital=50_000_000)
        logger.info("=" * 60)
        logger.info("  Monte Carlo 강건성 검증 결과 (5,000회 순열)")
        logger.info("  실제 수익률: %+.2f%% (랜덤 분포 내 %d%%ile)", mc.actual_return_pct, mc.actual_return_percentile)
        logger.info("  수익 확률 (랜덤 순서): %.0f%%", mc.prob_positive * 100)
        logger.info("  랜덤이 실제보다 좋을 확률: %.0f%% %s",
                    mc.prob_outperform_actual * 100,
                    "← 낮을수록 전략 우월" if mc.prob_outperform_actual < 0.3 else "← 주의: 운의 가능성")
        logger.info("  MDD 시나리오 | 낙관(5%%):%.1f%% 중간:%.1f%% 극단(95%%):%.1f%%",
                    mc.mdd_p5, mc.mdd_p50, mc.mdd_p95)
        logger.info("  수익률 시나리오 | 하단(5%%):%+.1f%% 중간:%+.1f%% 상단(95%%):%+.1f%%",
                    mc.return_p5, mc.return_p50, mc.return_p95)
        logger.info("=" * 60)
    except Exception as _mc_err:
        logger.warning("Monte Carlo 검증 실패: %s", _mc_err)

    return 0


def run_quant_walkforward(
    *,
    start: str | None = None,
    end: str | None = None,
    top_n: int | None = None,
    strategy: str = 'baseline',
) -> int:
    """상위 유니버스 대상 갭다운 RSI 워크포워드 검증 + 강건성 분석.

    strategy='quant'  → GapDownRSIQuantStrategy (MACD/BB/ATR 다중지표 필터)
    strategy='baseline' → GapDownRSIStrategy (기본 갭+RSI)
    """
    from src.backtest import walk_forward_gapdown_rsi, GapDownRSIQuantStrategy

    end_date = _parse_iso_date(end) if end else date.today()
    start_date = _parse_iso_date(start) if start else end_date - timedelta(days=365 * 2)
    top_n = top_n or cfg.UNIVERSE_SIZE
    tickers = _quant_universe_tickers(top_n)
    if not tickers:
        logger.error("워크포워드 실패: 유니버스 종목이 없습니다.")
        return 1

    strategy_cls = GapDownRSIQuantStrategy if strategy == 'quant' else None
    strategy_label = "gapdown_rsi_quant" if strategy == 'quant' else "gapdown_rsi"
    logger.info(
        "워크포워드 시작 | %s~%s | %d종목 | train=180d test=30d | 전략=%s",
        start_date, end_date, len(tickers), strategy_label,
    )
    rows, summary = walk_forward_gapdown_rsi(
        tickers,
        start_date,
        end_date,
        initial_capital=50_000_000,
        order_amount=cfg.ORDER_AMOUNT,
        max_positions=cfg.MAX_POSITIONS,
        strategy_cls=strategy_cls,
    )
    if not rows:
        logger.error("워크포워드 결과 없음")
        return 1

    # ── 강건성 요약 ────────────────────────────────────────────────────────
    logger.info("=" * 60)
    logger.info("  워크포워드 강건성 분석 — %s", strategy_label)
    logger.info("=" * 60)
    logger.info(
        "  윈도우 수: %d | 수익 창출: %d개 (강건성 %.0f%%)",
        summary.windows, summary.profitable_windows,
        summary.robustness_score * 100,
    )
    logger.info(
        "  평균 검증 수익률: %+.2f%% | 평균 Sharpe: %.2f | 평균 MDD: %.2f%%",
        summary.avg_test_return_pct, summary.avg_test_sharpe, summary.avg_test_mdd_pct,
    )
    logger.info(
        "  최빈 파라미터: gap≤%.1f RSI≤%.0f | 파라미터 안정성: %.0f%%",
        summary.most_common_gap, summary.most_common_rsi,
        summary.param_stability_pct * 100,
    )
    logger.info(
        "  학습/검증 상관계수: %.2f %s | 총 검증 거래: %d건",
        summary.train_test_correlation,
        "(과최적화 위험 낮음)" if summary.train_test_correlation > 0 else "(과최적화 의심)",
        summary.total_test_trades,
    )
    logger.info("=" * 60)

    for row in rows[:8]:
        p = row.params
        logger.info(
            "W%d %s~%s | gap≤%.1f RSI≤%.0f TP=%.1f SL=%.1f | ret=%+.2f%% trades=%d PF=%.2f",
            row.window, row.test_start, row.test_end,
            p.gap_threshold_pct, p.rsi_buy_threshold,
            p.take_profit_pct, p.stop_loss_pct,
            row.test_total_return_pct, row.test_total_trades, row.test_profit_factor,
        )
    return 0


def _quant_universe_tickers(top_n: int) -> list[str]:
    try:
        from src.market import get_trading_value_top_universe

        rows = get_trading_value_top_universe(top_n=top_n)
        tickers = [str(row.get("ticker", "")).zfill(6) for row in rows if row.get("ticker")]
        if tickers:
            return tickers[:top_n]
    except Exception as exc:
        logger.warning("퀀트 유니버스 조회 실패, KOSPI_TOP30 폴백 사용: %s", exc)
    return list(cfg.KOSPI_TOP30)[:top_n]


def _parse_iso_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SystemExit(f"날짜 형식 오류: {value} (YYYY-MM-DD)") from exc


# ── 실시간 WebSocket 스트림 ───────────────────────────────────────────────

def run_realtime_stream(
    tickers: list[str],
    *,
    trades: bool = True,
    orderbook: bool = True,
    limit: int | None = None,
):
    """KIS WebSocket 실시간 체결/호가 수신."""
    import asyncio
    from src.api.kis_websocket import KISWebSocketClient

    cfg.validate()
    kis, _, _, _ = build_components(dry_run=True)
    ws = KISWebSocketClient(kis)

    async def _run():
        count = 0
        stream = ws.subscribe_market(tickers, trades=trades, orderbook=orderbook)
        try:
            async for event in stream:
                count += 1
                tr_id = event.get("tr_id", "")
                ticker = event.get("ticker", "")
                if "trade" in event:
                    trade = event["trade"]
                    logger.info(
                        "WS 체결 | %s | %s원 | 누적거래량=%s",
                        ticker, f"{trade.get('price', 0):,}", f"{trade.get('acc_volume', 0):,}"
                    )
                elif "orderbook" in event:
                    book = event["orderbook"]
                    logger.info(
                        "WS 호가 | %s | bid=%s ask=%s spread=%s",
                        ticker,
                        f"{book.get('best_bid', 0):,}",
                        f"{book.get('best_ask', 0):,}",
                        f"{book.get('spread', 0):,}",
                    )
                else:
                    logger.info("WS 이벤트 | tr_id=%s ticker=%s", tr_id, ticker)

                if limit is not None and count >= limit:
                    break
        finally:
            await stream.aclose()
            await asyncio.sleep(0.2)

    logger.info(
        "KIS WebSocket 스트림 시작 | tickers=%s trades=%s orderbook=%s limit=%s",
        ",".join(tickers), trades, orderbook, limit,
    )
    asyncio.run(_run())


def run_realtime_validation(
    tickers: list[str],
    *,
    trades: bool = True,
    orderbook: bool = True,
    limit: int = 10,
    timeout_sec: float = 60.0,
    min_trades: int = 1,
    min_orderbook: int = 1,
) -> int:
    """KIS WebSocket 실시간 수신을 pass/fail로 검증."""
    import asyncio
    from src.api.kis_websocket import KISWebSocketClient
    from src.core import EventStore

    cfg.validate()
    kis, _, _, _ = build_components(dry_run=True)
    store = EventStore()
    ws = KISWebSocketClient(kis, store=store)
    counts = {"trade": 0, "orderbook": 0, "control": 0, "raw": 0}

    async def _run() -> None:
        async with asyncio.timeout(timeout_sec):
            stream = ws.subscribe_market(tickers, trades=trades, orderbook=orderbook)
            try:
                async for event in stream:
                    if "trade" in event:
                        counts["trade"] += 1
                        trade = event["trade"]
                        logger.info(
                            "검증 WS 체결 | %s | %s원 | 누적거래량=%s",
                            event.get("ticker", ""),
                            f"{trade.get('price', 0):,}",
                            f"{trade.get('acc_volume', 0):,}",
                        )
                    elif "orderbook" in event:
                        counts["orderbook"] += 1
                        book = event["orderbook"]
                        logger.info(
                            "검증 WS 호가 | %s | bid=%s ask=%s spread=%s",
                            event.get("ticker", ""),
                            f"{book.get('best_bid', 0):,}",
                            f"{book.get('best_ask', 0):,}",
                            f"{book.get('spread', 0):,}",
                        )
                    elif event.get("type") == "control":
                        counts["control"] += 1
                    else:
                        counts["raw"] += 1

                    if counts["trade"] + counts["orderbook"] >= limit:
                        break
            finally:
                await stream.aclose()
                await asyncio.sleep(0.2)

    error = ""
    try:
        asyncio.run(_run())
    except TimeoutError:
        error = f"timeout after {timeout_sec:.0f}s"
    except Exception as exc:
        error = str(exc)

    expected = {
        "trade": min_trades if trades else 0,
        "orderbook": min_orderbook if orderbook else 0,
    }
    ok, reasons = _realtime_validation_result(counts, expected, error)
    payload = {
        "ok": ok,
        "tickers": tickers,
        "counts": counts,
        "expected": expected,
        "limit": limit,
        "timeout_sec": timeout_sec,
        "trades_enabled": trades,
        "orderbook_enabled": orderbook,
        "error": error,
        "reasons": reasons,
    }
    store.append(
        "realtime_validation",
        "main.run_realtime_validation",
        payload,
        severity="INFO" if ok else "ERROR",
    )

    if ok:
        logger.info(
            "실시간 검증 통과 | tickers=%s trade=%d/%d orderbook=%d/%d",
            ",".join(tickers),
            counts["trade"], expected["trade"],
            counts["orderbook"], expected["orderbook"],
        )
        return 0

    logger.error(
        "실시간 검증 실패 | tickers=%s trade=%d/%d orderbook=%d/%d | %s",
        ",".join(tickers),
        counts["trade"], expected["trade"],
        counts["orderbook"], expected["orderbook"],
        "; ".join(reasons),
    )
    return 1


def _realtime_validation_result(
    counts: dict[str, int],
    expected: dict[str, int],
    error: str = "",
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if error:
        reasons.append(error)
    if counts.get("trade", 0) < expected.get("trade", 0):
        reasons.append(
            f"trade events {counts.get('trade', 0)} < {expected.get('trade', 0)}"
        )
    if counts.get("orderbook", 0) < expected.get("orderbook", 0):
        reasons.append(
            f"orderbook events {counts.get('orderbook', 0)} < {expected.get('orderbook', 0)}"
        )
    return not reasons, reasons


def run_kis_check():
    """주문 없이 KIS 인증, 잔고, 대표 종목 현재가를 점검."""
    from src.api.kis_client import KISClient
    from src.core import EventStore

    events = EventStore()
    logger.info("KIS 연결 점검 시작 | 모드=%s | 계좌=%s", cfg.MODE_NAME, _mask_account(cfg.ACCOUNT_NO))
    try:
        cfg.validate()
    except Exception as e:
        logger.error("KIS 설정 검증 실패: %s", e)
        events.append("kis_check", "main.run_kis_check", {"stage": "config", "ok": False, "error": str(e)}, severity="ERROR")
        return 1

    kis = KISClient(
        app_key=cfg.APP_KEY,
        app_secret=cfg.APP_SECRET,
        account_no=cfg.ACCOUNT_NO,
        is_paper=cfg.IS_PAPER,
    )
    try:
        _ = kis.token
        logger.info("KIS 토큰 발급 성공")
        events.append("kis_check", "main.run_kis_check", {"stage": "token", "ok": True, "mode": cfg.MODE_NAME})
    except Exception as e:
        logger.error("KIS 토큰 발급 실패: %s", e)
        logger.error("확인 필요: 모의/실전 앱키 구분, App Secret, Open API 신청 상태, 계좌번호, KIS 포털 권한")
        events.append(
            "kis_check",
            "main.run_kis_check",
            {"stage": "token", "ok": False, "mode": cfg.MODE_NAME, "error": str(e)},
            severity="ERROR",
        )
        return 1

    try:
        bal = kis.get_balance()
        logger.info(
            "잔고 조회 성공 | 예수금=%s원 | 총평가=%s원 | 보유종목=%d",
            f"{bal.get('cash', 0):,}",
            f"{bal.get('total_eval', 0):,}",
            len(bal.get('positions', [])),
        )
        events.append(
            "kis_check",
            "main.run_kis_check",
            {
                "stage": "balance",
                "ok": True,
                "cash": bal.get("cash"),
                "total_eval": bal.get("total_eval"),
                "positions": len(bal.get("positions", [])),
            },
        )
    except Exception as e:
        logger.error("잔고 조회 실패: %s", e)
        events.append("kis_check", "main.run_kis_check", {"stage": "balance", "ok": False, "error": str(e)}, severity="ERROR")
        return 1

    try:
        price = kis.get_price('005930')
        logger.info(
            "현재가 조회 성공 | %s(%s)=%s원",
            price.get('name', '삼성전자'),
            price.get('ticker', '005930'),
            f"{price.get('current', 0):,}",
        )
        events.append(
            "kis_check",
            "main.run_kis_check",
            {
                "stage": "price",
                "ok": True,
                "ticker": price.get("ticker"),
                "name": price.get("name"),
                "current": price.get("current"),
            },
        )
    except Exception as e:
        logger.error("현재가 조회 실패: %s", e)
        events.append("kis_check", "main.run_kis_check", {"stage": "price", "ok": False, "error": str(e)}, severity="ERROR")
        return 1

    logger.info("KIS 연결 점검 완료")
    events.append("kis_check", "main.run_kis_check", {"stage": "complete", "ok": True, "mode": cfg.MODE_NAME})
    return 0


def run_ai_committee(ticker: str | None = None, *, candidates_only: bool = False):
    """로컬 deterministic AI 투자위원회 분석."""
    from src.ai import LocalInvestmentCommittee

    committee = LocalInvestmentCommittee()
    if candidates_only:
        decisions = committee.analyze_strategy_candidates()
        logger.info("AI 후보 분석 완료 | %d건", len(decisions))
        for decision in decisions:
            logger.info(
                " - %s | 신호=%s | 확신도=%.1f%% | 리스크=%.1f",
                decision.ticker,
                decision.final_signal,
                decision.confidence,
                decision.composite_risk_score,
            )
        return 0

    if not ticker:
        logger.error("AI 위원회 분석에는 종목코드가 필요합니다.")
        return 1

    decision = committee.analyze(ticker.strip().upper())
    logger.info(
        "AI 투자위원회 결과 | %s | 신호=%s | 확신도=%.1f%% | 리스크=%.1f | 이견=%s",
        decision.ticker,
        decision.final_signal,
        decision.confidence,
        decision.composite_risk_score,
        decision.disagreement_level,
    )
    for signal in decision.signals:
        logger.info(
            " - %s | %s | 확신도=%.1f%% | 리스크=%.1f",
            signal.title,
            signal.signal,
            signal.confidence,
            signal.risk_score,
        )
    return 0


def run_status():
    """현재 운영 상태를 터미널에 요약 출력."""
    from src.dashboard.state import build_dashboard_state

    state = build_dashboard_state()
    status = state["operational_status"]
    quant = state.get("quant_maturity", {})
    kis = state["kis_diagnostics"]
    ai_policy = state["ai_cost_policy"]
    latest_ai = state.get("ai_decision")

    print("StockPredict Trading OS 운영 상태")
    print(f"- 진행률: {status['progress_pct']}%")
    print(f"- 퀀트 코드 성숙도: {quant.get('code_maturity_pct', 0)}%")
    print(f"- 실시간 운용 준비도: {quant.get('live_readiness_pct', 0)}%")
    print(f"- 현재 단계: {status['phase']}")
    print(f"- 운용 모드: {'모의투자 전용' if state['active_mode'] == 'paper' else '실전투자'}")
    print(f"- KIS 점검: {kis['last_error_hint']}")
    print(f"- AI 비용 정책: {ai_policy['universe_name']} 상위 {ai_policy['universe_size']}개, 일일 {ai_policy['max_analyses_per_day']}종목")
    if latest_ai:
        payload = latest_ai.get("payload", {})
        print(
            "- 최근 AI 위원회: "
            f"{payload.get('ticker')} {payload.get('final_signal')} "
            f"confidence={payload.get('confidence')} risk={payload.get('composite_risk_score')}"
        )
    else:
        print("- 최근 AI 위원회: 분석 기록 없음")
    print("- 차단 이슈:", status["blocking_issue"])
    print("다음 작업:")
    for action in status["next_actions"]:
        print(f"  {action['priority']} [{action['area']}] {action['action']}")
    return 0


def run_ops_diagnose(db_path: str | None = None, limit: int = 500, json_output: bool = False) -> int:
    """최근 자동매매 이벤트를 바탕으로 매수 차단 지점을 진단."""
    import json
    from pathlib import Path

    from scripts.ops_diagnose import DEFAULT_DB, build_report, print_report

    report = build_report(Path(db_path) if db_path else DEFAULT_DB, limit)
    if json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)
    return 0 if report.get("ok") else 1


def run_force_buy(ticker: str, amount: int = 1_000_000) -> int:
    """스크리닝·RSI 조건 없이 지정 종목을 즉시 시장가 매수 (모의투자)."""
    from src.api.kis_client import KISClient
    from src.execution import ExecutionEngine, OrderRequest

    cfg.validate()
    ticker = ticker.strip().upper()

    kis = KISClient(
        app_key=cfg.APP_KEY,
        app_secret=cfg.APP_SECRET,
        account_no=cfg.ACCOUNT_NO,
        is_paper=cfg.IS_PAPER,
    )

    logger.info("=" * 60)
    logger.info("  강제 매수 실행 | 종목: %s | 금액: %s원 | 모드: %s",
                ticker, f"{amount:,}", cfg.MODE_NAME)
    logger.info("=" * 60)

    try:
        info = kis.get_price(ticker)
        current = info['current']
        name = info.get('name', ticker)
        qty = max(1, amount // current)
        total_cost = current * qty
        logger.info("현재가: %s원 | 매수 수량: %d주 | 예상금액: %s원",
                    f"{current:,}", qty, f"{total_cost:,}")
    except Exception as e:
        logger.error("현재가 조회 실패: %s", e)
        return 1

    execution = ExecutionEngine(kis, dry_run=False)
    try:
        order = execution.submit_order(OrderRequest(
            ticker=ticker,
            side="BUY",
            quantity=qty,
            order_type="MARKET",
            strategy_id="force_buy",
            idempotency_key=f"force_buy:BUY:{ticker}:{datetime.now().strftime('%Y%m%d%H%M%S')}",
        ))
    except Exception as e:
        logger.error("주문 실패: %s", e)
        return 1

    if order.is_accepted:
        logger.info("=" * 60)
        logger.info("  ✅ 매수 주문 완료")
        logger.info("  종목: %s (%s)", name, ticker)
        logger.info("  수량: %d주 | 주문번호: %s", qty, order.order_no or "—")
        logger.info("  체결수량: %s주 | 평균체결가: %s원",
                    order.filled_quantity or "대기중",
                    f"{order.avg_fill_price:,.0f}" if order.avg_fill_price else "대기중")
        logger.info("=" * 60)
        # 대시보드 체결 내역에 표시되도록 EventStore에 기록
        try:
            from src.core import EventStore
            EventStore().append(
                "order", "force_buy",
                {
                    "ticker": ticker,
                    "name": name,
                    "side": "BUY",
                    "status": order.status,
                    "order_no": order.order_no,
                    "requested_qty": qty,
                    "filled_qty": order.filled_quantity,
                    "avg_fill_price": order.avg_fill_price,
                    "dry_run": False,
                    "strategy_id": "force_buy",
                },
                severity="INFO",
            )
        except Exception as _e:
            logger.warning("EventStore 기록 실패: %s", _e)
        return 0
    else:
        logger.error("주문 거부: %s", order.error or order.status)
        return 1


def run_all(
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    paper_orders: bool = False,
    realtime_monitor: bool = True,
):
    """대시보드와 운영 스케줄러를 한 번에 실행."""
    from src.dashboard.server import run_dashboard_server

    def _serve_dashboard() -> None:
        try:
            run_dashboard_server(host, port)
        except Exception:
            import traceback
            logger.error("대시보드 서버 종료:\n%s", traceback.format_exc())

    dashboard_thread = threading.Thread(
        target=_serve_dashboard,
        name="dashboard-server",
        daemon=True,
    )
    dashboard_thread.start()

    order_mode = "모의 주문 허용" if paper_orders else "DRY-RUN 주문 차단"
    ws_mode = "WS 실시간 모니터 활성" if realtime_monitor else "WS 모니터 비활성 (REST 폴링 전용)"
    logger.info("=" * 60)
    logger.info("StockPredict Trading OS 통합 실행")
    logger.info("대시보드: http://%s:%d", host, port)
    logger.info("운영 모드: %s | %s | %s", cfg.MODE_NAME, order_mode, ws_mode)
    logger.info("상태 확인: python3 main.py --status")
    logger.info("=" * 60)

    run_scheduler(dry_run=not paper_orders, realtime_monitor=realtime_monitor)


def _mask_account(account: str) -> str:
    if not account:
        return "미설정"
    head, _, tail = account.partition("-")
    masked = f"{head[:2]}{'*' * max(len(head) - 4, 0)}{head[-2:]}" if len(head) > 4 else "*" * len(head)
    return f"{masked}-{tail}" if tail else masked


# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description='StockPredict KIS 자동매매 봇')
    parser.add_argument('--test', action='store_true', help='즉시 1회 실행 테스트')
    parser.add_argument('--dry-run', action='store_true', help='주문 없이 시뮬레이션')
    parser.add_argument('--dashboard', action='store_true', help='운영 대시보드 HTML 생성')
    parser.add_argument('--dashboard-server', action='store_true', help='운영 대시보드 로컬 서버 실행')
    parser.add_argument('--run-all', action='store_true', help='대시보드와 운영 스케줄러를 한 번에 실행')
    parser.add_argument('--paper-orders', action='store_true', help='--run-all에서 모의투자 주문을 실제로 전송')
    parser.add_argument('--status', action='store_true', help='현재 운영 상태와 다음 작업 출력')
    parser.add_argument('--ops-diagnose', action='store_true', help='최근 이벤트 기준 자동매수 차단 지점 진단')
    parser.add_argument('--ops-diagnose-json', action='store_true', help='--ops-diagnose 결과를 JSON으로 출력')
    parser.add_argument('--ops-db', default=None, help='운영 진단에 사용할 trading_bot.sqlite3 경로')
    parser.add_argument('--ops-limit', type=int, default=500, help='운영 진단에서 조회할 최근 이벤트 수')
    parser.add_argument('--dashboard-host', default='127.0.0.1', help='대시보드 서버 호스트')
    parser.add_argument('--dashboard-port', type=int, default=8080, help='대시보드 서버 포트')
    parser.add_argument('--stream', nargs='+', help='KIS WebSocket 실시간 수신 종목코드 목록')
    parser.add_argument('--validate-realtime', nargs='+', help='KIS WebSocket 실시간 수신 pass/fail 검증 종목코드 목록')
    parser.add_argument('--check-kis', action='store_true', help='주문 없이 KIS 인증/잔고/현재가 점검')
    parser.add_argument('--ai-committee', metavar='TICKER', help='로컬 AI 투자위원회 분석 실행')
    parser.add_argument('--ai-candidates', action='store_true', help='최근 스크리닝 후보만 AI 위원회 분석')
    parser.add_argument('--scan-once', action='store_true', help='주문 없이 상위 유니버스 스크리닝만 1회 실행')
    parser.add_argument('--offhours-prepare', action='store_true', help='장외에 주문 없이 다음 장 후보 watchlist 생성')
    parser.add_argument('--quant-optimize', action='store_true', help='갭다운 RSI 파라미터 백테스트 최적화 실행')
    parser.add_argument('--quant-walkforward', action='store_true', help='갭다운 RSI 워크포워드 검증 실행')
    parser.add_argument('--quant-start', default=None, help='퀀트 최적화 시작일 YYYY-MM-DD')
    parser.add_argument('--quant-end', default=None, help='퀀트 최적화 종료일 YYYY-MM-DD')
    parser.add_argument('--quant-top-n', type=int, default=None, help='퀀트 최적화 대상 상위 N종목')
    parser.add_argument('--stream-limit', type=int, default=None, help='실시간 이벤트 N개 수신 후 종료')
    parser.add_argument('--validation-limit', type=int, default=10, help='실시간 검증에서 수신할 체결/호가 이벤트 목표 수')
    parser.add_argument('--validation-timeout', type=float, default=60.0, help='실시간 검증 제한 시간(초)')
    parser.add_argument('--min-trade-events', type=int, default=1, help='실시간 검증 최소 체결 이벤트 수')
    parser.add_argument('--min-orderbook-events', type=int, default=1, help='실시간 검증 최소 호가 이벤트 수')
    parser.add_argument('--no-trades', action='store_true', help='WebSocket 체결 구독 비활성화')
    parser.add_argument('--no-orderbook', action='store_true', help='WebSocket 호가 구독 비활성화')
    parser.add_argument('--force-buy', metavar='TICKER', help='조건 무시하고 지정 종목 즉시 시장가 매수')
    parser.add_argument('--force-amount', type=int, default=1_000_000, help='--force-buy 매수 금액 (원, 기본 1,000,000)')
    parser.add_argument('--no-realtime-monitor', action='store_true',
                        help='WebSocket 실시간 모니터 비활성화 (REST 폴링 전용 모드)')
    parser.add_argument('--quant-strategy', default=None,
                        choices=['baseline', 'quant'],
                        help='백테스트 전략 선택: baseline=기본 RSI, quant=퀀트 다중지표 (기본: baseline)')
    args = parser.parse_args()

    if args.dashboard:
        from src.dashboard.html import write_dashboard
        output = write_dashboard()
        logger.info("대시보드 생성 완료: %s", output.resolve())
    elif args.status:
        raise SystemExit(run_status())
    elif args.ops_diagnose:
        raise SystemExit(run_ops_diagnose(args.ops_db, args.ops_limit, args.ops_diagnose_json))
    elif args.run_all:
        run_all(
            host=args.dashboard_host,
            port=args.dashboard_port,
            paper_orders=args.paper_orders,
            realtime_monitor=not args.no_realtime_monitor,
        )
    elif args.dashboard_server:
        from src.dashboard.server import run_dashboard_server
        logger.info(
            "대시보드 서버 시작: http://%s:%d",
            args.dashboard_host,
            args.dashboard_port,
        )
        run_dashboard_server(args.dashboard_host, args.dashboard_port)
    elif args.check_kis:
        raise SystemExit(run_kis_check())
    elif args.ai_committee:
        raise SystemExit(run_ai_committee(args.ai_committee))
    elif args.ai_candidates:
        raise SystemExit(run_ai_committee(candidates_only=True))
    elif args.scan_once:
        raise SystemExit(run_scan_once())
    elif args.offhours_prepare:
        raise SystemExit(run_offhours_prepare())
    elif args.quant_optimize:
        raise SystemExit(run_quant_optimize(
            start=args.quant_start,
            end=args.quant_end,
            top_n=args.quant_top_n,
            strategy=args.quant_strategy or 'baseline',
        ))
    elif args.quant_walkforward:
        raise SystemExit(run_quant_walkforward(
            start=args.quant_start,
            end=args.quant_end,
            top_n=args.quant_top_n,
            strategy=args.quant_strategy or 'baseline',
        ))
    elif args.validate_realtime:
        raise SystemExit(run_realtime_validation(
            [ticker.strip() for ticker in args.validate_realtime if ticker.strip()],
            trades=not args.no_trades,
            orderbook=not args.no_orderbook,
            limit=args.validation_limit,
            timeout_sec=args.validation_timeout,
            min_trades=args.min_trade_events,
            min_orderbook=args.min_orderbook_events,
        ))
    elif args.stream:
        run_realtime_stream(
            [ticker.strip() for ticker in args.stream if ticker.strip()],
            trades=not args.no_trades,
            orderbook=not args.no_orderbook,
            limit=args.stream_limit,
        )
    elif args.force_buy:
        raise SystemExit(run_force_buy(args.force_buy, args.force_amount))
    elif args.test:
        run_test()
    else:
        run_scheduler(dry_run=args.dry_run)


if __name__ == '__main__':
    main()
