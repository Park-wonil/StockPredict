"""
팩터 IC 감쇠(Decay) 분석 — 신호 유효 기간 추정.

팩터 알파(IC)가 얼마나 빨리 소멸하는지를 보유 기간별 IC 측정으로 정량화한다.
반감기가 짧을수록 빠른 거래 회전이 필요하고, 길수록 포지션 유지 기간을 늘릴 수 있다.

설계 원칙:
  - 자동매수 실행 로직과 무관. 전략 개선 참고용으로만 사용.
  - 미래 데이터 누수 주의: horizon_returns 는 entry_date + horizon_days 이후 확정된 값이어야 함.
  - 소표본(<10건): 결과 산출하되 insufficient_data 로 분류.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from src.backtest.factor_attribution import _pearson


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class ICDecayPoint:
    """단일 보유 기간의 IC."""
    horizon_days: int
    ic: float
    sample_size: int


@dataclass
class RollingICPoint:
    """롤링 윈도우 IC."""
    period_start: date
    period_end: date
    ic: float
    sample_size: int


@dataclass
class ICDecayResult:
    """팩터 IC 감쇠 전체 결과."""
    factor_name: str
    ic_by_horizon: list[ICDecayPoint]  # 보유 기간별 IC
    ic_half_life_days: float | None    # IC 반감기 (지수 감쇠 추정, 일)
    information_ratio: float | None    # IR = mean(IC) / std(IC) 롤링 기반
    rolling_ic: list[RollingICPoint]   # 롤링 IC 시계열
    peak_horizon_days: int | None      # |IC| 최대 보유 기간
    decay_type: str                    # "fast_decay" | "moderate_decay" | "slow_decay" | "no_decay" | "insufficient_data"
    usage_note: str = (
        "IC 감쇠 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "보유 기간 및 리밸런싱 주기 설정 참고용으로만 사용하세요."
    )


# ── 내부 수학 유틸 ────────────────────────────────────────────────────────────

def _exponential_half_life(horizons: list[int], ics: list[float]) -> float | None:
    """
    IC 지수 감쇠 반감기 추정.

    IC(t) ≈ IC₀ × exp(−λ × t) → log|IC(t)| = log|IC₀| − λt
    OLS로 slope를 추정하고, 반감기 = ln(2) / λ.
    IC가 단조 감소하지 않으면 None.
    """
    if len(horizons) < 2:
        return None
    abs_ics = [abs(ic) for ic in ics]
    if max(abs_ics, default=0) < 1e-9:
        return None
    try:
        xs = list(horizons)
        ys = [math.log(max(v, 1e-12)) for v in abs_ics]
        n = len(xs)
        mx = sum(xs) / n
        my = sum(ys) / n
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        var_x = sum((x - mx) ** 2 for x in xs)
        if var_x < 1e-12:
            return None
        slope = cov / var_x   # 음수여야 감쇠
        if slope >= 0:
            return None
        lam = -slope
        return round(math.log(2) / lam, 1)
    except Exception:
        return None


def _classify_decay(
    ic_by_horizon: list[ICDecayPoint],
    half_life: float | None,
) -> str:
    if not ic_by_horizon or len(ic_by_horizon) < 2:
        return "insufficient_data"
    if half_life is None:
        # IC가 단조 감소하지 않음 → no_decay or insufficient
        first_abs = abs(ic_by_horizon[0].ic)
        last_abs = abs(ic_by_horizon[-1].ic)
        if last_abs >= first_abs * 0.9:
            return "no_decay"
        return "insufficient_data"
    if half_life < 10:
        return "fast_decay"
    if half_life < 30:
        return "moderate_decay"
    return "slow_decay"


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_ic_decay(
    factor_values: list[float],
    entry_dates: list[date],
    horizon_returns: dict[int, list[float]],
    *,
    factor_name: str = "factor",
) -> ICDecayResult:
    """
    팩터 IC 감쇠 분석: 보유 기간별 IC를 계산해 신호 유효 기간을 추정한다.

    Args:
        factor_values:    각 거래의 팩터 값 (길이 N, 수치형).
        entry_dates:      각 거래의 진입일 (길이 N).
        horizon_returns:  보유 기간별 수익률 dict.
                          {horizon_days: [r₁, r₂, ..., rN]}.
                          각 r은 entry_date + horizon_days 시점의 실현 수익률.
        factor_name:      팩터 이름 (리포트 표시용).

    Returns:
        ICDecayResult — IC 감쇠 분석 결과.
        자동매수 실행에 연결하지 말 것.

    Raises:
        ValueError: 길이 불일치 또는 horizon_returns 길이 오류.

    미래 데이터 누수 주의:
        horizon_returns[h][i] 는 trades[i].entry_date + h 일 이후의
        실현 수익률이어야 한다. 계산 시점에 미래 정보를 포함하면 IC가 과장된다.
    """
    n = len(factor_values)
    if n != len(entry_dates):
        raise ValueError(
            f"factor_values 길이({n}) != entry_dates 길이({len(entry_dates)})"
        )
    for h, rets in horizon_returns.items():
        if len(rets) != n:
            raise ValueError(
                f"horizon {h}일 수익률 길이({len(rets)}) != factor_values 길이({n})"
            )

    if n < 3:
        return ICDecayResult(
            factor_name=factor_name,
            ic_by_horizon=[],
            ic_half_life_days=None,
            information_ratio=None,
            rolling_ic=[],
            peak_horizon_days=None,
            decay_type="insufficient_data",
        )

    # 보유 기간별 IC
    ic_by_horizon: list[ICDecayPoint] = []
    for h in sorted(horizon_returns):
        rets = horizon_returns[h]
        ic = _pearson(list(factor_values), list(rets))
        ic_by_horizon.append(ICDecayPoint(
            horizon_days=h,
            ic=round(ic, 4) if ic is not None else 0.0,
            sample_size=n,
        ))

    # 반감기 추정
    hl = _exponential_half_life(
        [p.horizon_days for p in ic_by_horizon],
        [p.ic for p in ic_by_horizon],
    ) if len(ic_by_horizon) >= 2 else None

    # 최대 |IC| 보유 기간
    peak_h = (
        max(ic_by_horizon, key=lambda p: abs(p.ic)).horizon_days
        if ic_by_horizon else None
    )

    # 롤링 IC (첫 번째 horizon 기준)
    rolling_ic: list[RollingICPoint] = []
    if ic_by_horizon and n >= 6:
        first_h = min(horizon_returns)
        rets_first = horizon_returns[first_h]

        # 날짜 순 정렬
        indexed = sorted(enumerate(entry_dates), key=lambda x: x[1])
        sorted_idx = [i for i, _ in indexed]
        sorted_dates = [d for _, d in indexed]
        sorted_fvals = [factor_values[i] for i in sorted_idx]
        sorted_rets = [rets_first[i] for i in sorted_idx]

        window_n = max(5, min(20, n // 3))
        step = max(1, window_n // 2)
        for start in range(0, n - window_n + 1, step):
            end = start + window_n
            if end > n:
                break
            w_fvals = sorted_fvals[start:end]
            w_rets = sorted_rets[start:end]
            ic = _pearson(w_fvals, w_rets)
            if ic is not None:
                rolling_ic.append(RollingICPoint(
                    period_start=sorted_dates[start],
                    period_end=sorted_dates[end - 1],
                    ic=round(ic, 4),
                    sample_size=end - start,
                ))

    # Information Ratio
    ir: float | None = None
    if len(rolling_ic) >= 2:
        ics = [p.ic for p in rolling_ic]
        mean_ic = sum(ics) / len(ics)
        n_r = len(ics)
        std_ic = math.sqrt(
            sum((ic - mean_ic) ** 2 for ic in ics) / (n_r - 1)
        ) if n_r > 1 else 0.0
        ir = round(mean_ic / std_ic, 4) if std_ic > 1e-9 else None

    decay_type = _classify_decay(ic_by_horizon, hl)

    return ICDecayResult(
        factor_name=factor_name,
        ic_by_horizon=ic_by_horizon,
        ic_half_life_days=hl,
        information_ratio=ir,
        rolling_ic=rolling_ic,
        peak_horizon_days=peak_h,
        decay_type=decay_type,
    )


def generate_ic_decay_report(result: ICDecayResult) -> str:
    """
    ICDecayResult 를 Markdown 문자열로 반환한다.
    자동매수 실행에 연결하지 말 것.
    """
    L: list[str] = []

    L += [
        f"### IC 감쇠 분석: {result.factor_name}",
        "",
        f"- **감쇠 유형**: `{result.decay_type}`",
    ]

    if result.ic_half_life_days is not None:
        L.append(f"- **IC 반감기**: {result.ic_half_life_days:.1f}일")
    else:
        L.append("- **IC 반감기**: 추정 불가 (단조 감소 패턴 미확인)")

    if result.information_ratio is not None:
        L.append(f"- **IC 정보비율(IR)**: {result.information_ratio:+.4f}")
    else:
        L.append("- **IC 정보비율(IR)**: 롤링 데이터 부족으로 산출 불가")

    if result.peak_horizon_days is not None:
        L.append(f"- **IC 최대 보유 기간**: {result.peak_horizon_days}일")

    L.append("")

    if result.ic_by_horizon:
        L += ["| 보유 기간 | IC | 표본 수 |", "|-----------|------|---------|"]
        for p in result.ic_by_horizon:
            L.append(f"| {p.horizon_days}일 | {p.ic:+.4f} | {p.sample_size}건 |")
        L.append("")

    if result.rolling_ic:
        L += [
            "**롤링 IC 시계열** (첫 번째 horizon 기준)",
            "",
            "| 기간 시작 | 기간 종료 | 롤링 IC | 표본 수 |",
            "|-----------|-----------|---------|---------|",
        ]
        for p in result.rolling_ic:
            L.append(
                f"| {p.period_start} | {p.period_end} | {p.ic:+.4f} | {p.sample_size}건 |"
            )
        L.append("")

    _decay_advice = {
        "fast_decay": (
            "신호 반감기 10일 미만 — 높은 빈도의 리밸런싱(1~5일)이 필요하다. "
            "거래 비용이 알파를 잠식할 가능성을 KRX 비용 모델로 검증할 것."
        ),
        "moderate_decay": (
            "신호 반감기 10~30일 — 주간 단위 리밸런싱 적정. "
            "거래 비용 대비 IC 크기를 확인해 경제적 타당성을 검증할 것."
        ),
        "slow_decay": (
            "신호 반감기 30일 이상 — 월간 리밸런싱으로도 알파 포착 가능. "
            "단, IC 절댓값이 충분히 큰지 확인 필요."
        ),
        "no_decay": (
            "보유 기간이 늘어나도 IC가 감소하지 않음. "
            "표본 부족이나 과적합 가능성 점검 필요."
        ),
        "insufficient_data": (
            "표본 부족 또는 IC 패턴 불규칙 — 신뢰할 만한 감쇠 추정 불가. "
            "더 많은 거래 데이터 확보 후 재분석을 권장한다."
        ),
    }
    advice = _decay_advice.get(result.decay_type, "")
    if advice:
        L += [f"> 💡 **해석**: {advice}", ""]

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
