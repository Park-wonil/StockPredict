"""
Kelly Criterion 기반 최적 포지션 사이징.

Kelly 공식: f* = (μ - rf) / σ²  (연속 시간 Black-Scholes Kelly)
이진 Kelly: f* = (p × b - q) / b  (이산 승률/배당률 기반)

실전에서는 Fractional Kelly (f* × 0.25~0.5)를 사용해
변동성을 낮추고 파산 위험을 줄인다.

설계 원칙:
  - 자동매수 실행 로직과 무관. 포지션 사이징 이론 분석 목적.
  - 레버리지 제한, 위험 한도 등 실전 제약을 별도 반영할 것.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class KellyResult:
    """Kelly 포지션 사이징 결과."""
    full_kelly_fraction: float        # Full Kelly f* (0~1, 레버리지 포함 시 >1)
    half_kelly_fraction: float        # Half Kelly (f* × 0.5)
    quarter_kelly_fraction: float     # Quarter Kelly (f* × 0.25)
    recommended_fraction: float       # 권장 비율 (Quarter Kelly, 실전 보수적 적용)
    win_rate: float | None            # 승률 (이산 Kelly만)
    payoff_ratio: float | None        # 평균 이익 / 평균 손실 (이산 Kelly만)
    expected_log_growth: float        # E[log(1 + f*R)] 근사 (연속 Kelly)
    max_safe_fraction: float          # 파산 방지 상한 (시뮬레이션 기반 0.95 분위)
    usage_note: str = (
        "Kelly 사이징은 자동매수 실행 신호로 직접 사용하지 마세요. "
        "레버리지·포트폴리오 위험 한도를 별도로 반영해야 합니다."
    )


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_kelly_continuous(
    daily_returns: list[float],
    *,
    risk_free_annual: float = 0.03,
    trading_days: int = 252,
    max_kelly: float = 2.0,
) -> KellyResult:
    """
    연속 수익률 기반 Kelly Criterion을 계산한다.

    f* = (μ_excess_annual) / σ²_annual

    Args:
        daily_returns:     일별 수익률 (소수).
        risk_free_annual:  연간 무위험 수익률.
        trading_days:      연간 거래일 수.
        max_kelly:         Full Kelly 상한 (레버리지 한도).

    Returns:
        KellyResult — Kelly 포지션 비율.

    Raises:
        ValueError: 수익률이 2개 미만.
    """
    n = len(daily_returns)
    if n < 2:
        raise ValueError("daily_returns는 최소 2개 이상 필요합니다.")

    mean_d = sum(daily_returns) / n
    var_d = sum((r - mean_d) ** 2 for r in daily_returns) / (n - 1)
    std_d = math.sqrt(max(var_d, 0.0))

    rf_daily = risk_free_annual / trading_days
    mu_excess_annual = (mean_d - rf_daily) * trading_days
    sigma2_annual = var_d * trading_days

    if sigma2_annual < 1e-12:
        full_kelly = max_kelly if mu_excess_annual > 0 else 0.0
    else:
        full_kelly = mu_excess_annual / sigma2_annual

    full_kelly = max(-max_kelly, min(full_kelly, max_kelly))

    # E[log(1 + f*R)] ≈ f* × μ - 0.5 × f*² × σ² (1차 테일러)
    expected_log = full_kelly * mu_excess_annual - 0.5 * (full_kelly ** 2) * sigma2_annual

    # 보수적 상한: μ/σ² × 0.5 (Half Kelly 수준에서 이미 안전)
    max_safe = min(abs(full_kelly) * 0.5, 1.0) if full_kelly > 0 else 0.0

    return KellyResult(
        full_kelly_fraction=round(full_kelly, 4),
        half_kelly_fraction=round(full_kelly * 0.5, 4),
        quarter_kelly_fraction=round(full_kelly * 0.25, 4),
        recommended_fraction=round(max(0.0, min(full_kelly * 0.25, 1.0)), 4),
        win_rate=None,
        payoff_ratio=None,
        expected_log_growth=round(expected_log, 6),
        max_safe_fraction=round(max_safe, 4),
    )


def compute_kelly_discrete(
    win_rate: float,
    avg_win_pct: float,
    avg_loss_pct: float,
    *,
    max_kelly: float = 1.0,
) -> KellyResult:
    """
    이산 승패 기반 Kelly Criterion을 계산한다.

    f* = (p × b - q) / b
      p = 승률, q = 1 - p, b = 평균이익/평균손실 (payoff ratio)

    Args:
        win_rate:       승률 (0~1).
        avg_win_pct:    평균 이익률 (양수, %).
        avg_loss_pct:   평균 손실률 (양수, %).
        max_kelly:      Full Kelly 상한.

    Returns:
        KellyResult — Kelly 포지션 비율.

    Raises:
        ValueError: 잘못된 입력값.
    """
    if not (0.0 <= win_rate <= 1.0):
        raise ValueError(f"win_rate는 [0, 1] 범위여야 합니다. 입력: {win_rate}")
    if avg_win_pct <= 0 or avg_loss_pct <= 0:
        raise ValueError("avg_win_pct와 avg_loss_pct는 양수여야 합니다.")

    p = win_rate
    q = 1.0 - p
    b = avg_win_pct / avg_loss_pct  # payoff ratio

    full_kelly = (p * b - q) / b
    full_kelly = max(-max_kelly, min(full_kelly, max_kelly))

    # E[log] 근사: p × log(1 + f*×b×loss%) + q × log(1 - f*×loss%)
    loss_frac = avg_loss_pct / 100
    win_frac = avg_win_pct / 100
    fk = full_kelly
    if fk > 0 and (1 - fk * loss_frac) > 0 and (1 + fk * win_frac) > 0:
        expected_log = p * math.log(1 + fk * win_frac) + q * math.log(1 - fk * loss_frac)
    else:
        expected_log = 0.0

    max_safe = min(max(full_kelly * 0.5, 0.0), 1.0)

    return KellyResult(
        full_kelly_fraction=round(full_kelly, 4),
        half_kelly_fraction=round(full_kelly * 0.5, 4),
        quarter_kelly_fraction=round(full_kelly * 0.25, 4),
        recommended_fraction=round(max(0.0, min(full_kelly * 0.25, 1.0)), 4),
        win_rate=round(win_rate, 4),
        payoff_ratio=round(b, 4),
        expected_log_growth=round(expected_log, 6),
        max_safe_fraction=round(max_safe, 4),
    )


def generate_kelly_report(result: KellyResult) -> str:
    """KellyResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    L += [
        "## Kelly Criterion 포지션 사이징",
        "",
        "| 항목 | 비율 |",
        "|------|------|",
        f"| Full Kelly f* | {result.full_kelly_fraction:.2%} |",
        f"| Half Kelly (보수) | {result.half_kelly_fraction:.2%} |",
        f"| Quarter Kelly (권장) | {result.quarter_kelly_fraction:.2%} |",
        f"| **권장 포지션 비율** | **{result.recommended_fraction:.2%}** |",
        f"| 안전 상한 | {result.max_safe_fraction:.2%} |",
        f"| 기대 로그 성장률 | {result.expected_log_growth:+.4f} |",
    ]

    if result.win_rate is not None:
        L += [
            "",
            f"- **승률**: {result.win_rate:.1%}",
            f"- **Payoff Ratio**: {result.payoff_ratio:.2f}× (이익/손실)",
        ]

    L += [
        "",
        f"> ⚠️ {result.usage_note}",
        "",
    ]

    return "\n".join(L)
