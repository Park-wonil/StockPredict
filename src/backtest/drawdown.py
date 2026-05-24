"""
낙폭(Drawdown) 심층 분석.

단순 MDD를 넘어 낙폭의 기간, 회복 시간, 빈도, 분포를 정량화한다.
Calmar, Sterling, Burke 비율도 포함.

설계 원칙:
  - 자동매수 실행 로직과 무관. 전략 리스크 프로파일 분석 목적.
  - 포트폴리오 일별 가치 시계열 기반. 외부 주입 필요.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class DrawdownPeriod:
    """단일 낙폭 구간."""
    peak_date: date | None
    trough_date: date | None
    recovery_date: date | None    # 회복일. None = 아직 미회복
    drawdown_pct: float           # 낙폭 크기 (양수%)
    duration_days: int            # 낙폭 시작 ~ 최저점
    recovery_days: int | None     # 최저점 ~ 회복 (None = 미회복)


@dataclass
class DrawdownAnalysisResult:
    """낙폭 심층 분석 전체 결과."""
    max_drawdown_pct: float
    avg_drawdown_pct: float
    max_duration_days: int
    avg_duration_days: float
    max_recovery_days: int | None
    avg_recovery_days: float | None
    n_drawdown_periods: int        # 5% 이상 낙폭 구간 수
    calmar_ratio: float | None     # CAGR / MDD
    sterling_ratio: float | None   # (CAGR + avg_drawdown) / avg_drawdown — 1
    drawdown_periods: list[DrawdownPeriod]
    usage_note: str = (
        "낙폭 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "전략 리스크 특성 이해 목적으로만 사용하세요."
    )


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_drawdown_analysis(
    portfolio_values: list[float],
    dates: list[date] | None = None,
    *,
    cagr_pct: float | None = None,
    threshold_pct: float = 5.0,
) -> DrawdownAnalysisResult:
    """
    포트폴리오 가치 시계열의 낙폭을 심층 분석한다.

    Args:
        portfolio_values: 일별 포트폴리오 총 가치 (길이 N).
        dates:            각 날짜 (길이 N). None이면 인덱스 기반.
        cagr_pct:         CAGR (%). Calmar/Sterling 계산에 사용.
        threshold_pct:    낙폭 구간으로 인식할 최소 낙폭 크기 (기본 5%).

    Returns:
        DrawdownAnalysisResult — 낙폭 분석 결과.
        자동매수 실행에 연결하지 말 것.

    Raises:
        ValueError: 입력 길이 불일치.
    """
    n = len(portfolio_values)
    if dates is not None and len(dates) != n:
        raise ValueError(f"portfolio_values({n}) != dates({len(dates)}) 길이 불일치")

    if n == 0:
        return DrawdownAnalysisResult(
            max_drawdown_pct=0.0, avg_drawdown_pct=0.0,
            max_duration_days=0, avg_duration_days=0.0,
            max_recovery_days=None, avg_recovery_days=None,
            n_drawdown_periods=0, calmar_ratio=None, sterling_ratio=None,
            drawdown_periods=[],
        )

    def _date(i: int) -> date | None:
        return dates[i] if dates else None

    # 낙폭 시계열 계산
    peak = portfolio_values[0]
    peak_idx = 0
    drawdown_pcts: list[float] = []
    periods: list[DrawdownPeriod] = []

    in_drawdown = False
    dd_start_idx = 0
    dd_peak_idx = 0
    dd_trough_pct = 0.0
    dd_trough_idx = 0

    for i, v in enumerate(portfolio_values):
        if v > peak:
            # 새로운 고점: 이전 낙폭 구간 종료
            if in_drawdown and dd_trough_pct >= threshold_pct:
                rec_days = i - dd_trough_idx
                periods.append(DrawdownPeriod(
                    peak_date=_date(dd_peak_idx),
                    trough_date=_date(dd_trough_idx),
                    recovery_date=_date(i),
                    drawdown_pct=round(dd_trough_pct, 4),
                    duration_days=dd_trough_idx - dd_peak_idx,
                    recovery_days=rec_days,
                ))
            peak = v
            peak_idx = i
            in_drawdown = False
            dd_trough_pct = 0.0
        else:
            dd_pct = (peak - v) / peak * 100
            drawdown_pcts.append(dd_pct)
            if dd_pct > dd_trough_pct:
                dd_trough_pct = dd_pct
                dd_trough_idx = i
                if not in_drawdown:
                    dd_peak_idx = peak_idx
                    in_drawdown = True

    # 마지막 낙폭 구간 (미회복)
    if in_drawdown and dd_trough_pct >= threshold_pct:
        periods.append(DrawdownPeriod(
            peak_date=_date(dd_peak_idx),
            trough_date=_date(dd_trough_idx),
            recovery_date=None,
            drawdown_pct=round(dd_trough_pct, 4),
            duration_days=dd_trough_idx - dd_peak_idx,
            recovery_days=None,
        ))

    max_dd = max(drawdown_pcts) if drawdown_pcts else 0.0
    avg_dd = sum(p.drawdown_pct for p in periods) / len(periods) if periods else 0.0

    max_dur = max((p.duration_days for p in periods), default=0)
    avg_dur = (
        sum(p.duration_days for p in periods) / len(periods) if periods else 0.0
    )

    rec_days_list = [p.recovery_days for p in periods if p.recovery_days is not None]
    max_rec = max(rec_days_list) if rec_days_list else None
    avg_rec = sum(rec_days_list) / len(rec_days_list) if rec_days_list else None

    # 비율 지표
    calmar = round(cagr_pct / max_dd, 4) if (cagr_pct is not None and max_dd > 0) else None

    # Sterling Ratio ≈ (CAGR + avg_dd) / avg_dd
    sterling: float | None = None
    if cagr_pct is not None and avg_dd > 0:
        sterling = round((cagr_pct + avg_dd) / avg_dd - 1, 4)

    return DrawdownAnalysisResult(
        max_drawdown_pct=round(max_dd, 4),
        avg_drawdown_pct=round(avg_dd, 4),
        max_duration_days=max_dur,
        avg_duration_days=round(avg_dur, 2),
        max_recovery_days=max_rec,
        avg_recovery_days=round(avg_rec, 2) if avg_rec is not None else None,
        n_drawdown_periods=len(periods),
        calmar_ratio=calmar,
        sterling_ratio=sterling,
        drawdown_periods=periods,
    )


def generate_drawdown_report(result: DrawdownAnalysisResult) -> str:
    """DrawdownAnalysisResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    L += [
        "## 낙폭(Drawdown) 심층 분석",
        "",
        "| 지표 | 값 |",
        "|------|-----|",
        f"| 최대 낙폭(MDD) | {result.max_drawdown_pct:.2f}% |",
        f"| 평균 낙폭 (임계값 이상) | {result.avg_drawdown_pct:.2f}% |",
        f"| 최장 낙폭 기간 | {result.max_duration_days}일 |",
        f"| 평균 낙폭 기간 | {result.avg_duration_days:.1f}일 |",
        f"| 최장 회복 기간 | {f'{result.max_recovery_days}일' if result.max_recovery_days else '미회복'} |",
        f"| 평균 회복 기간 | {f'{result.avg_recovery_days:.1f}일' if result.avg_recovery_days else '미회복'} |",
        f"| 낙폭 구간 수 (≥임계값) | {result.n_drawdown_periods}개 |",
    ]

    if result.calmar_ratio is not None:
        L.append(f"| Calmar Ratio | {result.calmar_ratio:.3f} |")
    if result.sterling_ratio is not None:
        L.append(f"| Sterling Ratio | {result.sterling_ratio:.3f} |")
    L.append("")

    if result.drawdown_periods:
        L += [
            "### 주요 낙폭 구간 (상위 5개)",
            "",
            "| 고점일 | 최저점일 | 회복일 | 낙폭 | 기간 | 회복 |",
            "|--------|---------|--------|------|------|------|",
        ]
        top5 = sorted(result.drawdown_periods, key=lambda p: p.drawdown_pct, reverse=True)[:5]
        for p in top5:
            rec_s = str(p.recovery_date) if p.recovery_date else "미회복"
            rec_d = f"{p.recovery_days}일" if p.recovery_days else "N/A"
            L.append(
                f"| {p.peak_date or 'N/A'} | {p.trough_date or 'N/A'} "
                f"| {rec_s} | {p.drawdown_pct:.2f}% | {p.duration_days}일 | {rec_d} |"
            )
        L.append("")

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
