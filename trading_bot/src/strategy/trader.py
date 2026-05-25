"""
매매 로직 — RSI 확인 후 매수, 포지션 모니터링(익절/손절)
"""
import logging
import math
import threading
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from typing import Optional

from config import cfg
from src.core import EventStore
try:
    from src.core.db import db
except ImportError:
    db = None
from src.execution import ExecutionEngine, OrderRequest
from src.portfolio import PortfolioManager
from src.risk import (
    PortfolioState,
    RiskContext,
    RiskEngine,
    TradeRequest,
)
from src.trading import (
    StrategyEngine,
    build_trade_decision_packet,
    detect_regime,
    evaluate_candidate_data_quality,
)
from src.strategy.indicators import (
    build_rsi_series,
    build_rsi_series_from_bars,
    build_signal_indicators,
    _fetch_ohlcv_pykrx,
)

logger = logging.getLogger(__name__)


@dataclass
class Position:
    ticker: str
    name: str
    qty: int                       # 현재 잔여 수량 (부분 익절 후 감소)
    buy_price: float
    buy_time: datetime
    gap_pct: float
    rsi_at_buy: float
    atr: float = 0.0               # 매수 시점 ATR (손절·익절 기준)
    stop_price: float = 0.0        # 현재 손절가 (ATR 손절 또는 손익분기로 이동)
    trail_stop: Optional[float] = None   # 트레일링 스탑 (수익 구간 진입 후 활성)
    order_no: str = ''
    exit_price: Optional[float] = None
    exit_time: Optional[datetime] = None
    exit_reason: Optional[str] = None   # 'tp1_partial'|'take_profit'|'trail_stop'|'stop_loss'|'time_stop'|'eod'

    # ── 2단계 트랜치 청산 ──────────────────────────────────────────────────
    atr_tp1_price: float = 0.0     # 1차 익절가: entry + ATR × ATR_TP1_MULT
    tranche1_sold: bool = False     # 1차 익절(50%) 완료 여부
    tranche_qty: int = 0            # 1차 청산 수량 (총 qty의 절반)
    initial_qty: int = 0            # 최초 매수 수량 (기록용)

    # ── 손익분기 스탑 ─────────────────────────────────────────────────────
    breakeven_stop: Optional[float] = None  # 1차 익절 후 손절가 → 손익분기

    # ── 신호 메타 ─────────────────────────────────────────────────────────
    signal_score: int = 0           # 매수 시점 신호 품질 점수 (0-100)

    # ── 포지션 메타 ───────────────────────────────────────────────────────
    sector: str = ''                # 업종명 (상관관계 추적)
    position_52w: Optional[float] = None  # 52주 위치 0-1 (상관관계 프록시)
    vwrsi_at_buy: Optional[float] = None  # 매수 시 거래량 가중 RSI
    cmf_at_buy: Optional[float] = None    # 매수 시 Chaikin Money Flow

    @property
    def is_open(self) -> bool:
        return self.exit_price is None

    def pnl_pct(self, current_price: float) -> float:
        return (current_price - self.buy_price) / self.buy_price * 100

    def pnl_amount(self, current_price: float) -> int:
        return int((current_price - self.buy_price) * self.qty)

    def hold_hours(self) -> float:
        return (datetime.now() - self.buy_time).total_seconds() / 3600


