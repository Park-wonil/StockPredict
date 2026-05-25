"""Build a dashboard snapshot from local configuration and event logs."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
import importlib.util
import json
import os
from pathlib import Path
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
    recent_buy_skips = store.latest(limit=12, event_type="buy_skip")
    latest_risk_assessment = _first_or_none(store.latest(limit=1, event_type="risk_assessment"))
    latest_order_unfilled = _first_or_none(store.latest(limit=1, event_type="order_unfilled"))
    latest_order = _first_or_none(store.latest(limit=1, event_type="order"))
    latest_broker_order = _first_or_none(store.latest(limit=1, event_type="broker_order"))
    latest_trade_decision = _first_or_none(store.latest(limit=1, event_type="trade_decision"))
    latest_offhours_status = _first_or_none(store.latest(limit=1, event_type="offhours_status"))
    latest_offhours_plan = _first_or_none(store.latest(limit=1, event_type="offhours_plan"))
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
    quant_maturity = _quant_maturity(counts, latest_kis_check, latest_ws_status)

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
            # ── 로컬 팩터 점수화 ─────────────────────────────────────────────
            "use_factor_scoring": cfg.USE_FACTOR_SCORING,
            "factor_score_weight": cfg.FACTOR_SCORE_WEIGHT,
            "min_factor_score": cfg.MIN_FACTOR_SCORE,
            "factor_block_below_min": cfg.FACTOR_BLOCK_BELOW_MIN,
            # ── 포트폴리오 비중·체결 품질 ─────────────────────────────────
            "use_portfolio_sizing": cfg.USE_PORTFOLIO_SIZING,
            "sizing_max_single_position_pct": cfg.SIZING_MAX_SINGLE_POSITION_PCT,
            "sizing_max_sector_pct": cfg.SIZING_MAX_SECTOR_PCT,
            "sizing_max_order_cash_pct": cfg.SIZING_MAX_ORDER_CASH_PCT,
            "sizing_max_order_volume_ratio": cfg.SIZING_MAX_ORDER_VOLUME_RATIO,
            "use_execution_quality": cfg.USE_EXECUTION_QUALITY,
            "execution_quality_reduce_below": cfg.EXECUTION_QUALITY_REDUCE_BELOW,
            "execution_quality_reduce_mult": cfg.EXECUTION_QUALITY_REDUCE_MULT,
            "use_data_quality_guard": cfg.USE_DATA_QUALITY_GUARD,
            "data_max_staleness_min": cfg.DATA_MAX_STALENESS_MIN,
            "data_min_trading_value_krw": cfg.DATA_MIN_TRADING_VALUE_KRW,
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
            "use_ai_trade_confirm": cfg.USE_AI_TRADE_CONFIRM,
            "ai_trade_confirm_can_block": cfg.AI_TRADE_CONFIRM_CAN_BLOCK,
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
            "latest_strategy_signal": latest_strategy_signal,
            "latest_offhours_status": latest_offhours_status,
            "latest_offhours_plan": latest_offhours_plan,
            "latest_skip": latest_buy_skip,
            "recent_skips": recent_buy_skips,
            "latest_risk_assessment": latest_risk_assessment,
            "latest_order_unfilled": latest_order_unfilled,
            "latest_order": latest_order,
            "latest_broker_order": latest_broker_order,
            "latest_trade_decision": latest_trade_decision,
            "skip_count": counts.get("buy_skip", 0),
            "risk_assessment_count": counts.get("risk_assessment", 0),
            "trade_decision_count": counts.get("trade_decision", 0),
            "unfilled_count": counts.get("order_unfilled", 0),
            "last_blocking_reason": _buy_blocking_reason(
                latest_strategy_signal,
                latest_buy_skip,
                latest_risk_assessment,
                latest_order_unfilled,
                latest_order,
                latest_broker_order,
                latest_offhours_status,
                latest_offhours_plan,
                latest_trade_decision=latest_trade_decision,
            ),
            "scan_explanation": _scan_explanation(latest_strategy_signal, recent_buy_skips),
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
        "quant_maturity": quant_maturity,
        "operational_status": {
            "progress_pct": quant_maturity["code_maturity_pct"],
            "phase": quant_maturity["phase"],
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


def _quant_maturity(
    counts: dict[str, int],
    latest_kis_check: dict[str, Any] | None,
    latest_ws_status: dict[str, Any] | None,
) -> dict[str, Any]:
    """Quant-trader maturity score from implemented controls.

    ``code_maturity_pct`` measures implemented local quant architecture.
    ``live_readiness_pct`` is lower until live broker/data checks are fresh.
    """
    validation_ok = _has_non_dry_validation_artifact()
    realtime_validated = bool(
        latest_ws_status
        or counts.get("realtime_trade")
        or counts.get("realtime_orderbook")
    )
    checks = [
        ("top300_universe", 5, cfg.UNIVERSE_NAME == "KRX_TRADING_VALUE_TOP300" and cfg.UNIVERSE_SIZE >= 300),
        ("factor_scoring", 8, cfg.USE_FACTOR_SCORING and _module_available("src.market.factors")),
        ("regime_signal_engine", 7, _module_available("src.trading.regime")),
        ("risk_engine", 10, _module_available("src.risk.engine")),
        ("portfolio_sizing", 8, cfg.USE_PORTFOLIO_SIZING and _module_available("src.portfolio.sizing")),
        ("execution_quality", 7, cfg.USE_EXECUTION_QUALITY and _module_available("src.execution.quality")),
        ("data_quality_guard", 7, cfg.USE_DATA_QUALITY_GUARD and _module_available("src.trading.data_quality")),
        ("execution_policy_engine", 8, (
            _module_available("src.execution.policy.engine")
            and _module_available("src.execution.policy.kill_switch")
            and _module_available("src.execution.policy.guards")
        )),
        ("research_governance", 7, (
            _module_available("src.governance.research_governance_engine")
            and _module_available("src.governance.alpha_approval_gate")
        )),
        ("reliability_hardening", 5, _module_available("src.execution.reliability")),
        ("event_stream_layer", 3, _module_available("src.execution.stream")),
        ("trade_decision_audit", 6, (
            _module_available("src.trading")
            and _module_available("src.trading.decision")
        )),
        ("walkforward_montecarlo_validation", 9, validation_ok),
        ("ai_cost_governance", 4, cfg.AI_REQUIRE_STRATEGY_CANDIDATE and cfg.AI_MAX_ANALYSES_PER_DAY <= 10),
        ("dashboard_diagnostics", 3, _module_available("scripts.ops_diagnose")),
        ("realtime_parsing", 3, realtime_validated),
    ]
    code_score = sum(weight for _, weight, passed in checks if passed)

    live_score = code_score
    kis_ok = bool(latest_kis_check and latest_kis_check.get("payload", {}).get("ok") is True)
    if not kis_ok:
        live_score -= 8
    if not latest_ws_status and not counts.get("realtime_trade") and not counts.get("realtime_orderbook"):
        live_score -= 5
    if not counts.get("strategy_signal"):
        live_score -= 4
    if not counts.get("trade_decision"):
        live_score -= 3

    missing = [name for name, _, passed in checks if not passed]
    if not kis_ok:
        missing.append("kis_live_check")
    if not latest_ws_status and not counts.get("realtime_trade") and not counts.get("realtime_orderbook"):
        missing.append("realtime_market_validation")

    code_score = int(max(0, min(100, code_score)))
    live_score = int(max(0, min(100, live_score)))
    if code_score >= 95:
        phase = "퀀트 전문가급 95%+: 로컬 퀀트 자동매매·리스크·사이징·체결품질·검증 게이트 연결"
    elif code_score >= 85:
        phase = "퀀트 전문가급 진입: 검증·운영 안정화 보강 단계"
    else:
        phase = "퀀트 기반 구축 단계"
    return {
        "code_maturity_pct": code_score,
        "live_readiness_pct": live_score,
        "target_code_maturity_pct": 95,
        "phase": phase,
        "checks": [
            {"key": name, "weight": weight, "passed": passed}
            for name, weight, passed in checks
        ],
        "missing": missing[:8],
    }


def _module_available(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _has_non_dry_validation_artifact() -> bool:
    """Return true only for a real validation artifact, not dry-run smoke output."""
    reports_dir = Path(__file__).resolve().parents[3] / "reports" / "quant"
    if not reports_dir.exists():
        return False
    for path in reports_dir.glob("paper_approved_params_*.json"):
        if "[DRY]" in path.name:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("approval_status") in {"APPROVED", "REJECTED"}:
            return True
    return False


def _buy_blocking_reason(
    latest_strategy_signal: dict[str, Any] | None,
    latest_buy_skip: dict[str, Any] | None,
    latest_risk_assessment: dict[str, Any] | None,
    latest_order_unfilled: dict[str, Any] | None,
    latest_order: dict[str, Any] | None = None,
    latest_broker_order: dict[str, Any] | None = None,
    latest_offhours_status: dict[str, Any] | None = None,
    latest_offhours_plan: dict[str, Any] | None = None,
    latest_trade_decision: dict[str, Any] | None = None,
) -> str:
    signal_id = (latest_strategy_signal or {}).get("id", 0)
    latest_offhours = max(
        [
            row for row in (latest_offhours_status, latest_offhours_plan)
            if row and row.get("id", 0) > signal_id
        ],
        key=lambda row: row.get("id", 0),
        default=None,
    )
    if latest_offhours:
        payload = latest_offhours.get("payload", {})
        next_start = payload.get("next_buy_start") or "다음 정규장"
        if latest_offhours.get("event_type") == "offhours_plan":
            count = int(payload.get("candidate_count") or 0)
            return f"장외 준비 완료: 후보 {count}개, 매수 가능 시작 {next_start}"
        phase = payload.get("phase") or payload.get("market_phase") or "장외"
        return f"장외 상태: {phase} - 매수 가능 시작 {next_start}"

    downstream = [
        row for row in (
            latest_buy_skip,
            latest_risk_assessment,
            latest_order_unfilled,
            latest_order,
            latest_broker_order,
            latest_trade_decision,
        )
        if row and row.get("id", 0) > signal_id
    ]
    if not downstream and latest_strategy_signal:
        payload = latest_strategy_signal.get("payload", {})
        candidate_count = int(payload.get("candidate_count") or 0)
        if candidate_count > 0:
            if not _event_in_buy_window(latest_strategy_signal):
                return "후보는 생성됐지만 매수 가능 시간대 밖의 스캔"
            return "후보 생성 후 매수 평가/주문 기록 없음"
        return "최근 스캔에서 최종 후보 없음"

    candidates = downstream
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
    if latest.get("event_type") in {"order", "broker_order"}:
        ticker = payload.get("ticker", "")
        status = payload.get("status") or payload.get("rt_cd") or "RECORDED"
        return f"{ticker} 주문 기록: {status}".strip()
    if latest.get("event_type") == "trade_decision":
        ticker = payload.get("ticker", "")
        action = payload.get("action", "UNKNOWN")
        final_qty = payload.get("final_qty", 0)
        conviction = payload.get("conviction_score")
        blockers = payload.get("blockers") or []
        warnings = payload.get("warnings") or []
        if payload.get("is_actionable") is True:
            return f"{ticker} 최종 의사결정 {action}: {final_qty}주 가능, 확신도 {conviction}".strip()
        if blockers:
            return f"{ticker} 최종 의사결정 차단: {', '.join(map(str, blockers[:3]))}".strip()
        if warnings:
            return f"{ticker} 최종 의사결정 보류: {', '.join(map(str, warnings[:3]))}".strip()
        return f"{ticker} 최종 의사결정 {action}: 주문 보류".strip()
    return "최근 매수 진단 기록 확인 필요"


def _scan_explanation(
    latest_strategy_signal: dict[str, Any] | None,
    recent_buy_skips: list[dict[str, Any]],
) -> dict[str, Any]:
    if not latest_strategy_signal:
        return {
            "status": "NO_SCAN",
            "headline": "아직 장중 스캔 기록이 없습니다.",
            "summary": "정규장 매수 시간에 5분 간격으로 300개 유니버스를 스캔합니다.",
            "rejects": [],
            "candidates": [],
            "skips": [],
        }

    payload = latest_strategy_signal.get("payload", {})
    signal_id = int(latest_strategy_signal.get("id", 0) or 0)
    universe_size = int(payload.get("universe_size") or 0)
    gap_passed = int(payload.get("gap_passed") or 0)
    candidate_count = int(payload.get("candidate_count") or 0)
    candidates = payload.get("candidates") or []
    rejects = [
        {"reason": str(reason), "count": int(count)}
        for reason, count in sorted(
            (payload.get("reject_reasons") or {}).items(),
            key=lambda item: int(item[1] or 0),
            reverse=True,
        )
    ]
    skips = [
        row for row in recent_buy_skips
        if int(row.get("id", 0) or 0) > signal_id
    ][:8]

    if candidate_count == 0:
        status = "NO_CANDIDATE"
        headline = "매수 0건 이유: 최종 후보가 없었습니다."
        summary = f"{universe_size}개 중 갭다운 통과 {gap_passed}개, 최종 후보 0개입니다."
    elif skips:
        status = "CANDIDATES_BLOCKED"
        headline = "매수 0건 이유: 후보는 있었지만 매수 전 게이트에서 차단됐습니다."
        summary = f"최종 후보 {candidate_count}개가 RSI, 리스크, 데이터 품질, 장중 흐름 조건을 통과하지 못했습니다."
    else:
        status = "CANDIDATES_PENDING"
        headline = "후보 생성 후 매수 평가 기록을 기다리는 중입니다."
        summary = f"최종 후보 {candidate_count}개가 생성됐고 후속 매수 평가 이벤트를 확인 중입니다."

    return {
        "status": status,
        "headline": headline,
        "summary": summary,
        "universe_size": universe_size,
        "gap_passed": gap_passed,
        "candidate_count": candidate_count,
        "rejects": rejects,
        "candidates": candidates[:10],
        "skips": skips,
        "created_at": latest_strategy_signal.get("created_at"),
    }


def _event_in_buy_window(event: dict[str, Any] | None) -> bool:
    if not event:
        return False
    try:
        created = datetime.fromisoformat(str(event.get("created_at", "")))
    except ValueError:
        return False
    return time(9, 0) <= created.time() <= time(15, 0)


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
