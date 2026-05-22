"""Build a dashboard snapshot from local configuration and event logs."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import os
from typing import Any

from config import cfg
from src.ai import committee_roles, model_risk_controls
from src.core import EventStore
from src.integrations.kis import PAPER_MODE, REAL_MODE, resolve_mode

try:
    from src.core.db import db as _trade_db
except ImportError:
    _trade_db = None

_regime_cache: dict = {}
_regime_cache_until: datetime = datetime.min
_REGIME_TTL = timedelta(minutes=5)

_balance_cache: dict = {}
_balance_cache_until: datetime = datetime.min
_paper_balance_cache: dict = {}
_paper_balance_cache_until: datetime = datetime.min
_real_balance_cache: dict = {}
_real_balance_cache_until: datetime = datetime.min
_BALANCE_TTL = timedelta(minutes=5)


def _safe_regime() -> dict:
    """레짐 감지 — 5분 캐싱으로 yfinance rate limit 방지."""
    global _regime_cache, _regime_cache_until
    if datetime.now() < _regime_cache_until and _regime_cache:
        return _regime_cache
    try:
        from src.trading import detect_regime
        r = detect_regime()
        result = {
            "regime": r.regime,
            "note": r.note,
            "change_20d": r.kospi_change_20d,
            "above_ma60": r.kospi_above_ma60,
            "ma20_above_ma60": r.ma20_above_ma60,
            "tradeable": r.is_tradeable,
            "position_size_multiplier": r.position_size_multiplier,
        }
        _regime_cache = result
        # UNKNOWN은 30초만 캐싱 (pykrx 장애 시 매 요청마다 재호출 방지)
        ttl = _REGIME_TTL if r.regime != "UNKNOWN" else timedelta(seconds=30)
        _regime_cache_until = datetime.now() + ttl
        return result
    except Exception as e:
        _regime_cache = {"regime": "UNKNOWN", "note": str(e), "tradeable": True}
        _regime_cache_until = datetime.now() + timedelta(seconds=30)
        return _regime_cache


def _safe_balance() -> dict:
    """KIS 계좌 잔액 조회 (활성 모드) — 5분 캐싱."""
    global _balance_cache, _balance_cache_until
    if datetime.now() < _balance_cache_until and _balance_cache:
        return _balance_cache
    try:
        from src.api.kis_client import KISClient
        kis = KISClient(
            app_key=cfg.APP_KEY,
            app_secret=cfg.APP_SECRET,
            account_no=cfg.ACCOUNT_NO,
            is_paper=cfg.IS_PAPER,
        )
        bal = kis.get_balance()
        result = {
            "cash": bal.get("cash", 0),
            "total_eval": bal.get("total_eval", 0),
            "total_profit": bal.get("total_profit", 0.0),
            "positions": bal.get("positions", []),
            "fetched_at": datetime.now().strftime("%H:%M:%S"),
            "ok": True,
        }
        _balance_cache = result
        _balance_cache_until = datetime.now() + _BALANCE_TTL
        return result
    except Exception as e:
        result = {**_balance_cache, "ok": False, "error": str(e)[:120]}
        return result


def _safe_paper_balance() -> dict:
    """모의투자 계좌 잔액 — 5분 캐싱."""
    global _paper_balance_cache, _paper_balance_cache_until
    if datetime.now() < _paper_balance_cache_until and _paper_balance_cache:
        return _paper_balance_cache
    key = os.getenv("KIS_PAPER_APP_KEY", "") or os.getenv("KIS_APP_KEY", "")
    secret = os.getenv("KIS_PAPER_APP_SECRET", "") or os.getenv("KIS_APP_SECRET", "")
    acct = os.getenv("KIS_PAPER_ACCOUNT_NO", "") or os.getenv("KIS_ACCOUNT_NO", "")
    if not (key and secret and acct):
        return {"ok": False, "error": "모의투자 API 키 미설정", "positions": [], "not_configured": True}
    try:
        from src.api.kis_client import KISClient
        kis = KISClient(app_key=key, app_secret=secret, account_no=acct, is_paper=True)
        bal = kis.get_balance()
        result = {
            "cash": bal.get("cash", 0),
            "total_eval": bal.get("total_eval", 0),
            "total_profit": bal.get("total_profit", 0.0),
            "positions": bal.get("positions", []),
            "fetched_at": datetime.now().strftime("%H:%M:%S"),
            "ok": True,
        }
        _paper_balance_cache = result
        _paper_balance_cache_until = datetime.now() + _BALANCE_TTL
        return result
    except Exception as e:
        result = {**_paper_balance_cache, "ok": False, "error": str(e)[:120]}
        return result


def _safe_real_balance() -> dict:
    """실전투자 계좌 잔액 — 5분 캐싱."""
    global _real_balance_cache, _real_balance_cache_until
    if datetime.now() < _real_balance_cache_until and _real_balance_cache:
        return _real_balance_cache
    key = os.getenv("KIS_REAL_APP_KEY", "")
    secret = os.getenv("KIS_REAL_APP_SECRET", "")
    acct = os.getenv("KIS_REAL_ACCOUNT_NO", "")
    if not (key and secret and acct):
        return {"ok": False, "error": "실전투자 API 키 미설정", "positions": [], "not_configured": True}
    allow_real = os.getenv("KIS_ALLOW_REAL_TRADING", "false").lower() == "true"
    if not allow_real:
        return {"ok": False, "error": "KIS_ALLOW_REAL_TRADING=false", "positions": [], "not_configured": False}
    try:
        from src.api.kis_client import KISClient
        kis = KISClient(app_key=key, app_secret=secret, account_no=acct, is_paper=False)
        bal = kis.get_balance()
        result = {
            "cash": bal.get("cash", 0),
            "total_eval": bal.get("total_eval", 0),
            "total_profit": bal.get("total_profit", 0.0),
            "positions": bal.get("positions", []),
            "fetched_at": datetime.now().strftime("%H:%M:%S"),
            "ok": True,
        }
        _real_balance_cache = result
        _real_balance_cache_until = datetime.now() + _BALANCE_TTL
        return result
    except Exception as e:
        result = {**_real_balance_cache, "ok": False, "error": str(e)[:120]}
        return result


def _safe_market_analysis() -> dict:
    try:
        from src.market.analysis import build_market_analysis
        return build_market_analysis()
    except Exception as e:
        return {"error": str(e)[:120], "signals": [], "overall": {"key": "UNKNOWN", "label": "데이터 오류"}}


def _safe_macro() -> dict:
    try:
        from src.market.macro import build_macro
        return build_macro()
    except Exception as e:
        return {"error": str(e)[:120]}


def _safe_news_digest() -> dict:
    try:
        from src.market.news_digest import build_news_digest
        return build_news_digest()
    except Exception as e:
        return {"error": str(e)[:120], "news": [], "ai_summary": None}


def _safe_portfolio_stats() -> dict:
    """DB에서 오늘 손익·연속손실 조회."""
    if _trade_db is None:
        return {"today_pnl_krw": 0.0, "consecutive_losses": 0, "recent_trades": []}
    try:
        return {
            "today_pnl_krw": _trade_db.today_pnl(),
            "consecutive_losses": _trade_db.consecutive_losses(),
            "recent_trades": _trade_db.recent_trades(limit=20),
        }
    except Exception:
        return {"today_pnl_krw": 0.0, "consecutive_losses": 0, "recent_trades": []}


@dataclass(frozen=True)
class ModeStatus:
    key: str
    label: str
    description: str
    theme: str
    accent: str
    configured: bool
    active: bool
    trading_enabled: bool
    account_masked: str
    guard_text: str
    status_text: str


def build_dashboard_state(store: EventStore | None = None) -> dict[str, Any]:
    store = store or EventStore()
    active = resolve_mode(cfg.IS_PAPER)
    modes = [_mode_status(PAPER_MODE, active.key), _mode_status(REAL_MODE, active.key)]
    recent_events = store.latest(limit=40)
    counts = store.counts_by_type()
    latest_trade = _first_or_none(store.latest(limit=1, event_type="realtime_trade"))
    latest_orderbook = _first_or_none(store.latest(limit=1, event_type="realtime_orderbook"))
    latest_ws_status = _latest_websocket_status(store)
    latest_kis_check = _first_or_none(store.latest(limit=1, event_type="kis_check"))
    latest_ai_decision = _first_or_none(store.latest(limit=1, event_type="ai_committee_decision"))
    latest_strategy_signal = _first_or_none(store.latest(limit=1, event_type="strategy_signal"))
    latest_buy_skip = _first_or_none(store.latest(limit=1, event_type="buy_skip"))
    latest_risk_assessment = _first_or_none(store.latest(limit=1, event_type="risk_assessment"))
    latest_order_unfilled = _first_or_none(store.latest(limit=1, event_type="order_unfilled"))
    next_actions = _next_actions(
        modes=modes,
        latest_kis_check=latest_kis_check,
        latest_strategy_signal=latest_strategy_signal,
        latest_ai_decision=latest_ai_decision,
        counts=counts,
    )

    portfolio_stats = _safe_portfolio_stats()
    account = _safe_balance()
    paper_account = _safe_paper_balance()
    real_account = _safe_real_balance()
    market_analysis = _safe_market_analysis()
    macro           = _safe_macro()
    news_digest     = _safe_news_digest()

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "account": account,
        "paper_account": paper_account,
        "real_account": real_account,
        "market_analysis": market_analysis,
        "macro":           macro,
        "news_digest":     news_digest,
        "active_mode": active.key,
        "modes": [asdict(m) for m in modes],
        "regime": _safe_regime(),
        "portfolio": portfolio_stats,
        "strategy": {
            "name": "Gapdown RSI — Quant Grade",
            "gap_down_threshold": cfg.GAP_DOWN_THRESHOLD,
            "rsi_period": cfg.RSI_PERIOD,
            "rsi_buy_threshold": cfg.RSI_BUY_THRESHOLD,
            "take_profit_pct": cfg.TAKE_PROFIT_PCT,
            "stop_loss_pct": cfg.STOP_LOSS_PCT,
            "max_positions": cfg.MAX_POSITIONS,
            "order_amount": cfg.ORDER_AMOUNT,
            # ── 퀀트 전문가 파라미터 ────────────────────────────────────────
            "atr_period": cfg.ATR_PERIOD,
            "atr_stop_mult": cfg.ATR_STOP_MULT,
            "trail_activate_pct": cfg.TRAIL_ACTIVATE_PCT,
            "risk_per_trade_pct": cfg.RISK_PER_TRADE_PCT,
            "min_volume_ratio": cfg.MIN_VOLUME_RATIO,
            "max_sector_stocks": cfg.MAX_SECTOR_STOCKS,
            # ── 2단계 트랜치 익절 ────────────────────────────────────────────
            "atr_tp1_mult": cfg.ATR_TP1_MULT,
            "atr_tp2_mult": cfg.ATR_TP2_MULT,
            "tranche1_ratio": cfg.TRANCHE1_RATIO,
            # ── 신호 품질 게이트 ─────────────────────────────────────────────
            "min_signal_score": cfg.MIN_SIGNAL_SCORE,
            # ── Kelly Criterion ──────────────────────────────────────────────
            "kelly_min_trades": cfg.KELLY_MIN_TRADES,
            "kelly_fraction_default": cfg.KELLY_FRACTION_DEFAULT,
            "kelly_max_fraction": cfg.KELLY_MAX_FRACTION,
            # ── 시간 스탑 ────────────────────────────────────────────────────
            "time_stop_hours": cfg.TIME_STOP_HOURS,
            "time_stop_min_loss_pct": cfg.TIME_STOP_MIN_LOSS_PCT,
        },
        "ai_cost_policy": {
            "universe_name": cfg.UNIVERSE_NAME,
            "universe_size": cfg.UNIVERSE_SIZE,
            "max_analyses_per_day": cfg.AI_MAX_ANALYSES_PER_DAY,
            "reanalyze_cooldown_min": cfg.AI_REANALYZE_COOLDOWN_MIN,
            "require_strategy_candidate": cfg.AI_REQUIRE_STRATEGY_CANDIDATE,
            "latest_strategy_signal": latest_strategy_signal,
        },
        "risk": {
            "daily_loss_limit": os.getenv("RISK_MAX_DAILY_LOSS_PCT", "2.0"),
            "consecutive_loss_limit": os.getenv("RISK_MAX_CONSECUTIVE_LOSSES", "3"),
            "single_position_limit": os.getenv("RISK_MAX_POSITION_PCT", "5.0"),
            "sector_limit": os.getenv("RISK_MAX_SECTOR_PCT", "20.0"),
            "emergency_file": os.getenv("RISK_EMERGENCY_FILE", ".EMERGENCY_STOP"),
            "emergency_active": os.path.exists(os.getenv("RISK_EMERGENCY_FILE", ".EMERGENCY_STOP")),
        },
        "events": recent_events,
        "event_counts": counts,
        "buy_diagnostics": {
            "latest_skip": latest_buy_skip,
            "latest_risk_assessment": latest_risk_assessment,
            "latest_order_unfilled": latest_order_unfilled,
            "skip_count": counts.get("buy_skip", 0),
            "risk_assessment_count": counts.get("risk_assessment", 0),
            "unfilled_count": counts.get("order_unfilled", 0),
            "last_blocking_reason": _buy_blocking_reason(
                latest_buy_skip,
                latest_risk_assessment,
                latest_order_unfilled,
            ),
        },
        "realtime": {
            "trade_count": counts.get("realtime_trade", 0),
            "orderbook_count": counts.get("realtime_orderbook", 0),
            "latest_trade": latest_trade,
            "latest_orderbook": latest_orderbook,
            "websocket_status": latest_ws_status,
            "realtime_monitor_events": counts.get("realtime_trade", 0),
            "monitor_mode": "WS 실시간" if counts.get("realtime_trade", 0) > 0 else "REST 폴링",
        },
        "kis_diagnostics": {
            "paper_only_ready": cfg.IS_PAPER and _mode_status(PAPER_MODE, active.key).configured,
            "real_credentials_required": not cfg.IS_PAPER,
            "latest_check": latest_kis_check,
            "last_error_hint": _kis_error_hint(latest_kis_check),
        },
        "panels": {
            "market": _market_panel_status(counts, latest_ws_status),
            "orders": _orders_panel_status(counts, latest_buy_skip, latest_order_unfilled),
            "risk": "비상정지" if os.path.exists(os.getenv("RISK_EMERGENCY_FILE", ".EMERGENCY_STOP")) else "정상",
            "ai": "위원회 분석 완료" if latest_ai_decision else "분석 모듈 연결 대기",
        },
        "ai_decision": latest_ai_decision,
        "ai_governance": {
            "committee_roles": [role.to_dict() for role in committee_roles],
            "model_risk_controls": [control.to_dict() for control in model_risk_controls],
            "decision_policy": {
                "risk_engine_priority": "AI BUY 신호보다 리스크 엔진 차단권이 우선",
                "default_when_uncertain": "NO_SIGNAL",
                "real_trading_requirement": "검증 게이트 통과와 KIS_ALLOW_REAL_TRADING=true 필요",
            },
        },
        "operational_status": {
            "progress_pct": 99,
            "phase": "퀀트 전문가 등급 III: Monte Carlo 강건성·섹터 로테이션·VWAP 필터·변동성 Kelly 완비",
            "blocking_issue": _blocking_issue(latest_kis_check),
            "next_actions": next_actions,
        },
    }


def _mode_status(mode, active_key: str) -> ModeStatus:
    app_key = os.getenv(mode.app_key_env, "")
    secret = os.getenv(mode.app_secret_env, "")
    account = os.getenv(mode.account_env, "")
    configured = bool(app_key and secret and account)
    if mode.is_paper:
        guard = "모의 주문 가능" if configured else "모의투자 API 설정 필요"
        status = "ACTIVE" if mode.key == active_key else "STANDBY"
    elif not configured:
        guard = "실전 API 미설정 - 비활성"
        status = "DISABLED"
    elif not mode.trading_enabled:
        guard = "KIS_ALLOW_REAL_TRADING=false로 주문 차단"
        status = "LOCKED"
    else:
        guard = "실전 주문 가능 - 고위험"
        status = "ARMED"
    return ModeStatus(
        key=mode.key,
        label=mode.label,
        description=mode.description,
        theme=mode.theme,
        accent=mode.accent,
        configured=configured,
        active=mode.key == active_key,
        trading_enabled=mode.trading_enabled,
        account_masked=_mask_account(account),
        guard_text=guard,
        status_text=status,
    )


def _mask_account(account: str) -> str:
    if not account:
        return "미설정"
    head, _, tail = account.partition("-")
    if len(head) <= 4:
        masked = "*" * len(head)
    else:
        masked = f"{head[:2]}{'*' * (len(head) - 4)}{head[-2:]}"
    return f"{masked}-{tail}" if tail else masked


def _first_or_none(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return rows[0] if rows else None


def _latest_websocket_status(store: EventStore) -> dict[str, Any] | None:
    status_types = [
        "websocket_connected",
        "websocket_connecting",
        "websocket_reconnect",
        "websocket_cancelled",
        "websocket_ping",
        "websocket_pong",
    ]
    candidates = []
    for event_type in status_types:
        row = _first_or_none(store.latest(limit=1, event_type=event_type))
        if row:
            candidates.append(row)
    if not candidates:
        return None
    return max(candidates, key=lambda row: row["id"])


def _market_panel_status(counts: dict[str, int], latest_ws_status: dict[str, Any] | None) -> str:
    if counts.get("realtime_trade", 0) or counts.get("realtime_orderbook", 0):
        return "실시간 수신 중"
    if latest_ws_status:
        event_type = latest_ws_status.get("event_type")
        if event_type == "websocket_reconnect":
            return "WebSocket 재연결 대기"
        if event_type == "websocket_connected":
            return "WebSocket 연결됨"
        return "WebSocket 준비"
    if counts.get("market_tick", 0):
        return "REST 시세 수신"
    return "실시간 수신 대기"


def _orders_panel_status(
    counts: dict[str, int],
    latest_buy_skip: dict[str, Any] | None,
    latest_order_unfilled: dict[str, Any] | None,
) -> str:
    if counts.get("order", 0):
        return "주문 기록 있음"
    if latest_order_unfilled:
        return "미체결 취소 기록 있음"
    if latest_buy_skip:
        payload = latest_buy_skip.get("payload", {})
        return f"최근 매수 스킵: {payload.get('reason', 'unknown')}"
    return "주문 없음"


def _buy_blocking_reason(
    latest_buy_skip: dict[str, Any] | None,
    latest_risk_assessment: dict[str, Any] | None,
    latest_order_unfilled: dict[str, Any] | None,
) -> str:
    candidates = [row for row in (latest_buy_skip, latest_risk_assessment, latest_order_unfilled) if row]
    if not candidates:
        return "최근 매수 진단 기록 없음"
    latest = max(candidates, key=lambda row: row.get("id", 0))
    payload = latest.get("payload", {})
    if latest.get("event_type") == "buy_skip":
        reason = payload.get("reason", "unknown")
        ticker = payload.get("ticker", "")
        return f"{ticker} 매수 스킵: {reason}".strip()
    if latest.get("event_type") == "risk_assessment":
        if payload.get("allowed") is True:
            return "최근 리스크 평가는 통과"
        return payload.get("summary") or "최근 리스크 평가에서 차단"
    if latest.get("event_type") == "order_unfilled":
        ticker = payload.get("ticker", "")
        status = payload.get("status", "UNKNOWN")
        return f"{ticker} 미체결/취소: {status}".strip()
    return "최근 매수 진단 기록 확인 필요"


def _kis_error_hint(event: dict[str, Any] | None) -> str:
    if not event:
        return "아직 KIS 연결 점검 기록이 없습니다."
    payload = event.get("payload", {})
    if payload.get("ok") is True:
        return "최근 KIS 점검 통과"
    error = str(payload.get("error", ""))
    if "403" in error or "Forbidden" in error:
        return "KIS가 요청을 거부했습니다. 모의투자 앱키/시크릿, 계좌번호, Open API 승인 상태를 확인하세요."
    if "NameResolutionError" in error or "Failed to resolve" in error:
        return "네트워크/DNS 문제로 KIS 서버 주소를 확인하지 못했습니다."
    if error:
        return error[:180]
    return "최근 KIS 점검 실패"


def _blocking_issue(latest_kis_check: dict[str, Any] | None) -> str:
    if not latest_kis_check:
        return "KIS 연결 점검 미실행"
    payload = latest_kis_check.get("payload", {})
    if payload.get("ok") is True:
        return "현재 확인된 KIS 연결 차단 없음"
    stage = payload.get("stage", "unknown")
    hint = _kis_error_hint(latest_kis_check)
    return f"KIS {stage} 단계 실패: {hint}"


def _next_actions(
    *,
    modes: list[ModeStatus],
    latest_kis_check: dict[str, Any] | None,
    latest_strategy_signal: dict[str, Any] | None,
    latest_ai_decision: dict[str, Any] | None,
    counts: dict[str, int],
) -> list[dict[str, str]]:
    actions: list[dict[str, str]] = []
    paper = next((mode for mode in modes if mode.key == "paper"), None)
    real = next((mode for mode in modes if mode.key == "real"), None)

    if not paper or not paper.configured:
        actions.append({
            "priority": "P0",
            "area": "KIS",
            "action": "모의투자 API 키, 시크릿, 계좌번호를 .env에 설정",
        })
    elif not latest_kis_check or latest_kis_check.get("payload", {}).get("ok") is not True:
        actions.append({
            "priority": "P0",
            "area": "KIS",
            "action": "python3 main.py --check-kis 실행 후 토큰/잔고/현재가 점검 통과",
        })

    if not counts.get("realtime_trade") and not counts.get("realtime_orderbook"):
        actions.append({
            "priority": "P1",
            "area": "Market",
            "action": "KOSPI 상위 30 중 1-2개 종목으로 WebSocket 체결/호가 수신 검증",
        })

    if not latest_strategy_signal:
        actions.append({
            "priority": "P1",
            "area": "Strategy",
            "action": "장중 스크리닝 후보를 생성하고 이벤트 로그에 저장",
        })

    if latest_strategy_signal and not latest_ai_decision:
        actions.append({
            "priority": "P1",
            "area": "AI",
            "action": "python3 main.py --ai-candidates로 후보 한정 로컬 투자위원회 분석",
        })

    actions.append({
        "priority": "P2",
        "area": "Risk",
        "action": "체결 전 리스크 게이트의 일일손실/연속손실/유동성/VI 차단을 통합 테스트",
    })
    actions.append({
        "priority": "P2",
        "area": "Dashboard",
        "action": "모의투자/실전투자 패널과 체결 로그를 로컬 서버에서 확인",
    })

    if real and not real.configured:
        actions.append({
            "priority": "P3",
            "area": "Real Trading",
            "action": "실전투자는 키 미설정 상태 유지. 검증 완료 전 KIS_ALLOW_REAL_TRADING=false 유지",
        })

    return actions[:7]