class Trader:
    def __init__(self, kis_client, sheets_logger=None, slack=None, dry_run: bool = False):
        self.client = kis_client
        self.sheets = sheets_logger
        self.slack = slack
        self.dry_run = dry_run
        self.events = EventStore()
        self.execution = ExecutionEngine(kis_client, dry_run=dry_run)
        self.portfolio = PortfolioManager()
        self.risk_engine = RiskEngine()
        self.strategy_engine = StrategyEngine()
        self.positions: list[Position] = []
        self._monitor_lock = threading.Lock()  # WS 실시간 모니터와 REST 폴링 간 동기화
        self.validate_restart_state()

    def _record_buy_skip(
        self,
        candidate: dict,
        reason: str,
        details: dict | None = None,
        *,
        severity: str = "INFO",
    ) -> None:
        payload = {
            "ticker": candidate.get("ticker"),
            "name": candidate.get("name"),
            "reason": reason,
            "gap_pct": candidate.get("gap_pct"),
            "volume_ratio": candidate.get("volume_ratio"),
            "screener_signal_score": candidate.get("screener_signal_score"),
            "details": details or {},
            "dry_run": self.dry_run,
        }
        try:
            self.events.append("buy_skip", "trader.evaluate_and_buy", payload, severity=severity)
        except Exception:
            logger.debug("[%s] buy_skip 이벤트 기록 실패", candidate.get("ticker"), exc_info=True)

    def validate_restart_state(self) -> None:
        """Record conservative restart recovery hints from in-memory state.

        This does not mutate broker/execution state. It only leaves an
        operational breadcrumb after process start so restart drills can verify
        that pending exposure reconciliation was considered.
        """
        try:
            self.events.append(
                "restart_recovery_check",
                "trader.validate_restart_state",
                {
                    "open_positions": len([p for p in self.positions if p.is_open]),
                    "dry_run": self.dry_run,
                    "checked_at": datetime.now().isoformat(timespec="seconds"),
                    "action": "broker_reconciliation_required_if_open_orders_exist",
                },
                severity="INFO",
            )
        except Exception:
            logger.debug("restart_recovery_check 기록 실패", exc_info=True)

    def _record_order_lifecycle(self, *, source: str, side: str, ticker: str, order) -> None:
        missing: list[str] = []
        if not getattr(order, "is_accepted", False):
            missing.append("broker_ack")
        if not getattr(order, "order_no", ""):
            missing.append("order_no")
        if getattr(order, "filled_quantity", 0) <= 0 and getattr(order, "remaining_quantity", 0) <= 0:
            missing.append("fill_or_remaining")
        severity = "WARN" if missing else "INFO"
        payload = {
            "ticker": ticker,
            "side": side,
            "status": getattr(order, "status", None),
            "order_no": getattr(order, "order_no", None),
            "filled_qty": getattr(order, "filled_quantity", None),
            "remaining_qty": getattr(order, "remaining_quantity", None),
            "avg_fill_price": getattr(order, "avg_fill_price", None),
            "missing": missing,
            "dry_run": self.dry_run,
        }
        try:
            self.events.append("order_lifecycle_validation", source, payload, severity=severity)
        except Exception:
            logger.debug("[%s] lifecycle validation 기록 실패", ticker, exc_info=True)
        if missing and self.slack:
            self.slack.send(
                f"⚠️ *주문 lifecycle 경고* | {ticker} {side}\n"
                f"status={payload['status']} order_no={payload['order_no']} missing={','.join(missing)}"
            )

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

        regime = self.strategy_engine.refresh_regime()
        self.events.append(
            "market_regime",
            "trader.evaluate_and_buy",
            {"regime": regime.regime, "note": regime.note,
             "change_20d": regime.kospi_change_20d,
             "tradeable": regime.is_tradeable},
            severity="INFO" if regime.is_tradeable else "WARN",
        )
        if not regime.is_tradeable:
            logger.warning("BEAR 레짐 감지 — 신규 매수 차단 | %s", regime.note)
            if self.slack:
                self.slack.send(f"⚠️ *BEAR 레짐* — 신규 매수 차단\n{regime.note}")
            return []

        # ─ 시장 환경 종합 점수 (VIX·S&P·환율·외국인·수익률곡선·뉴스) ─────────────
        try:
            from src.market.environment import compute_environment_score
            env = compute_environment_score()
        except Exception as _env_err:
            logger.warning("시장 환경 점수 계산 실패 — 기본값 사용: %s", _env_err)
            env = {"score": 50, "grade": "B", "position_mult": 0.7,
                   "tradeable": True, "scores": {}, "detail": {}}

        self.events.append(
            "market_environment",
            "trader.evaluate_and_buy",
            {"score": env["score"], "grade": env["grade"],
             "position_mult": env["position_mult"],
             "tradeable": env["tradeable"],
             "detail": env.get("detail", {})},
            severity="INFO" if env["tradeable"] else "WARN",
        )
        if not env["tradeable"]:
            grade_detail = " | ".join(
                f"{k}: {v}" for k, v in (env.get("detail") or {}).items()
            )
            logger.warning(
                "시장 환경 D등급(%d점) — 신규 매수 차단 | %s", env["score"], grade_detail
            )
            if self.slack:
                self.slack.send(
                    f"⚠️ *시장환경 D등급* ({env['score']}점) — 신규 매수 차단\n{grade_detail}"
                )
            return []

        # 레짐 기반 신호 생성 (RSI는 아래에서 후보별로 계산)
        strategy_signals = {
            s.ticker: s
            for s in self.strategy_engine.generate_signals(candidates)
        }

        buy_list = []
        for candidate in candidates:
            if len(buy_list) >= slots:
                break

            ticker = candidate['ticker']
            name = candidate['name']

            try:
                bars = candidate.get('_bars')
                if bars is None or getattr(bars, "empty", True):
                    bars = _fetch_ohlcv_pykrx(ticker, days=max(cfg.RSI_PERIOD * 3, 80))
            except Exception as e:
                logger.warning("[%s] OHLCV 조회 실패: %s", ticker, e)
                self._record_buy_skip(candidate, "ohlcv_fetch_failed", {"error": str(e)[:180]}, severity="WARN")
                continue

            # ── 기술적 지표 (screener 사전계산 재사용 — 중복 조회 방지) ────────
            try:
                ind = candidate.get('_indicators') or build_signal_indicators(bars, ticker)
            except Exception as e:
                logger.warning("[%s] 지표 계산 실패: %s", ticker, e)
                ind = {"ok": False, "signal_score": 0}

            if not ind.get("ok"):
                rsi_fallback, bar_count = build_rsi_series(self.client, ticker, cfg.RSI_PERIOD)
                if math.isnan(rsi_fallback):
                    logger.info("[%s] 지표 계산 불가: %s", ticker, ind.get("reason", ""))
                    self._record_buy_skip(
                        candidate,
                        "indicator_unavailable",
                        {"reason": ind.get("reason", ""), "fallback_bars": bar_count},
                        severity="WARN",
                    )
                    continue
                fallback_score = int(
                    candidate.get("screener_signal_score")
                    or candidate.get("signal_score")
                    or cfg.MIN_SIGNAL_SCORE
                )
                ind = {
                    "ok": True,
                    "rsi": rsi_fallback,
                    "signal_score": fallback_score,
                    "fallback": "rsi_only",
                    "bar_count": bar_count,
                }
                logger.warning(
                    "[%s] 상세 지표 불가 → RSI fallback 사용 | RSI=%.1f bars=%d score=%d",
                    ticker,
                    rsi_fallback,
                    bar_count,
                    fallback_score,
                )

            rsi = ind.get("rsi", float("nan"))
            if math.isnan(rsi):
                logger.info("[%s] RSI 계산 불가 (봉 부족)", ticker)
                self._record_buy_skip(candidate, "rsi_unavailable", {"signal_score": ind.get("signal_score")})
                continue

            # ── 신호 품질 게이트 ─────────────────────────────────────────────
            signal_score = ind.get("signal_score", 0)
            if signal_score < cfg.MIN_SIGNAL_SCORE:
                logger.info("[%s] 신호 품질 미달 (%d < %d) → 패스",
                            ticker, signal_score, cfg.MIN_SIGNAL_SCORE)
                self._record_buy_skip(
                    candidate,
                    "signal_score_low",
                    {"signal_score": signal_score, "min_signal_score": cfg.MIN_SIGNAL_SCORE, "rsi": round(rsi, 2)},
                )
                continue

            # ── 포지션 상관관계 게이트 (52주 위치 + 섹터 프록시) ─────────────
            open_positions = [p for p in self.positions if p.is_open]
            corr_penalty = self._correlation_gate(candidate, open_positions)
            if corr_penalty > 0:
                adjusted_score = signal_score - corr_penalty
                logger.info(
                    "[%s] 상관관계 페널티 -%d → 조정점수=%d",
                    ticker, corr_penalty, adjusted_score,
                )
                signal_score = adjusted_score
                if signal_score < cfg.MIN_SIGNAL_SCORE:
                    logger.info(
                        "[%s] 상관관계 조정 후 신호 미달 (%d < %d) → 패스",
                        ticker, signal_score, cfg.MIN_SIGNAL_SCORE,
                    )
                    self._record_buy_skip(
                        candidate,
                        "correlation_penalty",
                        {
                            "adjusted_score": signal_score,
                            "penalty": corr_penalty,
                            "min_signal_score": cfg.MIN_SIGNAL_SCORE,
                        },
                    )
                    continue

            # 전략 엔진 신호 확인 (레짐 파라미터 적용)
            sig = strategy_signals.get(ticker)
            if sig is None or sig.signal == "NO_SIGNAL":
                logger.info("[%s] 전략 엔진 신호 없음 (레짐 필터 탈락)", ticker)
                self._record_buy_skip(candidate, "strategy_no_signal", {"rsi": round(rsi, 2), "signal_score": signal_score})
                continue

            # ── 신호 품질 기반 RSI 임계값 유연 조정 ─────────────────────────
            # 고품질 갭다운(signal_score ≥ RSI_HIGH_SCORE_MIN)은 RSI 기준을 소폭 완화.
            # 단순 공식이 아니라 "확신도가 높으면 조금 더 용인"하는 실전 판단을 반영.
            base_rsi_threshold = sig.indicators.get("rsi_threshold", cfg.RSI_BUY_THRESHOLD)
            if cfg.RSI_FLEXIBLE_THRESHOLD and signal_score >= cfg.RSI_HIGH_SCORE_MIN:
                rsi_threshold = base_rsi_threshold + cfg.RSI_HIGH_SCORE_BONUS
            else:
                rsi_threshold = base_rsi_threshold

            if rsi > rsi_threshold:
                logger.info(
                    "[%s] RSI=%.1f > %.1f (레짐=%s 기준%.1f+보너스%.1f) → 패스",
                    ticker, rsi, rsi_threshold, sig.regime,
                    base_rsi_threshold, rsi_threshold - base_rsi_threshold,
                )
                self._record_buy_skip(
                    candidate,
                    "rsi_above_threshold",
                    {
                        "rsi": round(rsi, 2),
                        "threshold": rsi_threshold,
                        "base_threshold": base_rsi_threshold,
                        "signal_score": signal_score,
                        "regime": sig.regime,
                    },
                )
                continue

            # ── 추세 필터: MA60 기준 과도한 이탈 경고 ────────────────────────
            ma_info   = ind.get("ma") or {}
            pct_ma60  = ma_info.get("pct_from_ma60")
            if pct_ma60 is not None and pct_ma60 < -15.0:
                logger.info("[%s] MA60 대비 %.1f%% 이탈 — 추세 붕괴 의심, 패스", ticker, pct_ma60)
                self._record_buy_skip(candidate, "ma60_breakdown", {"pct_from_ma60": pct_ma60, "rsi": round(rsi, 2)})
                continue

            # ── 다중 지표 신뢰도 부스트 (MACD/BB/StochRSI/Volume) ────────────
            ind_boost = self.strategy_engine.compute_indicator_boost(ind, sig.regime)
            if ind_boost > 0:
                sig.confidence = min(100.0, sig.confidence + ind_boost)
                sig.notes.append(f"다중지표 부스트 +{ind_boost:.0f}pt")
                sig.indicators.update({
                    "macd_bullish_cross": (ind.get("macd") or {}).get("bullish_cross"),
                    "macd_hist_rising":   (ind.get("macd") or {}).get("histogram_rising"),
                    "bb_pct_b":           (ind.get("bb") or {}).get("pct_b"),
                    "stoch_k":            (ind.get("stoch_rsi") or {}).get("k"),
                    "volume_ratio":       (ind.get("volume") or {}).get("ratio_vs_avg"),
                })

            logger.info(
                "[%s] 전략신호 %s | 신뢰도=%.0f%%(부스트+%.0f) | 신호점수=%d | RSI=%.1f | 레짐=%s | %s",
                ticker, sig.signal, sig.confidence, ind_boost, signal_score, rsi, sig.regime,
                " | ".join(sig.notes),
            )

            # 현재가 및 ATR 확인
            price_info = self.client.get_price(ticker)
            current_price = price_info['current']
            if current_price <= 0:
                self._record_buy_skip(candidate, "invalid_current_price", {"current_price": current_price}, severity="WARN")
                continue

            data_quality = None
            if cfg.USE_DATA_QUALITY_GUARD:
                data_quality = evaluate_candidate_data_quality(
                    candidate,
                    current_price=current_price,
                    now=datetime.now(),
                    max_age_minutes=cfg.DATA_MAX_STALENESS_MIN,
                    min_trading_value_krw=cfg.DATA_MIN_TRADING_VALUE_KRW,
                )
                self.events.append(
                    "data_quality",
                    "trader.evaluate_and_buy",
                    {"ticker": ticker, "name": name, **data_quality.as_dict()},
                    severity="INFO" if data_quality.is_tradeable else "WARN",
                )
                if not data_quality.is_tradeable:
                    logger.warning(
                        "[%s] 데이터 품질 차단 | %s",
                        ticker,
                        " / ".join(data_quality.blockers),
                    )
                    self._record_buy_skip(
                        candidate,
                        "data_quality_blocked",
                        data_quality.as_dict(),
                        severity="WARN",
                    )
                    continue

            # ── 장중 가격 흐름 분석 (낙하도 vs 회복 모멘텀) ─────────────────
            # 실전 판단: 갭다운 후 시초가 대비 '아직도 떨어지는 중'이면 매수 보류.
            # '조금이라도 회복 중'이면 신호 점수를 보너스로 높인다.
            # 고정 공식이 아니라 "지금 방향"을 보는 것.
            open_price_c = float(candidate.get('open', 0))
            if open_price_c > 0:
                intra_chg_pct = (current_price / open_price_c - 1) * 100
                if intra_chg_pct < -1.5:
                    # 시초가 대비 1.5% 초과 하락 중 → 매도 압력 지속, 패스
                    logger.info(
                        "[%s] 장중 추가 하락 %.1f%% (시초가 대비) — 패닉 셀 지속, 패스",
                        ticker, intra_chg_pct,
                    )
                    self._record_buy_skip(
                        candidate,
                        "intraday_drop_after_gap",
                        {"current_price": current_price, "open": open_price_c,
                         "intra_chg_pct": round(intra_chg_pct, 3)},
                    )
                    continue
                elif intra_chg_pct >= 0.3:
                    # 시초가 대비 0.3% 이상 회복 중 → 매도 압력 소진 신호, 점수 보너스
                    recovery_bonus = min(10, int(intra_chg_pct * 4))
                    signal_score = min(100, signal_score + recovery_bonus)
                    logger.info(
                        "[%s] 장중 회복 +%.1f%% — 회복 모멘텀 보너스 +%d → 신호=%d",
                        ticker, intra_chg_pct, recovery_bonus, signal_score,
                    )

            # ── DART 공시 위험 필터 ───────────────────────────────────────────
            if cfg.DART_FILTER_ENABLED:
                try:
                    from src.market.dart_filter import check_dart_risk
                    dart = check_dart_risk(ticker, cfg.DART_API_KEY, cfg.DART_LOOKBACK_DAYS)
                    self.events.append(
                        "dart_filter",
                        "trader.evaluate_and_buy",
                        {"ticker": ticker, "name": name, "risk_level": dart.risk_level,
                         "message": dart.message, "block_keywords": dart.block_keywords,
                         "caution_keywords": dart.caution_keywords},
                        severity="INFO" if dart.is_tradeable else "WARN",
                    )
                    if not dart.is_tradeable:
                        logger.warning(
                            "[%s] DART 매수 차단 | %s", ticker, dart.message,
                        )
                        self._record_buy_skip(
                            candidate, "dart_block",
                            {"risk_level": dart.risk_level, "keywords": dart.block_keywords,
                             "message": dart.message},
                            severity="WARN",
                        )
                        if self.slack and dart.block_keywords:
                            self.slack.send(
                                f"🚫 *DART 매수 차단* | {name}({ticker})\n"
                                f"{dart.message}"
                            )
                        continue
                    if dart.risk_level == 'CAUTION':
                        penalty = dart.signal_penalty
                        signal_score = max(0, signal_score - penalty)
                        logger.info(
                            "[%s] DART 주의 패널티 -%d → 조정신호=%d | %s",
                            ticker, penalty, signal_score, dart.message,
                        )
                        if signal_score < cfg.MIN_SIGNAL_SCORE:
                            self._record_buy_skip(
                                candidate, "dart_caution_penalty",
                                {"adjusted_score": signal_score, "penalty": penalty,
                                 "message": dart.message},
                            )
                            continue
                except Exception as _dart_err:
                    logger.debug("[%s] DART 필터 실패 — 스킵: %s", ticker, _dart_err)

            # ── 포트폴리오 가치 (ATR 리스크 예산 + Kelly 공통 사용) ───────────
            try:
                balance = self.client.get_balance()
                portfolio_value = balance.get('total_eval') or cfg.ORDER_AMOUNT * cfg.MAX_POSITIONS
            except Exception:
                portfolio_value = cfg.ORDER_AMOUNT * cfg.MAX_POSITIONS

            # ── 동적 주문 금액 계산 ───────────────────────────────────────────
            # 'dynamic' 모드: 포트폴리오 가치의 % 기반, min/max 클램핑
            # 'fixed' 모드: 환경변수 ORDER_AMOUNT 고정값
            if cfg.ORDER_AMOUNT_MODE == 'dynamic':
                max_order_krw = max(
                    cfg.DYNAMIC_ORDER_MIN_KRW,
                    min(
                        int(portfolio_value * cfg.DYNAMIC_ORDER_MAX_PCT / 100),
                        cfg.DYNAMIC_ORDER_MAX_KRW,
                    ),
                )
            else:
                max_order_krw = cfg.ORDER_AMOUNT

            # ── 신호 강도 기반 주문 금액 스케일링 ─────────────────────────────
            # 팩터품질(35%) + 기술신호점수(35%) + 전략신뢰도(30%) 복합 → ×0.6~1.4
            # 장기 운용 기준: 확신도 높은 종목에 더 배팅, 낮으면 자동 축소
            if cfg.SIGNAL_SIZING_ENABLED:
                _factor_q  = float(candidate.get('score') or 0.5)
                _technical = min(signal_score, 100) / 100.0
                _strategy_c = min(sig.confidence, 100) / 100.0
                _composite = _factor_q * 0.35 + _technical * 0.35 + _strategy_c * 0.30
                _sig_mult = cfg.SIGNAL_SIZING_MIN_MULT + _composite * (
                    cfg.SIGNAL_SIZING_MAX_MULT - cfg.SIGNAL_SIZING_MIN_MULT
                )
                _sig_mult = max(cfg.SIGNAL_SIZING_MIN_MULT,
                                min(cfg.SIGNAL_SIZING_MAX_MULT, _sig_mult))
                _orig_krw = max_order_krw
                max_order_krw = max(cfg.DYNAMIC_ORDER_MIN_KRW,
                                    int(max_order_krw * _sig_mult))
                logger.info(
                    "[%s] 신호사이징 | 팩터=%.2f 기술=%d 신뢰=%.0f → 복합=%.2f ×%.2f | %s→%s원",
                    ticker, _factor_q, signal_score, sig.confidence,
                    _composite, _sig_mult,
                    f"{_orig_krw:,}", f"{max_order_krw:,}",
                )

            # ── 성과 피드백 사이징 (DB 전체 이력 + 변동성 + 드로우다운 + 일중PnL) ──
            # 최근 성과가 좋으면 금액 상향, 나쁘면 하향. 자동 판단.
            try:
                from src.market.performance_sizer import compute_sizing_decision
                _closed_all = [p for p in self.positions if p.exit_price is not None]
                _today_pnl = self._today_pnl_krw()
                _today_pnl_pct = (_today_pnl / portfolio_value * 100) if portfolio_value > 0 else 0.0
                _peak = None
                if db is not None:
                    try:
                        _peak = db.peak_portfolio_value() or portfolio_value
                    except Exception:
                        _peak = portfolio_value
                sizing_dec = compute_sizing_decision(
                    closed_positions=_closed_all,
                    portfolio_value=portfolio_value,
                    peak_portfolio_value=_peak,
                    today_pnl_pct=_today_pnl_pct,
                    daily_loss_limit_pct=2.0,
                )
                if sizing_dec.final_mult != 1.0:
                    orig_krw = max_order_krw
                    max_order_krw = max(
                        cfg.DYNAMIC_ORDER_MIN_KRW,
                        int(max_order_krw * sizing_dec.final_mult),
                    )
                    sizing_dec.log_summary()
                    logger.info(
                        "[%s] 성과사이징 | %s원 → %s원 (×%.2f)",
                        ticker, f"{orig_krw:,.0f}", f"{max_order_krw:,.0f}",
                        sizing_dec.final_mult,
                    )
                self.events.append(
                    "performance_sizing",
                    "trader.evaluate_and_buy",
                    {"ticker": ticker, "final_mult": sizing_dec.final_mult,
                     "perf_scalar": sizing_dec.perf_scalar,
                     "vol_scalar": sizing_dec.vol_scalar,
                     "dd_scalar": sizing_dec.dd_scalar,
                     "today_pnl_pct": round(_today_pnl_pct, 3),
                     "win_rate": sizing_dec.win_rate,
                     "sharpe": sizing_dec.sharpe,
                     "max_order_krw": max_order_krw,
                     "note": sizing_dec.note},
                    severity="INFO",
                )
            except Exception as _ps_err:
                logger.debug("[%s] 성과 사이징 계산 실패 — 기본 금액 유지: %s", ticker, _ps_err)

            # ── ATR 기반 포지션 크기 + 손절가 계산 ───────────────────────────
            atr = candidate.get('atr') or 0.0
            if atr and not math.isnan(atr) and atr > 0:
                risk_budget_krw = portfolio_value * cfg.RISK_PER_TRADE_PCT / 100
                risk_per_share = atr * cfg.ATR_STOP_MULT
                qty_by_risk = max(1, int(risk_budget_krw / risk_per_share))
                qty_by_cap = max(1, max_order_krw // current_price)
                qty = min(qty_by_risk, qty_by_cap)
                stop_price = current_price - risk_per_share
                logger.info(
                    "[%s] 리스크 비례 포지션 | ATR=%.0f 손절가=%.0f 리스크예산=%s 주문상한=%s 수량=%d주",
                    ticker, atr, stop_price,
                    f"{risk_budget_krw:,.0f}원", f"{max_order_krw:,.0f}원", qty,
                )
            else:
                qty = max(1, max_order_krw // current_price)
                stop_price = current_price * (1 + cfg.STOP_LOSS_PCT / 100)
                logger.info("[%s] ATR 없음 → 고정 손절 %.1f%% 적용", ticker, cfg.STOP_LOSS_PCT)

            # 환경 등급 기반 포지션 크기 조정 (B=70%, C=50%, D는 이미 차단됨)
            pos_mult = env.get("position_mult", 1.0)
            if pos_mult < 1.0:
                orig_qty = qty
                qty = max(1, math.floor(qty * pos_mult))
                if orig_qty != qty:
                    logger.info(
                        "[%s] 환경%s등급(x%.1f) 포지션 축소: %d→%d주",
                        ticker, env["grade"], pos_mult, orig_qty, qty,
                    )

            # ── Kelly Criterion 포지션 상한 (Half-Kelly 기반) ────────────────
            kelly_f = self._kelly_fraction()
            max_kelly_qty = max(1, int(portfolio_value * kelly_f / current_price))
            if qty > max_kelly_qty:
                logger.info(
                    "[%s] Kelly(%.0f%%) 포지션 상한: %d→%d주",
                    ticker, kelly_f * 100, qty, max_kelly_qty,
                )
                qty = max_kelly_qty

            sizing = None
            # ── 포트폴리오 품질 기반 비중 산정 ─────────────────────────────
            if cfg.USE_PORTFOLIO_SIZING:
                sizing = self._portfolio_sizing_decision(candidate, qty, current_price)
                self.events.append(
                    "portfolio_sizing",
                    "trader.evaluate_and_buy",
                    sizing.as_dict(),
                    severity="INFO" if sizing.recommended_qty > 0 else "WARN",
                )
                if sizing.recommended_qty <= 0:
                    logger.info("[%s] 포트폴리오 사이징 결과 매수 수량 0주 → 패스", ticker)
                    self._record_buy_skip(
                        candidate,
                        "portfolio_sizing_zero",
                        sizing.as_dict(),
                        severity="WARN",
                    )
                    continue
                if sizing.recommended_qty < qty:
                    logger.info(
                        "[%s] 포트폴리오 사이징 수량 축소 | %d주 → %d주 | %s",
                        ticker,
                        qty,
                        sizing.recommended_qty,
                        " / ".join(sizing.warnings or sizing.reasons),
                    )
                    qty = sizing.recommended_qty

            assessment = self._assess_buy_risk(candidate, qty, current_price, rsi)
            self.events.append(
                "risk_assessment",
                "trader.evaluate_and_buy",
                {
                    "ticker": ticker,
                    "name": name,
                    "side": "BUY",
                    "requested_qty": qty,
                    "price": current_price,
                    "rsi": round(rsi, 2),
                    "allowed": assessment.is_allowed,
                    "verdict": assessment.final_verdict,
                    "recommended_qty": assessment.recommended_quantity,
                    "blocking_checks": assessment.blocking_checks,
                    "warning_checks": assessment.warning_checks,
                    "summary": assessment.summary(),
                },
                severity="INFO" if assessment.is_allowed else "WARN",
            )
            if not assessment.is_allowed:
                logger.error(
                    "[%s] 리스크 엔진 차단 | %s",
                    ticker, assessment.summary()
                )
                self._record_buy_skip(
                    candidate,
                    "risk_blocked",
                    {
                        "requested_qty": qty,
                        "price": current_price,
                        "rsi": round(rsi, 2),
                        "verdict": assessment.final_verdict,
                        "blocking_checks": assessment.blocking_checks,
                        "warning_checks": assessment.warning_checks,
                        "summary": assessment.summary(),
                    },
                    severity="WARN",
                )
                if self.slack:
                    self.slack.send(
                        f"⛔ *매수 차단* | {name}({ticker})\n"
                        f"{assessment.summary()}"
                    )
                continue

            if assessment.recommended_quantity < qty:
                logger.warning(
                    "[%s] 리스크 엔진 수량 축소 | %d주 → %d주 | %s",
                    ticker, qty, assessment.recommended_quantity,
                    ', '.join(assessment.warning_checks) or assessment.final_verdict,
                )
                qty = assessment.recommended_quantity

            quality = None
            if cfg.USE_EXECUTION_QUALITY:
                quality = self._execution_quality(candidate, qty, current_price)
                self.events.append(
                    "execution_quality",
                    "trader.evaluate_and_buy",
                    {"ticker": ticker, "name": name, **quality.as_dict()},
                    severity="INFO" if quality.score >= cfg.EXECUTION_QUALITY_REDUCE_BELOW else "WARN",
                )
                if quality.score < cfg.EXECUTION_QUALITY_REDUCE_BELOW and qty > 1:
                    reduced_qty = max(1, math.floor(qty * cfg.EXECUTION_QUALITY_REDUCE_MULT))
                    logger.warning(
                        "[%s] 체결품질 %s(%d점) 낮음 → 시장가 수량 축소 %d→%d주",
                        ticker, quality.grade, quality.score, qty, reduced_qty,
                    )
                    qty = reduced_qty

            decision = build_trade_decision_packet(
                candidate=candidate,
                requested_qty=int(assessment.requested_quantity or qty),
                current_qty=qty,
                signal_confidence=sig.confidence,
                signal_score=signal_score,
                risk_assessment=assessment,
                sizing_decision=sizing,
                execution_quality=quality,
                data_quality=data_quality,
                market_environment=env,
            )
            self.events.append(
                "trade_decision",
                "trader.evaluate_and_buy",
                decision.as_dict(),
                severity="INFO" if decision.is_actionable else "WARN",
            )
            if not decision.is_actionable:
                logger.info(
                    "[%s] 최종 매수 의사결정 %s — %s",
                    ticker,
                    decision.action,
                    " / ".join(decision.blockers or decision.warnings or decision.reasons),
                )
                self._record_buy_skip(
                    candidate,
                    f"trade_decision_{decision.action.lower()}",
                    decision.as_dict(),
                    severity="WARN",
                )
                continue
            if decision.final_qty < qty:
                logger.info(
                    "[%s] 최종 의사결정 수량 보정 | %d주 → %d주 | 확신도=%d",
                    ticker, qty, decision.final_qty, decision.conviction_score,
                )
                qty = decision.final_qty

            if cfg.USE_AI_TRADE_CONFIRM:
                # AI는 기본적으로 자문/감사 로그다. 주문 차단권은 명시 옵션이 켜질 때만 부여한다.
                try:
                    from src.market.environment import ai_trade_confirm
                    _ai = ai_trade_confirm(
                        ticker=ticker,
                        name=name,
                        gap_pct=candidate["gap_pct"],
                        rsi=rsi,
                        volume_ratio=candidate.get("volume_ratio") or 1.0,
                        env=env,
                        signal_score=signal_score,
                        ind=ind,
                    )
                    self.events.append(
                        "ai_trade_confirm",
                        "trader.evaluate_and_buy",
                        {
                            "ticker": ticker,
                            "name": name,
                            "can_block": cfg.AI_TRADE_CONFIRM_CAN_BLOCK,
                            **_ai,
                        },
                        severity="INFO" if _ai["decision"] == "BUY_CONFIRM" else "WARN",
                    )
                    if _ai["decision"] == "PASS" and cfg.AI_TRADE_CONFIRM_CAN_BLOCK:
                        logger.info(
                            "[%s] AI 매수 거부 (확신:%d%%) — %s",
                            ticker, _ai.get("confidence", 0), _ai.get("reason", ""),
                        )
                        self._record_buy_skip(
                            candidate,
                            "ai_rejected",
                            {
                                "confidence": _ai.get("confidence", 0),
                                "reason": _ai.get("reason", ""),
                                "rsi": round(rsi, 2),
                                "signal_score": signal_score,
                            },
                            severity="WARN",
                        )
                        if self.slack:
                            self.slack.send(
                                f"🤖 *AI 매수 거부* | {name}({ticker})\n"
                                f"확신:{_ai.get('confidence', 0)}% | {_ai.get('reason', '')}"
                            )
                        continue
                    if _ai["decision"] == "PASS":
                        logger.info(
                            "[%s] AI 자문 PASS이나 차단권 비활성 → 로컬 퀀트 판단 유지",
                            ticker,
                        )
                except Exception as _ai_err:
                    logger.warning("[%s] AI 매수 확인 실패 — 로컬 퀀트 판단 유지: %s", ticker, _ai_err)

            try:
                # ── 지정가 vs 시장가 진입 판단 ──────────────────────────────
                # 갭다운 직후 호가가 얇아 시장가는 불리한 체결 위험이 있다.
                # USE_LIMIT_ORDER_ENTRY=true 이면 스캔 시점 가격 기준으로 지정가 제출.
                # 현재가 대비 LIMIT_ENTRY_DISCOUNT_PCT% 낮게 설정해 인내심 있는 진입.
                if cfg.USE_LIMIT_ORDER_ENTRY:
                    _disc = cfg.LIMIT_ENTRY_DISCOUNT_PCT / 100
                    _raw_limit = current_price * (1 - _disc)
                    limit_px = int((_raw_limit // 10) * 10) or int(current_price)  # 10원 단위 절사
                    _otype = "LIMIT"
                else:
                    limit_px = 0
                    _otype = "MARKET"

                order = self.execution.submit_order(OrderRequest(
                    ticker=ticker,
                    side="BUY",
                    quantity=qty,
                    order_type=_otype,
                    limit_price=limit_px,
                    strategy_id="gapdown_rsi",
                    idempotency_key=f"gapdown_rsi:BUY:{ticker}:{candidate.get('screened_at', '')}",
                ))
                logger.info(
                    "[%s] %s 주문 제출 | 수량=%d주 | %s | 한도가=%s",
                    ticker, _otype, qty,
                    f"{current_price:,.0f}원(현재)",
                    f"{limit_px:,.0f}원" if limit_px else "시장가",
                )
                if not order.is_accepted:
                    raise RuntimeError(order.error or f"주문 실패: {order.status}")
                self._record_order_lifecycle(
                    source="trader.evaluate_and_buy",
                    side="BUY",
                    ticker=ticker,
                    order=order,
                )
                if order.filled_quantity <= 0:
                    logger.warning(
                        "[%s] 주문 접수됐지만 체결 없음 | status=%s order_no=%s remaining=%d",
                        ticker,
                        order.status,
                        order.order_no,
                        order.remaining_quantity,
                    )
                    self.events.append(
                        "order_unfilled",
                        "trader.evaluate_and_buy",
                        {
                            "ticker": ticker,
                            "name": name,
                            "side": "BUY",
                            "status": order.status,
                            "order_no": order.order_no,
                            "requested_qty": qty,
                            "filled_qty": order.filled_quantity,
                            "remaining_qty": order.remaining_quantity,
                            "dry_run": self.dry_run,
                        },
                        severity="WARN",
                    )
                    self._record_buy_skip(
                        candidate,
                        "order_unfilled",
                        {
                            "status": order.status,
                            "order_no": order.order_no,
                            "requested_qty": qty,
                            "filled_qty": order.filled_quantity,
                            "remaining_qty": order.remaining_quantity,
                        },
                        severity="WARN",
                    )
                    continue
                self.events.append(
                    "order",
                    "trader.evaluate_and_buy",
                    {
                        "ticker": ticker,
                        "name": name,
                        "side": "BUY",
                        "status": order.status,
                        "order_no": order.order_no,
                        "requested_qty": qty,
                        "filled_qty": order.filled_quantity,
                        "remaining_qty": order.remaining_quantity,
                        "avg_fill_price": order.avg_fill_price,
                        "dry_run": self.dry_run,
                    },
                    severity="INFO",
                )

                filled_qty = order.filled_quantity
                buy_price = order.avg_fill_price or float(current_price)
                trade_id = db.record_trade(
                    ticker=ticker, side="BUY", quantity=filled_qty,
                    entry_price=buy_price, order_no=order.order_no,
                    strategy_id="gapdown_rsi", dry_run=self.dry_run,
                    extra={"rsi": round(rsi, 2), "gap_pct": candidate["gap_pct"],
                           "signal_score": signal_score},
                ) if db else None
                _tp1 = round(buy_price + atr * cfg.ATR_TP1_MULT, 0) if atr > 0 else 0.0
                pos = Position(
                    ticker=ticker,
                    name=name,
                    qty=filled_qty,
                    buy_price=buy_price,
                    buy_time=datetime.now(),
                    gap_pct=candidate['gap_pct'],
                    rsi_at_buy=round(rsi, 2),
                    atr=atr,
                    stop_price=stop_price,
                    order_no=order.order_no,
                    atr_tp1_price=_tp1,
                    tranche_qty=filled_qty // 2,
                    initial_qty=filled_qty,
                    signal_score=signal_score,
                    sector=candidate.get('sector', ''),
                    position_52w=candidate.get('position_52w'),
                    vwrsi_at_buy=(ind.get("vwrsi") or {}).get("vwrsi"),
                    cmf_at_buy=(ind.get("cmf") or {}).get("cmf"),
                )
                pos._db_trade_id = trade_id
                self.positions.append(pos)
                buy_list.append(pos)

                logger.info(
                    "✅ 매수 완료 | %s(%s) | %d주 | RSI=%.1f | 갭=%.1f%% | 신호=%d | 1차목표=%.0f",
                    name, ticker, filled_qty, rsi, candidate['gap_pct'], signal_score, _tp1,
                )

                if self.slack:
                    _order_krw = int(buy_price * filled_qty)
                    _dart_note = ""
                    try:
                        from src.market.dart_filter import _result_cache
                        _dr = _result_cache.get(ticker)
                        if _dr and _dr.caution_keywords:
                            _dart_note = f"\n⚠️ DART 주의: {', '.join(_dr.caution_keywords[:2])}"
                    except Exception:
                        pass
                    self.slack.send(
                        f"🟢 *매수* | {name}({ticker})\n"
                        f"주문번호: {order.order_no}\n"
                        f"가격: {buy_price:,.0f}원 | 수량: {filled_qty}주 | 금액: {_order_krw:,.0f}원\n"
                        f"RSI: {rsi:.1f} | 갭: {candidate['gap_pct']:+.1f}%\n"
                        f"신호점수: {signal_score} | 1차목표: {_tp1:,.0f}원 | 손절: {stop_price:,.0f}원"
                        f"{_dart_note}"
                    )

            except Exception as e:
                logger.error("[%s] 매수 주문 실패: %s", ticker, e)
                self.events.append(
                    "order",
                    "trader.evaluate_and_buy",
                    {"ticker": ticker, "side": "BUY", "error": str(e), "dry_run": self.dry_run},
                    severity="ERROR",
                )
                self._record_buy_skip(candidate, "order_error", {"error": str(e)[:180]}, severity="ERROR")

        return buy_list

    # ── 모니터링 ──────────────────────────────────────────────────────────────

    def monitor(self) -> list[Position]:
        """
        REST 폴링 기반 포지션 모니터링 (30-60초 간격 폴백).
        WebSocket 실시간 모니터(RealtimePositionMonitor)가 활성 중일 때는
        이미 WS에서 처리된 포지션을 락으로 보호하여 중복 청산 방지.
        """
        closed = []
        for pos in self.positions:
            if not pos.is_open:
                continue
            try:
                info = self.client.get_price(pos.ticker)
                current_price = float(info['current'])
                if current_price <= 0:
                    continue
                with self._monitor_lock:
                    if not pos.is_open:  # WS 모니터가 이미 처리했을 수 있음
                        continue
                    was_closed = self._check_single_position(pos, current_price)
                if was_closed:
                    closed.append(pos)
            except Exception as e:
                logger.warning("[%s] 모니터링 오류: %s", pos.ticker, e)

        return closed

    def _check_single_position(self, pos: "Position", current_price: float) -> bool:
        """
        단일 포지션 손절·익절·시간스탑 즉시 체크 (5단계).

        반환: True=청산 완료, False=유지
        호출자는 반드시 _monitor_lock 보유 상태에서 호출해야 한다.
        """
        pnl_pct = pos.pnl_pct(current_price)

        # ① 장중 시간 스탑
        if (pos.hold_hours() >= cfg.TIME_STOP_HOURS
                and pnl_pct < cfg.TIME_STOP_MIN_LOSS_PCT):
            logger.info(
                "[%s] 시간 스탑 | %.1f시간 보유 | %.2f%%",
                pos.ticker, pos.hold_hours(), pnl_pct,
            )
            self._close_position(pos, current_price, 'time_stop')
            return True

        # ② 1차 익절 (50% 트랜치 → 손절 손익분기 이동)
        if (not pos.tranche1_sold
                and pos.atr_tp1_price > 0
                and current_price >= pos.atr_tp1_price):
            sell_qty = pos.tranche_qty if pos.tranche_qty > 0 else max(1, pos.qty // 2)
            if sell_qty >= pos.qty:
                self._close_position(pos, current_price, 'take_profit')
                return True
            self._partial_close(pos, sell_qty, current_price, 'tp1_partial')
            pos.tranche1_sold = True
            pos.breakeven_stop = round(pos.buy_price * 1.001, 0)
            pos.stop_price = pos.breakeven_stop
            logger.info(
                "[%s] 1차 익절 완료 | 손익분기 → %.0f원 | 잔여 %d주",
                pos.ticker, pos.breakeven_stop, pos.qty,
            )
            return False

        # ③ 트레일링 스탑 갱신 (TRAIL_ACTIVATE_PCT 진입 후 활성)
        if pnl_pct >= cfg.TRAIL_ACTIVATE_PCT and pos.atr > 0:
            new_trail = current_price - pos.atr * cfg.ATR_STOP_MULT
            if pos.trail_stop is None or new_trail > pos.trail_stop:
                pos.trail_stop = new_trail
                logger.info(
                    "[%s] 트레일링 스탑 갱신 → %.0f원 (현재 %.0f원, +%.1f%%)",
                    pos.ticker, new_trail, current_price, pnl_pct,
                )
            if current_price <= pos.trail_stop:
                self._close_position(pos, current_price, 'trail_stop')
                return True

        # ④ 2차 익절 (잔여 전량)
        if (pos.tranche1_sold and pos.atr > 0
                and current_price >= pos.buy_price + pos.atr * cfg.ATR_TP2_MULT):
            self._close_position(pos, current_price, 'take_profit')
            return True

        # ⑤ 손절 / 손익분기 스탑
        effective_stop = pos.breakeven_stop if pos.breakeven_stop else pos.stop_price
        if effective_stop > 0 and current_price <= effective_stop:
            reason = (
                'breakeven_stop' if pos.tranche1_sold and pos.breakeven_stop
                else 'stop_loss'
            )
            self._close_position(pos, current_price, reason)
            return True

        return False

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
            order = self.execution.submit_order(OrderRequest(
                ticker=pos.ticker,
                side="SELL",
                quantity=pos.qty,
                order_type="MARKET",
                strategy_id="gapdown_rsi",
                idempotency_key=f"gapdown_rsi:SELL:{pos.ticker}:{pos.order_no}:{reason}",
            ))
            if not order.is_accepted:
                raise RuntimeError(order.error or f"주문 실패: {order.status}")
            self._record_order_lifecycle(
                source="trader.close_position",
                side="SELL",
                ticker=pos.ticker,
                order=order,
            )
            self.events.append(
                "order",
                "trader.close_position",
                {
                    "ticker": pos.ticker,
                    "name": pos.name,
                    "side": "SELL",
                    "reason": reason,
                    "status": order.status,
                    "order_no": order.order_no,
                    "requested_qty": pos.qty,
                    "filled_qty": order.filled_quantity,
                    "remaining_qty": order.remaining_quantity,
                    "avg_fill_price": order.avg_fill_price,
                    "dry_run": self.dry_run,
                },
                severity="INFO",
            )
        except Exception as e:
            logger.error("[%s] 매도 주문 실패: %s", pos.ticker, e)
            self.events.append(
                "order",
                "trader.close_position",
                {"ticker": pos.ticker, "side": "SELL", "reason": reason, "error": str(e), "dry_run": self.dry_run},
                severity="ERROR",
            )
            return

        pos.exit_price = float(current_price)
        pos.exit_time = datetime.now()
        pos.exit_reason = reason

        trade_id = getattr(pos, "_db_trade_id", None)
        if trade_id and db:
            db.close_trade(
                trade_id, exit_price=float(current_price),
                exit_reason=reason, exit_at=pos.exit_time,
            )

        pnl_pct = pos.pnl_pct(current_price)
        pnl_amt = pos.pnl_amount(current_price)
        emoji = '💰' if pnl_pct > 0 else '🔴'
        reason_kr = {
            'take_profit': '익절',
            'stop_loss': '손절',
            'trail_stop': '트레일스탑',
            'time_stop': '시간스탑',
            'breakeven_stop': '손익분기스탑',
            'eod': '장마감',
        }.get(reason, reason)

        logger.info(
            "%s %s | %s(%s) | %+.2f%% | %+d원 | %s",
            emoji, reason_kr, pos.name, pos.ticker, pnl_pct, pnl_amt, reason_kr
        )

        if self.sheets:
            self.sheets.log_trade(pos)

        if self.slack:
            self.slack.send(
                f"{emoji} *{reason_kr}* | {pos.name}({pos.ticker})\n"
                f"주문번호: {order.order_no}\n"
                f"매수: {pos.buy_price:,.0f}원 → 매도: {current_price:,}원\n"
                f"손익: {pnl_pct:+.2f}% ({pnl_amt:+,}원) | 수량: {pos.qty}주"
            )

    def _partial_close(self, pos: Position, qty: int, current_price: float, reason: str):
        """포지션의 일부 수량만 시장가 청산 (트랜치 익절용)."""
        try:
            order = self.execution.submit_order(OrderRequest(
                ticker=pos.ticker,
                side="SELL",
                quantity=qty,
                order_type="MARKET",
                strategy_id="gapdown_rsi",
                idempotency_key=f"gapdown_rsi:SELL_PARTIAL:{pos.ticker}:{pos.order_no}:{reason}",
            ))
            if not order.is_accepted:
                raise RuntimeError(order.error or f"주문 실패: {order.status}")
            self._record_order_lifecycle(
                source="trader.partial_close",
                side="SELL",
                ticker=pos.ticker,
                order=order,
            )
            self.events.append(
                "order",
                "trader.partial_close",
                {
                    "ticker": pos.ticker,
                    "name": pos.name,
                    "side": "SELL",
                    "reason": reason,
                    "partial": True,
                    "requested_qty": qty,
                    "remaining": pos.qty - qty,
                    "status": order.status,
                    "order_no": order.order_no,
                    "filled_qty": order.filled_quantity,
                    "avg_fill_price": order.avg_fill_price,
                    "dry_run": self.dry_run,
                },
                severity="INFO",
            )
        except Exception as e:
            logger.error("[%s] 부분 매도 주문 실패: %s", pos.ticker, e)
            self.events.append(
                "order",
                "trader.partial_close",
                {"ticker": pos.ticker, "side": "SELL", "reason": reason,
                 "error": str(e), "dry_run": self.dry_run},
                severity="ERROR",
            )
            return

        fill_price = order.avg_fill_price or current_price
        pos.qty -= qty
        pnl_pct = (fill_price - pos.buy_price) / pos.buy_price * 100
        pnl_amt = int((fill_price - pos.buy_price) * qty)

        logger.info(
            "💰 1차 익절 | %s(%s) | %d주 청산 | +%.2f%% | %+d원 | 잔여 %d주",
            pos.name, pos.ticker, qty, pnl_pct, pnl_amt, pos.qty,
        )

        if self.sheets:
            self.sheets.log_trade(pos)

        if self.slack:
            self.slack.send(
                f"💰 *1차 익절* | {pos.name}({pos.ticker})\n"
                f"주문번호: {order.order_no}\n"
                f"청산: {qty}주 @ {fill_price:,.0f}원\n"
                f"손익: {pnl_pct:+.2f}% ({pnl_amt:+,}원) | 잔여: {pos.qty}주\n"
                f"손절 → 손익분기 이동 예정"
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

    def _correlation_gate(
        self,
        candidate: dict,
        open_positions: list["Position"],
    ) -> int:
        """
        포지션 상관관계 프록시 페널티 (소프트 게이트, 신호 점수에서 차감).

        - 52주 위치가 ±0.15 이내인 기존 포지션 2개 이상: -10pt
        - 같은 섹터 기존 포지션이 1개 이상: -5pt (하드 게이트는 섹터 필터가 담당)
        최대 -15pt. 점수가 MIN_SIGNAL_SCORE 미만으로 떨어지면 매수 스킵.
        """
        if not open_positions:
            return 0

        c_sector = candidate.get("sector", "")
        c_pos52 = candidate.get("position_52w")
        similar_52w = 0
        same_sector = 0

        for pos in open_positions:
            pos_sector = getattr(pos, "sector", "")
            pos_52w = getattr(pos, "position_52w", None)
            if c_sector and pos_sector and c_sector == pos_sector:
                same_sector += 1
            if c_pos52 is not None and pos_52w is not None:
                if abs(c_pos52 - pos_52w) <= 0.15:
                    similar_52w += 1

        penalty = 0
        if similar_52w >= 2:
            penalty += 10
        if same_sector >= 1:
            penalty += 5
        return penalty

    def _kelly_fraction(self) -> float:
        """변동성 조정 Half-Kelly Criterion — DB 전체 이력 + 현 세션 통합.

        DB에서 실전 거래 이력 전체를 읽어 Half-Kelly와 Sharpe-Kelly를 계산.
        봇 재시작 시에도 과거 성과가 유지된다.
        DB 이력 부족 시 현 세션 in-memory 포지션으로 fallback.
        """
        # ── DB 전체 이력 우선 사용 ────────────────────────────────────────
        if db is not None:
            try:
                stats = db.trade_stats(limit=200, dry_run=False)
                n_db = stats.get("n_trades", 0)
                if n_db >= cfg.KELLY_MIN_TRADES:
                    win_rate = stats["win_rate"]
                    avg_win = stats["avg_win_pct"] / 100   # % → 소수
                    avg_loss = stats["avg_loss_pct"] / 100
                    sharpe = stats.get("sharpe", 0.0)
                    mean_r = stats["mean_pnl_pct"] / 100
                    std_r = stats["std_pnl_pct"] / 100

                    # 방법1: Classic Half-Kelly
                    if avg_loss > 0:
                        b = avg_win / avg_loss
                        classic_kelly = (win_rate * b - (1 - win_rate)) / b
                        half_kelly = classic_kelly / 2
                    else:
                        half_kelly = cfg.KELLY_FRACTION_DEFAULT

                    # 방법2: Sharpe-Kelly
                    variance_r = std_r ** 2
                    if variance_r > 0 and mean_r > 0:
                        sharpe_kelly = (mean_r / variance_r) / 2
                    else:
                        sharpe_kelly = half_kelly

                    kelly_f = min(half_kelly, sharpe_kelly)
                    logger.debug(
                        "Kelly(DB %d건): classic=%.2f%% sharpe=%.2f%% → %.2f%% "
                        "(승률%.0f%% Sharpe%.2f)",
                        n_db, half_kelly * 100, sharpe_kelly * 100, kelly_f * 100,
                        win_rate * 100, sharpe,
                    )
                    return max(0.0, min(cfg.KELLY_MAX_FRACTION, kelly_f))
            except Exception as _ke:
                logger.debug("DB Kelly 계산 실패 — in-memory fallback: %s", _ke)

        # ── In-memory fallback (봇 시작 초기 또는 DB 오류 시) ────────────
        closed = [
            p for p in self.positions
            if p.exit_price is not None and getattr(p, 'initial_qty', 0) > 0
        ]
        if len(closed) < cfg.KELLY_MIN_TRADES:
            return cfg.KELLY_FRACTION_DEFAULT

        wins = [p for p in closed if p.exit_price > p.buy_price]
        losses = [p for p in closed if p.exit_price <= p.buy_price]
        if not wins or not losses:
            return cfg.KELLY_FRACTION_DEFAULT

        win_rate = len(wins) / len(closed)
        avg_win_r = sum((p.exit_price - p.buy_price) / p.buy_price for p in wins) / len(wins)
        avg_loss_r = sum(abs(p.exit_price - p.buy_price) / p.buy_price for p in losses) / len(losses)
        if avg_loss_r == 0:
            return cfg.KELLY_MAX_FRACTION
        b = avg_win_r / avg_loss_r
        classic_kelly = (win_rate * b - (1 - win_rate)) / b
        half_kelly = classic_kelly / 2

        returns = [(p.exit_price - p.buy_price) / p.buy_price for p in closed]
        mean_r = sum(returns) / len(returns)
        variance_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
        sharpe_kelly = (mean_r / variance_r) / 2 if (variance_r > 0 and mean_r > 0) else half_kelly

        kelly_f = min(half_kelly, sharpe_kelly)
        logger.debug(
            "Kelly(메모리 %d건): classic=%.2f%% sharpe=%.2f%% → %.2f%%",
            len(closed), half_kelly * 100, sharpe_kelly * 100, kelly_f * 100,
        )
        return max(0.0, min(cfg.KELLY_MAX_FRACTION, kelly_f))

    # ── 리스크 게이트 ───────────────────────────────────────────────────────

    def _assess_buy_risk(
        self,
        candidate: dict,
        qty: int,
        current_price: int,
        rsi: float,
    ):
        ticker = candidate['ticker']
        portfolio = self._build_portfolio_state()
        history, avg_volume, avg_volume_krw, market_stats = self._load_daily_market_context(
            ticker,
            candidate.get('_bars'),
        )
        vi_status = self._load_vi_status(ticker)
        professional_factors = self._build_professional_factors(
            candidate,
            qty=qty,
            current_price=current_price,
            avg_volume_krw=avg_volume_krw,
            market_stats=market_stats,
        )

        request = TradeRequest(
            ticker=ticker,
            action="BUY",
            quantity=qty,
            price=float(current_price),
            sector=candidate.get('sector'),
            ai_signal="BUY",
            ai_confidence=max(0.0, min(100.0, 100.0 - rsi)),
            ai_risk_score=None,
        )
        # ── KOSPI 실시간 등락률 조회 (시장 붕괴 체크용) ──────────────────
        index_change_pct = None
        try:
            from pykrx import stock as _krx
            _today_str = datetime.now().strftime("%Y%m%d")
            _idx = _krx.get_index_ohlcv_by_date(_today_str, _today_str, "1001")
            if _idx is not None and not _idx.empty:
                _c = float(_idx["종가"].iloc[-1])
                _o = float(_idx["시가"].iloc[-1])
                if _o > 0:
                    index_change_pct = round((_c / _o - 1) * 100, 3)
        except Exception:
            pass  # KOSPI 조회 실패 시 None 유지 (market_crash check가 pass 처리)

        ctx = RiskContext(
            request=request,
            portfolio=portfolio,
            timestamp=_risk_timestamp(candidate),
            price_history=history,
            avg_daily_volume=avg_volume,
            avg_daily_volume_krw=avg_volume_krw,
            current_volume=None,
            prev_close=candidate.get('prev_close'),
            index_change_pct=index_change_pct,
            vi_status=vi_status,
            professional_factors=professional_factors,
        )
        return self.risk_engine.evaluate(ctx)

    def _portfolio_sizing_decision(self, candidate: dict, qty: int, current_price: int):
        try:
            from src.portfolio import size_candidate_position
            portfolio = self._build_portfolio_state()
            return size_candidate_position(
                candidate,
                portfolio,
                current_price=float(current_price),
                requested_qty=qty,
                max_single_position_pct=cfg.SIZING_MAX_SINGLE_POSITION_PCT,
                max_sector_pct=cfg.SIZING_MAX_SECTOR_PCT,
                max_order_cash_pct=cfg.SIZING_MAX_ORDER_CASH_PCT,
                max_order_volume_ratio=cfg.SIZING_MAX_ORDER_VOLUME_RATIO,
            )
        except Exception as e:
            logger.warning("[%s] 포트폴리오 사이징 실패 — 기존 수량 유지: %s", candidate.get("ticker"), e)
            from src.portfolio.sizing import SizingDecision
            return SizingDecision(
                ticker=candidate.get("ticker", ""),
                requested_qty=qty,
                recommended_qty=qty,
                target_position_pct=0.0,
                target_value_krw=qty * float(current_price or 0),
                max_position_value_krw=qty * float(current_price or 0),
                max_sector_value_krw=None,
                max_liquidity_value_krw=None,
                is_reduced=False,
                warnings=[str(e)[:120]],
            )

    def _execution_quality(self, candidate: dict, qty: int, current_price: int):
        try:
            from src.execution import estimate_execution_quality
            orderbook = self._latest_orderbook_for(candidate["ticker"])
            avg_volume_krw = (
                candidate.get("avg_daily_volume_krw")
                or candidate.get("trading_value")
                or _avg_value_from_bars(candidate.get("_bars"))
            )
            return estimate_execution_quality(
                current_price=float(current_price),
                quantity=qty,
                avg_daily_volume_krw=avg_volume_krw,
                orderbook=orderbook,
                volume_ratio=candidate.get("volume_ratio"),
            )
        except Exception as e:
            logger.warning("[%s] 체결품질 산출 실패 — 기본 통과: %s", candidate.get("ticker"), e)
            from src.execution.quality import ExecutionQuality
            return ExecutionQuality(
                score=70,
                grade="B",
                expected_slippage_pct=None,
                spread_pct=None,
                depth_ratio=None,
                order_value_ratio=None,
                action="OK",
                warnings=[str(e)[:120]],
            )

    def _build_professional_factors(
        self,
        candidate: dict,
        *,
        qty: int,
        current_price: int,
        avg_volume_krw: float | None,
        market_stats: dict | None = None,
    ) -> dict:
        """전문 투자자가 보는 추가 변수 묶음.

        외부 뉴스/공시/수급 API가 아직 없어도 동일 스키마로 기록한다.
        값이 들어오면 RiskEngine의 professional_factors 체크가 바로 사용한다.
        """
        ticker = candidate["ticker"]
        market_stats = market_stats or {}
        factors = {
            "gap_pct": candidate.get("gap_pct"),
            "volume_ratio": candidate.get("volume_ratio"),
            "atr": candidate.get("atr"),
            "avg_daily_volume_krw": avg_volume_krw,
            "foreign_net_buy_krw": candidate.get("foreign_net_buy_krw"),
            "institution_net_buy_krw": candidate.get("institution_net_buy_krw"),
            "relative_strength_20d": candidate.get("relative_strength_20d"),
            # screener 사전 계산값 (리스크 게이트 직접 활용)
            "position_52w": candidate.get("position_52w"),
            "screener_signal_score": candidate.get("screener_signal_score"),
            "data_quality": "PARTIAL",
        }
        event_risk = self._event_risk_for(ticker, candidate)
        factors["event_risk_level"] = event_risk["level"]
        factors["event_tags"] = event_risk["tags"]
        if event_risk.get("source"):
            factors["event_source"] = event_risk["source"]
            factors["event_summary"] = event_risk.get("summary")
        factors.update(self._market_analysis_factors())
        factors.update(self._news_digest_factors())
        factors.update({k: v for k, v in market_stats.items() if v is not None})

        atr = _safe_float(candidate.get("atr"))
        prev_close = _safe_float(candidate.get("prev_close"))
        open_price = _safe_float(candidate.get("open"))
        if atr and atr > 0 and prev_close and open_price:
            factors["gap_atr_ratio"] = round(abs(open_price - prev_close) / atr, 3)
        if open_price and open_price > 0:
            factors["intraday_reversal_pct"] = round((current_price - open_price) / open_price * 100, 3)

        orderbook = self._latest_orderbook_for(ticker)
        if orderbook:
            best_ask = orderbook.get("best_ask") or 0
            best_bid = orderbook.get("best_bid") or 0
            spread = orderbook.get("spread")
            midpoint = (best_ask + best_bid) / 2 if best_ask and best_bid else 0
            if midpoint > 0 and spread is not None:
                factors["orderbook_spread_pct"] = round(float(spread) / midpoint * 100, 4)

            bid_depth = sum(orderbook.get("bid_sizes") or [])
            ask_depth = sum(orderbook.get("ask_sizes") or [])
            same_side_depth = ask_depth if qty > 0 else bid_depth
            if same_side_depth:
                factors["orderbook_depth_ratio"] = round(float(same_side_depth) / max(qty, 1), 2)
            if bid_depth or ask_depth:
                factors["orderbook_imbalance"] = round((bid_depth - ask_depth) / max(bid_depth + ask_depth, 1), 4)
            factors["data_quality"] = "MARKET_AND_ORDERBOOK"

        self.events.append(
            "professional_factors",
            "trader._build_professional_factors",
            {"ticker": ticker, **factors},
            severity="INFO",
        )
        return factors

    def _market_analysis_factors(self) -> dict:
        """대시보드 시장환경 분석을 자동매매 리스크 변수로 변환."""
        try:
            from src.market.analysis import build_market_analysis
            analysis = build_market_analysis()
        except Exception as e:
            logger.warning("시장환경 분석 로드 실패: %s", e)
            return {"market_analysis_ok": False, "market_analysis_error": str(e)[:120]}

        overall = analysis.get("overall") or {}
        global_data = analysis.get("global") or {}
        korean = analysis.get("korean") or {}
        flow = korean.get("investor_flow") or {}

        factors = {
            "market_analysis_ok": True,
            "market_overall_key": overall.get("key"),
            "market_overall_label": overall.get("label"),
            "market_bull_count": overall.get("bull"),
            "market_bear_count": overall.get("bear"),
            "market_neutral_count": overall.get("neutral"),
            "vix": (global_data.get("vix") or {}).get("price"),
            "sp500_change_pct": (global_data.get("sp500") or {}).get("change_pct"),
            "nasdaq_change_pct": (global_data.get("nasdaq") or {}).get("change_pct"),
            "nikkei_change_pct": (global_data.get("nikkei") or {}).get("change_pct"),
            "usd_krw": (global_data.get("usd_krw") or {}).get("price"),
            "usd_krw_change_pct": (global_data.get("usd_krw") or {}).get("change_pct"),
            "wti_change_pct": (global_data.get("wti") or {}).get("change_pct"),
            "us10y": (global_data.get("us10y") or {}).get("price"),
            "us10y_change_pct": (global_data.get("us10y") or {}).get("change_pct"),
            "kospi_change_pct": (korean.get("kospi") or {}).get("change_pct"),
            "kosdaq_change_pct": (korean.get("kosdaq") or {}).get("change_pct"),
        }
        foreign_bn = flow.get("foreign_net_bn")
        institution_bn = flow.get("institution_net_bn")
        if foreign_bn is not None:
            factors["foreign_net_buy_krw"] = float(foreign_bn) * 1e8
            factors["foreign_net_buy_bn"] = foreign_bn
        if institution_bn is not None:
            factors["institution_net_buy_krw"] = float(institution_bn) * 1e8
            factors["institution_net_buy_bn"] = institution_bn

        signal_keys = []
        for signal in analysis.get("signals") or []:
            if signal.get("sentiment") == "bear":
                signal_keys.append(f"bear:{signal.get('key')}")
            elif signal.get("sentiment") == "bull":
                signal_keys.append(f"bull:{signal.get('key')}")
        factors["market_signal_keys"] = signal_keys
        return factors

    def _news_digest_factors(self) -> dict:
        """뉴스 브리핑을 리스크 변수로 변환한다.

        AI 요약 문장은 주문 판단에 직접 쓰지 않고, 재현 가능한 키워드 감성
        집계만 게이트에 전달한다.
        """
        try:
            from src.market.news_digest import build_news_digest
            digest = build_news_digest()
        except Exception as e:
            logger.warning("경제뉴스 브리핑 로드 실패: %s", e)
            return {"news_digest_ok": False, "news_digest_error": str(e)[:120]}

        return {
            "news_digest_ok": True,
            "news_total": digest.get("total"),
            "news_bull_count": digest.get("bull_count"),
            "news_bear_count": digest.get("bear_count"),
            "news_overall_sentiment": digest.get("overall_sentiment"),
            "news_ai_available": digest.get("ai_available"),
            "news_ai_model": digest.get("ai_model"),
            "news_ai_error": digest.get("ai_error"),
        }

    def _event_risk_for(self, ticker: str, candidate: dict) -> dict:
        direct_level = str(candidate.get("event_risk_level") or "").upper()
        direct_tags = list(candidate.get("event_tags") or [])
        if direct_level in {"LOW", "MEDIUM", "HIGH"}:
            return {"level": direct_level, "tags": direct_tags, "source": "candidate"}

        try:
            rows = self.events.latest(limit=200)
        except Exception:
            rows = []

        for row in rows:
            payload = row.get("payload", {})
            if str(payload.get("ticker", "")).upper() != ticker:
                continue
            event_type = row.get("event_type", "")
            if event_type not in {"disclosure_event", "news_event", "earnings_event", "corporate_action"}:
                continue
            level, tags = _classify_event_payload(payload)
            return {
                "level": level,
                "tags": sorted(set(direct_tags + tags)),
                "source": event_type,
                "summary": payload.get("title") or payload.get("summary") or payload.get("event"),
            }

        return {"level": "UNKNOWN", "tags": direct_tags, "source": ""}

    def _latest_orderbook_for(self, ticker: str) -> dict | None:
        try:
            rows = self.events.latest(limit=5, event_type="realtime_orderbook")
        except Exception:
            return None
        for row in rows:
            payload = row.get("payload", {})
            if payload.get("ticker") == ticker:
                return payload.get("orderbook") or {}
        return None

    def _load_vi_status(self, ticker: str) -> dict | None:
        if not hasattr(self.client, 'get_vi_status'):
            return None
        try:
            return self.client.get_vi_status(ticker)
        except Exception as e:
            logger.warning("[%s] VI 현황 조회 실패: %s", ticker, e)
            return None

    def _build_portfolio_state(self) -> PortfolioState:
        try:
            balance = self.client.get_balance()
        except Exception as e:
            logger.warning("잔고 기반 리스크 상태 생성 실패: %s", e)
            balance = None

        today_pnl = self._today_pnl_krw()
        return self.portfolio.build_state(
            balance=balance,
            open_positions=self.positions,
            fallback_total_value=float(cfg.ORDER_AMOUNT * max(cfg.MAX_POSITIONS, 1)),
            today_pnl_krw=today_pnl,
            consecutive_losses=self._consecutive_losses(),
        )

    def _load_daily_market_context(self, ticker: str, bars=None):
        if bars is None or getattr(bars, "empty", True) or len(bars) < 60:
            bars = _fetch_ohlcv_pykrx(ticker, days=370)
        if bars.empty:
            return None, None, None, {}

        closes = [float(v) for v in bars['close'].tail(252).tolist() if float(v) > 0]
        recent = bars.tail(20)
        avg_volume = (
            float(recent['volume'].mean())
            if 'volume' in recent and not recent.empty
            else None
        )
        avg_volume_krw = None
        if avg_volume is not None and 'close' in recent and not recent.empty:
            avg_volume_krw = float((recent['volume'] * recent['close']).mean())

        stats = self._daily_market_stats(bars)
        return closes, avg_volume, avg_volume_krw, stats

    def _daily_market_stats(self, bars) -> dict:
        if bars.empty or 'close' not in bars:
            return {}
        closes = [float(v) for v in bars['close'].tolist() if float(v) > 0]
        if not closes:
            return {}
        current = closes[-1]
        stats = {}
        if len(closes) >= 21 and closes[-21] > 0:
            stats["momentum_20d_pct"] = round((current / closes[-21] - 1) * 100, 3)
        if len(closes) >= 61 and closes[-61] > 0:
            stats["momentum_60d_pct"] = round((current / closes[-61] - 1) * 100, 3)
        window = bars.tail(min(len(bars), 252))
        if {'high', 'low'}.issubset(window.columns):
            high_52w = float(window['high'].max())
            low_52w = float(window['low'].min())
            stats["high_52w"] = round(high_52w, 3)
            stats["low_52w"] = round(low_52w, 3)
            if high_52w > low_52w:
                stats["position_52w"] = round((current - low_52w) / (high_52w - low_52w), 4)
        if 'volume' in bars:
            vol20 = float(bars['volume'].tail(20).mean())
            vol60 = float(bars['volume'].tail(60).mean()) if len(bars) >= 60 else None
            stats["avg_volume_20d"] = round(vol20, 3)
            if vol60 and vol60 > 0:
                stats["volume_trend_20v60"] = round(vol20 / vol60, 4)
        return stats

    def _today_pnl_krw(self) -> float:
        """오늘 실현 손익 — DB 기반 (봇 재시작 시에도 정확)."""
        # DB가 있으면 DB 기준 (재시작에도 유지)
        if db is not None:
            try:
                db_pnl = db.today_pnl()
                if db_pnl != 0.0:
                    return db_pnl
            except Exception:
                pass
        # DB 실패 시 in-memory fallback
        today = datetime.now().date()
        return float(sum(
            p.pnl_amount(p.exit_price)
            for p in self.positions
            if p.exit_price and p.exit_time and p.exit_time.date() == today
        ))

    def _consecutive_losses(self) -> int:
        closed = sorted(
            [p for p in self.positions if p.exit_time and p.exit_price],
            key=lambda p: p.exit_time,
            reverse=True,
        )
        losses = 0
        for pos in closed:
            if pos.exit_price < pos.buy_price:
                losses += 1
            else:
                break
        return losses


def _safe_float(value) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _avg_value_from_bars(bars) -> float | None:
    try:
        if bars is None or getattr(bars, "empty", True):
            return None
        recent = bars.tail(20)
        if recent.empty or "volume" not in recent or "close" not in recent:
            return None
        return float((recent["volume"] * recent["close"]).mean())
    except Exception:
        return None


def _risk_timestamp(candidate: dict) -> datetime:
    value = candidate.get("risk_timestamp")
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return datetime.now()
    return datetime.now()


def _classify_event_payload(payload: dict) -> tuple[str, list[str]]:
    text = " ".join(
        str(payload.get(key, ""))
        for key in ("title", "summary", "event", "reason", "body")
    ).lower()
    existing_tags = [str(tag).lower() for tag in payload.get("tags", []) or []]
    haystack = " ".join([text, *existing_tags])

    high_map = {
        "earnings_shock": ("어닝쇼크", "실적충격", "적자전환", "손상차손", "감사의견", "횡령", "배임"),
        "financing_stress": ("유상증자", "cb발행", "bw발행", "전환사채", "자금조달"),
        "regulatory": ("거래정지", "상장폐지", "관리종목", "불성실공시", "압수수색"),
        "major_accident": ("화재", "사고", "리콜", "품질문제", "생산중단"),
    }
    medium_map = {
        "earnings_event": ("실적발표", "잠정실적", "컨센서스", "가이던스"),
        "corporate_action": ("배당락", "권리락", "분할", "합병", "분할합병"),
        "supply_contract": ("계약해지", "수주", "공급계약"),
    }

    tags: list[str] = []
    for tag, keywords in high_map.items():
        if tag in existing_tags or any(keyword.lower() in haystack for keyword in keywords):
            tags.append(tag)
    if tags:
        return "HIGH", tags

    for tag, keywords in medium_map.items():
        if tag in existing_tags or any(keyword.lower() in haystack for keyword in keywords):
            tags.append(tag)
    if tags:
        return "MEDIUM", tags

    return "LOW", existing_tags
