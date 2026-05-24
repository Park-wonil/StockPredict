"""
실시간 성과 피드백 기반 포지션 사이즈 조정.

실무 퀀트 운용사가 쓰는 세 가지 스케일러를 통합한다:

  1. 성과 스케일러 (Performance Scalar)
     최근 N건 실거래 기반 승률·Sharpe를 측정해 좋으면 사이즈업, 나쁘면 다운.
     "백테스트에서 잘 나오면 금액 올린다"는 개념의 실시간 버전.

  2. 변동성 타겟팅 스케일러 (Vol-Target Scalar)
     포트폴리오 실현 변동성을 목표 변동성으로 나눠 역비례 스케일링.
     시장이 조용하면 더 크게, 출렁이면 자동으로 줄인다.

  3. 드로우다운 비례 축소 (Drawdown Scalar)
     고점 대비 손실 구간을 선형으로 축소 (-2%부터 시작해 -10%에서 최소).
     기존의 이진 WARN/BLOCK을 보완하는 연속 스케일러.

세 스케일러를 곱해 최종 `sizing_mult`를 반환.
각각의 범위: 성과 0.5~1.5 / 변동성 0.4~1.5 / 드로우다운 0.25~1.0
최종 범위: 0.25~1.5 (실전 사용 기준)
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

# ── 상수 ─────────────────────────────────────────────────────────────────────

PERF_LOOKBACK = 30          # 성과 평가 최근 거래 수
PERF_MIN_TRADES = 10        # 최소 유효 거래 수 (미달 시 중립)
VOL_TARGET_PCT = 15.0       # 목표 연환산 변동성 (%)
VOL_LOOKBACK = 20           # 변동성 계산 최근 거래 수
DD_START_PCT = 2.0          # 드로우다운 축소 시작 기준 (%)
DD_MIN_PCT = 10.0           # 드로우다운 최소 사이즈 기준 (%)
DD_MIN_SCALAR = 0.25        # 드로우다운 최대 축소 비율


@dataclass
class SizingDecision:
    """성과 피드백 사이징 결과."""
    perf_scalar: float       # 성과 기반 스케일러
    vol_scalar: float        # 변동성 타겟팅 스케일러
    dd_scalar: float         # 드로우다운 스케일러
    today_pnl_scalar: float  # 오늘 수익 보호 스케일러
    final_mult: float        # 최종 곱 (위 넷의 곱, 클램핑 후)

    # 진단 정보
    win_rate: float | None = None
    sharpe: float | None = None
    realized_vol_pct: float | None = None
    drawdown_pct: float | None = None
    recent_trades: int = 0
    today_pnl_pct: float = 0.0
    note: str = ''

    def log_summary(self, logger_fn=None):
        fn = logger_fn or logger.info
        fn(
            "성과사이징 | 최종=×%.2f | 성과×%.2f(승률%.0f%% Sharpe%.2f) | "
            "변동성×%.2f(실현%.1f%%→목표%d%%) | DD×%.2f(%.1f%%) | 오늘×%.2f(%.1f%%)",
            self.final_mult,
            self.perf_scalar, (self.win_rate or 0) * 100, self.sharpe or 0,
            self.vol_scalar, self.realized_vol_pct or 0, VOL_TARGET_PCT,
            self.dd_scalar, self.drawdown_pct or 0,
            self.today_pnl_scalar, self.today_pnl_pct,
        )


# ── 1. 성과 스케일러 ──────────────────────────────────────────────────────────

def _performance_scalar(closed_positions: list) -> tuple[float, float, float, int]:
    """
    최근 PERF_LOOKBACK 거래 기반 성과 스케일러.

    승률·Sharpe를 기반으로 0.5~1.5 범위 반환.
    Returns: (scalar, win_rate, sharpe, trade_count)
    """
    recent = sorted(
        [p for p in closed_positions if p.exit_price and p.exit_time],
        key=lambda p: p.exit_time,
        reverse=True,
    )[:PERF_LOOKBACK]

    n = len(recent)
    if n < PERF_MIN_TRADES:
        return 1.0, None, None, n

    returns = [(p.exit_price - p.buy_price) / p.buy_price for p in recent]
    wins = [r for r in returns if r > 0]
    win_rate = len(wins) / n

    mean_r = sum(returns) / n
    var_r = sum((r - mean_r) ** 2 for r in returns) / n
    std_r = math.sqrt(var_r) if var_r > 0 else 0.0

    # 연환산 Sharpe (무위험률 무시, 종목 수익률 기반)
    sharpe = (mean_r / std_r * math.sqrt(252)) if std_r > 0 else 0.0

    # 성과 테이블 (승률 × Sharpe 조합)
    if win_rate >= 0.60 and sharpe >= 1.5:
        scalar = 1.50   # 최상 성과 → 사이즈 50% 증가
    elif win_rate >= 0.55 and sharpe >= 1.0:
        scalar = 1.25   # 양호 → 25% 증가
    elif win_rate >= 0.50 and sharpe >= 0.5:
        scalar = 1.00   # 보통 → 유지
    elif win_rate >= 0.45 or sharpe >= 0.0:
        scalar = 0.75   # 부진 → 25% 감소
    else:
        scalar = 0.50   # 부진 → 50% 감소

    return scalar, win_rate, sharpe, n


# ── 2. 변동성 타겟팅 스케일러 ─────────────────────────────────────────────────

def _vol_target_scalar(closed_positions: list) -> tuple[float, float | None]:
    """
    포트폴리오 실현 변동성 → 목표 변동성으로 정규화.

    실현 변동성이 높으면 스케일러 < 1 (포지션 축소).
    실현 변동성이 낮으면 스케일러 > 1 (포지션 확대).
    Returns: (scalar, realized_vol_pct)
    """
    recent = sorted(
        [p for p in closed_positions if p.exit_price and p.exit_time],
        key=lambda p: p.exit_time,
        reverse=True,
    )[:VOL_LOOKBACK]

    if len(recent) < 5:
        return 1.0, None

    returns = [(p.exit_price - p.buy_price) / p.buy_price for p in recent]
    mean_r = sum(returns) / len(returns)
    var_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
    if var_r <= 0:
        return 1.0, None

    # 연환산 변동성 (%)
    realized_vol_pct = math.sqrt(var_r * 252) * 100
    if realized_vol_pct < 1.0:
        return 1.0, realized_vol_pct

    raw_scalar = VOL_TARGET_PCT / realized_vol_pct
    scalar = max(0.4, min(1.5, raw_scalar))  # 40% ~ 150% 클램핑

    return scalar, realized_vol_pct


# ── 3. 드로우다운 비례 축소 스케일러 ─────────────────────────────────────────

def _drawdown_scalar(
    portfolio_value: float,
    peak_value: float | None,
) -> tuple[float, float]:
    """
    고점 대비 현재 손실 비율에 비례해 선형으로 포지션 축소.

    DD_START_PCT(2%) 도달 시 축소 시작,
    DD_MIN_PCT(10%)에서 DD_MIN_SCALAR(25%)로 수렴.
    Returns: (scalar, drawdown_pct)
    """
    if peak_value is None or peak_value <= 0 or portfolio_value <= 0:
        return 1.0, 0.0

    drawdown_pct = max(0.0, (peak_value - portfolio_value) / peak_value * 100)

    if drawdown_pct < DD_START_PCT:
        return 1.0, drawdown_pct

    # 선형 보간: DD_START_PCT → 1.0, DD_MIN_PCT → DD_MIN_SCALAR
    ratio = min(1.0, (drawdown_pct - DD_START_PCT) / (DD_MIN_PCT - DD_START_PCT))
    scalar = 1.0 - ratio * (1.0 - DD_MIN_SCALAR)
    return max(DD_MIN_SCALAR, scalar), drawdown_pct


# ── 4. 오늘 수익 보호 스케일러 ───────────────────────────────────────────────

def _today_pnl_scalar(
    today_pnl_pct: float,
    daily_loss_limit_pct: float = 2.0,
) -> float:
    """
    오늘 손익 기반 스케일러.

    이미 크게 벌었으면 보호적으로 → 스케일러 < 1
    손실 한도에 근접하면 방어적으로 → 스케일러 < 1
    """
    if today_pnl_pct >= 2.0:
        # 오늘 +2% 이상 벌었음 → 70% 사이즈로 보호
        return 0.70
    if today_pnl_pct >= 1.0:
        # 오늘 +1% ~ +2% → 85%
        return 0.85
    if today_pnl_pct <= -daily_loss_limit_pct * 0.8:
        # 손실 한도의 80% 도달 → 50% (리스크 엔진이 BLOCK 전 완충)
        return 0.50
    if today_pnl_pct <= -daily_loss_limit_pct * 0.5:
        # 손실 한도의 50% 도달 → 70%
        return 0.70
    # 정상 구간
    return 1.0


# ── 공개 API ─────────────────────────────────────────────────────────────────

def compute_sizing_decision(
    closed_positions: list,
    portfolio_value: float,
    peak_portfolio_value: float | None = None,
    today_pnl_pct: float = 0.0,
    daily_loss_limit_pct: float = 2.0,
) -> SizingDecision:
    """
    네 가지 스케일러를 통합해 최종 사이징 배수를 반환한다.

    Args:
        closed_positions:     청산된 Position 리스트 (최신순).
        portfolio_value:      현재 포트폴리오 평가금액.
        peak_portfolio_value: 최고점 포트폴리오 금액 (드로우다운 기준).
        today_pnl_pct:        오늘 손익 비율 (%).
        daily_loss_limit_pct: 일일 손실 한도 (%).

    Returns:
        SizingDecision — 최종 배수 및 진단 정보.
    """
    perf_s, win_rate, sharpe, n_trades = _performance_scalar(closed_positions)
    vol_s, realized_vol = _vol_target_scalar(closed_positions)
    dd_s, dd_pct = _drawdown_scalar(portfolio_value, peak_portfolio_value)
    pnl_s = _today_pnl_scalar(today_pnl_pct, daily_loss_limit_pct)

    raw = perf_s * vol_s * dd_s * pnl_s
    final = max(0.25, min(1.5, raw))  # 전체 클램핑: 25% ~ 150%

    note_parts = []
    if perf_s != 1.0:
        direction = "상향" if perf_s > 1 else "하향"
        note_parts.append(f"성과{direction}×{perf_s:.2f}")
    if vol_s < 0.9 or vol_s > 1.1:
        note_parts.append(f"변동성조정×{vol_s:.2f}")
    if dd_s < 1.0:
        note_parts.append(f"DD보정×{dd_s:.2f}({dd_pct:.1f}%)")
    if pnl_s != 1.0:
        note_parts.append(f"일중손익보호×{pnl_s:.2f}({today_pnl_pct:+.1f}%)")

    return SizingDecision(
        perf_scalar=perf_s,
        vol_scalar=vol_s,
        dd_scalar=dd_s,
        today_pnl_scalar=pnl_s,
        final_mult=final,
        win_rate=win_rate,
        sharpe=sharpe,
        realized_vol_pct=realized_vol,
        drawdown_pct=dd_pct,
        recent_trades=n_trades,
        today_pnl_pct=today_pnl_pct,
        note=" | ".join(note_parts) if note_parts else "정상범위",
    )
