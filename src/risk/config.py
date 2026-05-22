"""
리스크 파라미터 설정.

모든 한도값은 여기서만 관리한다.
운용 중 파라미터 변경 → 이 파일만 수정.
"""
from dataclasses import dataclass, field
from pathlib import Path
import os

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class RiskConfig:
    # ── 1. 일일 최대손실 제한 ─────────────────────────────────────────────
    max_daily_loss_pct: float = float(os.getenv("RISK_MAX_DAILY_LOSS_PCT", "2.0"))
    # 포트폴리오 대비 2% 손실 시 당일 모든 신규 매수 차단

    # ── 2. 연속 손실 차단 ─────────────────────────────────────────────────
    max_consecutive_losses: int = int(os.getenv("RISK_MAX_CONSECUTIVE_LOSSES", "3"))
    # 3회 연속 손실 → 매수 차단 (쿨다운 필요)

    # ── 3. Volatility Spike 감지 ──────────────────────────────────────────
    volatility_spike_multiplier: float = float(os.getenv("RISK_VOL_SPIKE_MULT", "2.5"))
    # 당일 변동성이 20일 평균의 2.5배 초과 시 WARN
    volatility_spike_block_multiplier: float = float(os.getenv("RISK_VOL_SPIKE_BLOCK", "4.0"))
    # 4배 초과 시 BLOCK

    # ── 4. 시장 붕괴 감지 ─────────────────────────────────────────────────
    market_crash_warn_pct: float = float(os.getenv("RISK_CRASH_WARN_PCT", "2.5"))
    # KOSPI 당일 -2.5% 이하 → WARN
    market_crash_block_pct: float = float(os.getenv("RISK_CRASH_BLOCK_PCT", "4.0"))
    # KOSPI 당일 -4.0% 이하 → BLOCK (Circuit Breaker 근접)
    portfolio_drawdown_warn_pct: float = float(os.getenv("RISK_DD_WARN_PCT", "5.0"))
    # 포트폴리오 최고점 대비 -5% → WARN
    portfolio_drawdown_block_pct: float = float(os.getenv("RISK_DD_BLOCK_PCT", "10.0"))
    # 최고점 대비 -10% → BLOCK

    # ── 5. 섹터 Exposure 제한 ─────────────────────────────────────────────
    max_sector_exposure_pct: float = float(os.getenv("RISK_MAX_SECTOR_PCT", "20.0"))
    # 단일 섹터 최대 포트폴리오 비중 20%

    # ── 6. 단일 종목 비중 제한 ────────────────────────────────────────────
    max_single_position_pct: float = float(os.getenv("RISK_MAX_POSITION_PCT", "5.0"))
    # 단일 종목 최대 포트폴리오 비중 5%
    max_single_position_warn_pct: float = float(os.getenv("RISK_WARN_POSITION_PCT", "3.0"))
    # 3% 초과 시 WARN

    # ── 7. 장초반/장마감 변동성 회피 ─────────────────────────────────────
    market_open_hour: int = 9
    market_open_minute: int = 0
    market_close_hour: int = 15
    market_close_minute: int = 30
    open_avoid_minutes: int = int(os.getenv("RISK_OPEN_AVOID_MIN", "30"))
    # 장 시작 후 30분 회피 (09:00-09:30)
    close_avoid_minutes: int = int(os.getenv("RISK_CLOSE_AVOID_MIN", "15"))
    # 장 마감 15분 전 회피 (15:15-15:30)

    # ── 8. 유동성 부족 차단 ───────────────────────────────────────────────
    max_order_volume_ratio: float = float(os.getenv("RISK_MAX_VOL_RATIO", "0.05"))
    # 주문량이 20일 평균 거래량의 5% 초과 시 BLOCK (시장 충격)
    warn_order_volume_ratio: float = float(os.getenv("RISK_WARN_VOL_RATIO", "0.02"))
    # 2% 초과 시 WARN
    min_avg_daily_volume: int = int(os.getenv("RISK_MIN_AVG_VOLUME", "50000"))
    # 20일 평균 거래량 5만주 미만 → 유동성 부족 BLOCK

    # ── 9. 거래정지/VI 감지 ───────────────────────────────────────────────
    vi_price_change_warn_pct: float = float(os.getenv("RISK_VI_WARN_PCT", "8.0"))
    # 전일 종가 대비 ±8% → VI 의심 WARN
    vi_price_change_block_pct: float = float(os.getenv("RISK_VI_BLOCK_PCT", "15.0"))
    # ±15% → BLOCK

    # ── 10. Emergency Stop ────────────────────────────────────────────────
    emergency_stop_file: Path = field(
        default_factory=lambda: Path(
            os.getenv("RISK_EMERGENCY_FILE", ".EMERGENCY_STOP")
        )
    )
    # 이 파일이 존재하면 모든 매매 즉시 차단
    emergency_drawdown_pct: float = float(os.getenv("RISK_EMERGENCY_DD_PCT", "15.0"))
    # 포트폴리오 -15% → 자동 Emergency Stop 발동

    # ── VaR 계산 설정 ─────────────────────────────────────────────────────
    var_confidence: float = 0.95   # 95% VaR
    var_lookback_days: int = 252   # 252거래일 히스토리 사용

    # ── 슬리피지 추정 ─────────────────────────────────────────────────────
    base_slippage_pct: float = 0.05   # 기본 슬리피지 0.05%
    max_slippage_warn_pct: float = 0.3  # 슬리피지 0.3% 초과 시 WARN

    # ── 전문 투자자 변수 게이트 ───────────────────────────────────────────
    max_orderbook_spread_warn_pct: float = float(os.getenv("RISK_SPREAD_WARN_PCT", "0.30"))
    max_orderbook_spread_block_pct: float = float(os.getenv("RISK_SPREAD_BLOCK_PCT", "0.80"))
    min_orderbook_depth_ratio: float = float(os.getenv("RISK_MIN_DEPTH_RATIO", "3.0"))
    min_volume_ratio_for_gapdown: float = float(os.getenv("RISK_MIN_GAP_VOLUME_RATIO", "1.2"))
    gap_atr_warn_ratio: float = float(os.getenv("RISK_GAP_ATR_WARN", "1.5"))
    gap_atr_block_ratio: float = float(os.getenv("RISK_GAP_ATR_BLOCK", "3.0"))
    low_52w_position_warn: float = float(os.getenv("RISK_52W_POS_WARN", "0.15"))
    intraday_followthrough_warn_pct: float = float(os.getenv("RISK_INTRADAY_FOLLOW_WARN_PCT", "-1.0"))
    block_strong_bear_market: bool = os.getenv("RISK_BLOCK_STRONG_BEAR_MARKET", "true").lower() == "true"
    warn_bear_market: bool = os.getenv("RISK_WARN_BEAR_MARKET", "true").lower() == "true"
    vix_warn_level: float = float(os.getenv("RISK_VIX_WARN", "25.0"))
    vix_block_level: float = float(os.getenv("RISK_VIX_BLOCK", "35.0"))
    usd_krw_warn_level: float = float(os.getenv("RISK_USD_KRW_WARN", "1370"))
    usd_krw_block_level: float = float(os.getenv("RISK_USD_KRW_BLOCK", "1450"))
    block_high_event_risk: bool = os.getenv("RISK_BLOCK_HIGH_EVENT", "true").lower() == "true"
    require_event_clearance: bool = os.getenv("RISK_REQUIRE_EVENT_CLEARANCE", "false").lower() == "true"
    news_bear_warn_ratio: float = float(os.getenv("RISK_NEWS_BEAR_WARN_RATIO", "0.50"))
    news_bear_block_ratio: float = float(os.getenv("RISK_NEWS_BEAR_BLOCK_RATIO", "0.70"))
    min_news_count_for_gate: int = int(os.getenv("RISK_MIN_NEWS_COUNT_FOR_GATE", "5"))
    block_bear_news: bool = os.getenv("RISK_BLOCK_BEAR_NEWS", "false").lower() == "true"


# 전역 싱글톤
risk_config = RiskConfig()
