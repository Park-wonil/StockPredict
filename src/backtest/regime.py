"""
시장 국면(Regime) 조건부 팩터 분석.

강세장(BULL) / 약세장(BEAR) / 횡보장(SIDEWAYS) 국면에서
팩터 IC와 기여도가 어떻게 달라지는지 분석한다.

설계 원칙:
  - 자동매수 실행 로직과 무관. 전략 국면별 강건성 검증 목적.
  - 국면 분류: 기준 지수 수익률 기반 (외부 주입 또는 포트폴리오 자체 수익 기반).
  - 소표본 버킷: 결과 산출하되 LOW 신뢰도로 표시.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from src.backtest.factor_attribution import _pearson, _profit_factor_calc, _confidence


# ── 국면 정의 ──────────────────────────────────────────────────────────────────

REGIME_BULL = "BULL"
REGIME_BEAR = "BEAR"
REGIME_SIDEWAYS = "SIDEWAYS"
REGIME_UNKNOWN = "UNKNOWN"

_REGIME_LABELS = {
    REGIME_BULL: "강세장 (BULL)",
    REGIME_BEAR: "약세장 (BEAR)",
    REGIME_SIDEWAYS: "횡보장 (SIDEWAYS)",
    REGIME_UNKNOWN: "국면 미분류",
}


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class RegimeStats:
    """단일 국면 내 전략 성과."""
    regime: str                  # BULL | BEAR | SIDEWAYS | UNKNOWN
    trade_count: int
    win_rate: float
    avg_return_pct: float
    profit_factor: float
    ic: float | None             # 팩터 IC (수치형 팩터 주입 시)
    confidence: str              # HIGH | MEDIUM | LOW


@dataclass
class RegimeFactorIC:
    """단일 팩터의 국면별 IC."""
    factor_name: str
    regime_ics: dict[str, float | None]  # regime -> IC


@dataclass
class RegimeAnalysisResult:
    """국면 조건부 팩터 분석 전체 결과."""
    regime_stats: list[RegimeStats]           # 국면별 성과 요약
    regime_factor_ics: list[RegimeFactorIC]   # 팩터별 국면 IC
    dominant_regime: str                      # 데이터가 가장 많은 국면
    regime_robustness_score: float            # 복수 국면에서 일관된 알파 비율 [0, 1]
    usage_note: str = (
        "국면 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "전략 국면 강건성 검증 참고용으로만 사용하세요."
    )


# ── 국면 분류 유틸 ────────────────────────────────────────────────────────────

def classify_regime(
    trade_date: date,
    regime_map: dict[date, str],
) -> str:
    """
    trade_date 에 해당하는 시장 국면을 regime_map에서 조회한다.

    Args:
        trade_date: 거래 진입일.
        regime_map: {date: regime_str} — 사전 정의 국면 지도.
                    키는 month_start (매월 1일) 또는 정확한 날짜.

    Returns:
        BULL | BEAR | SIDEWAYS | UNKNOWN
    """
    # 정확한 날짜 매칭 우선
    if trade_date in regime_map:
        return _normalize_regime(regime_map[trade_date])
    # 월 시작일 fallback
    month_start = trade_date.replace(day=1)
    if month_start in regime_map:
        return _normalize_regime(regime_map[month_start])
    return REGIME_UNKNOWN


def _normalize_regime(s: str) -> str:
    u = s.upper().strip()
    for r in (REGIME_BULL, REGIME_BEAR, REGIME_SIDEWAYS):
        if u == r:
            return r
    return REGIME_UNKNOWN


def infer_regime_from_returns(
    market_returns: list[tuple[date, float]],
    *,
    bull_threshold: float = 0.01,
    bear_threshold: float = -0.01,
    window_days: int = 20,
) -> dict[date, str]:
    """
    시장 일별 수익률로 국면을 자동 추론한다.

    Args:
        market_returns: [(date, daily_return), ...] 오름차순 정렬.
        bull_threshold: 롤링 평균 수익률이 이 값 이상이면 BULL (기본 +1%).
        bear_threshold: 롤링 평균 수익률이 이 값 이하이면 BEAR (기본 -1%).
        window_days:    롤링 윈도우 일수.

    Returns:
        {date: regime_str} — 각 날짜의 국면.
    """
    if not market_returns:
        return {}

    result: dict[date, str] = {}
    rets = [r for _, r in market_returns]
    dates = [d for d, _ in market_returns]
    n = len(rets)

    for i in range(n):
        start = max(0, i - window_days + 1)
        window = rets[start : i + 1]
        avg = sum(window) / len(window)
        if avg >= bull_threshold:
            result[dates[i]] = REGIME_BULL
        elif avg <= bear_threshold:
            result[dates[i]] = REGIME_BEAR
        else:
            result[dates[i]] = REGIME_SIDEWAYS

    return result


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_regime_analysis(
    trade_dates: list[date],
    returns: list[float],
    regime_map: dict[date, str],
    *,
    trade_factors: list[dict[str, Any]] | None = None,
    factor_columns: list[str] | None = None,
) -> RegimeAnalysisResult:
    """
    국면 조건부 팩터 분석을 수행한다.

    Args:
        trade_dates:    각 거래의 entry_date 목록 (길이 N).
        returns:        각 거래의 pnl_pct 목록 (길이 N).
        regime_map:     {date: regime} 국면 지도.
        trade_factors:  거래별 팩터 dict 목록 (optional). 없으면 IC 생략.
        factor_columns: 분석할 팩터 이름. None → 자동 탐지.

    Returns:
        RegimeAnalysisResult — 국면별 성과 및 팩터 IC.
        자동매수 실행에 연결하지 말 것.

    Raises:
        ValueError: trade_dates, returns 길이 불일치.
    """
    if len(trade_dates) != len(returns):
        raise ValueError(
            f"trade_dates({len(trade_dates)}) != returns({len(returns)}) 길이 불일치"
        )
    if trade_factors is not None and len(trade_factors) != len(returns):
        raise ValueError(
            f"trade_factors({len(trade_factors)}) != returns({len(returns)}) 길이 불일치"
        )

    # 국면별 거래 분류
    regime_bucket: dict[str, list[tuple[int, float]]] = {
        REGIME_BULL: [], REGIME_BEAR: [], REGIME_SIDEWAYS: [], REGIME_UNKNOWN: []
    }
    for i, (d, r) in enumerate(zip(trade_dates, returns)):
        regime = classify_regime(d, regime_map)
        regime_bucket[regime].append((i, r))

    # 팩터 컬럼 자동 탐지
    if trade_factors is not None and factor_columns is None:
        seen: dict[str, None] = {}
        for fd in trade_factors:
            for k in fd:
                seen[k] = None
        factor_columns = list(seen)

    # 국면별 성과 요약
    regime_stats: list[RegimeStats] = []
    total_trades = len(returns)

    for regime in (REGIME_BULL, REGIME_BEAR, REGIME_SIDEWAYS, REGIME_UNKNOWN):
        bucket = regime_bucket[regime]
        if not bucket:
            continue
        rets = [r for _, r in bucket]
        n = len(rets)
        wrate = sum(1 for r in rets if r > 0) / n
        avg_r = sum(rets) / n
        pf = _profit_factor_calc(rets)

        # IC (팩터 주입 시 첫 번째 수치형 팩터 기준)
        ic: float | None = None
        if trade_factors is not None and factor_columns:
            idxs = [i for i, _ in bucket]
            for fcol in (factor_columns or []):
                fvals = [trade_factors[i].get(fcol) for i in idxs]
                num_vals = [
                    float(v) for v in fvals
                    if v is not None and isinstance(v, (int, float))
                ]
                if len(num_vals) == n and n >= 3:
                    ic = _pearson(num_vals, rets)
                    ic = round(ic, 4) if ic is not None else None
                    break

        regime_stats.append(RegimeStats(
            regime=regime,
            trade_count=n,
            win_rate=round(wrate, 4),
            avg_return_pct=round(avg_r, 4),
            profit_factor=round(pf, 4) if math.isfinite(pf) else pf,
            ic=ic,
            confidence=_confidence(n),
        ))

    # 팩터별 국면 IC 테이블
    regime_factor_ics: list[RegimeFactorIC] = []
    if trade_factors is not None and factor_columns:
        for fcol in factor_columns:
            ric: dict[str, float | None] = {}
            for regime in (REGIME_BULL, REGIME_BEAR, REGIME_SIDEWAYS):
                bucket = regime_bucket[regime]
                if len(bucket) < 3:
                    ric[regime] = None
                    continue
                idxs = [i for i, _ in bucket]
                rets = [r for _, r in bucket]
                fvals_raw = [trade_factors[i].get(fcol) for i in idxs]
                fvals = [
                    float(v) for v in fvals_raw
                    if v is not None and isinstance(v, (int, float))
                ]
                if len(fvals) < 3:
                    ric[regime] = None
                    continue
                # 동일 길이의 수익률만 사용
                paired = [
                    (float(v), r)
                    for v, r in zip(fvals_raw, rets)
                    if v is not None and isinstance(v, (int, float))
                ]
                if len(paired) < 3:
                    ric[regime] = None
                    continue
                xs = [v for v, _ in paired]
                ys = [r for _, r in paired]
                ic_val = _pearson(xs, ys)
                ric[regime] = round(ic_val, 4) if ic_val is not None else None
            regime_factor_ics.append(RegimeFactorIC(factor_name=fcol, regime_ics=ric))

    # 지배 국면
    dominant = max(
        (REGIME_BULL, REGIME_BEAR, REGIME_SIDEWAYS, REGIME_UNKNOWN),
        key=lambda r: len(regime_bucket[r]),
    )

    # 강건성 점수: 수익 국면(avg_r > 0)이 전체 유의 국면 중 몇 %?
    significant = [s for s in regime_stats if s.trade_count >= 5 and s.regime != REGIME_UNKNOWN]
    if significant:
        profitable = sum(1 for s in significant if s.avg_return_pct > 0)
        robustness = round(profitable / len(significant), 4)
    else:
        robustness = 0.0

    return RegimeAnalysisResult(
        regime_stats=regime_stats,
        regime_factor_ics=regime_factor_ics,
        dominant_regime=dominant,
        regime_robustness_score=robustness,
    )


def generate_regime_report(result: RegimeAnalysisResult) -> str:
    """RegimeAnalysisResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    L += [
        "## 시장 국면별 전략 성과 분석",
        "",
        f"- **지배 국면**: {_REGIME_LABELS.get(result.dominant_regime, result.dominant_regime)}",
        f"- **국면 강건성 점수**: {result.regime_robustness_score:.1%} "
        f"(유의 국면 중 수익 비율, 기준 ≥ 55%)",
        "",
    ]

    if result.regime_stats:
        L += [
            "### 국면별 성과 요약",
            "",
            "| 국면 | 거래수 | 승률 | 평균수익 | 이익팩터 | IC | 신뢰도 |",
            "|------|--------|------|----------|----------|----|--------|",
        ]
        conf_icon = {"HIGH": "🟢", "MEDIUM": "🟡", "LOW": "🔴"}
        for s in result.regime_stats:
            pf_s = "∞" if s.profit_factor == float("inf") else f"{s.profit_factor:.2f}"
            ic_s = f"{s.ic:+.3f}" if s.ic is not None else "N/A"
            ci = conf_icon.get(s.confidence, "⚪")
            label = _REGIME_LABELS.get(s.regime, s.regime)
            L.append(
                f"| {label} | {s.trade_count} | {s.win_rate:.1%} "
                f"| {s.avg_return_pct:+.2f}% | {pf_s} | {ic_s} | {ci} {s.confidence} |"
            )
        L.append("")

    if result.regime_factor_ics:
        L += ["### 팩터 국면별 IC", "", "| 팩터 | BULL IC | BEAR IC | SIDEWAYS IC |", "|------|---------|---------|-------------|"]
        for rfi in result.regime_factor_ics:
            b_ic = f"{rfi.regime_ics.get(REGIME_BULL, None):+.3f}" if rfi.regime_ics.get(REGIME_BULL) is not None else "N/A"
            be_ic = f"{rfi.regime_ics.get(REGIME_BEAR, None):+.3f}" if rfi.regime_ics.get(REGIME_BEAR) is not None else "N/A"
            s_ic = f"{rfi.regime_ics.get(REGIME_SIDEWAYS, None):+.3f}" if rfi.regime_ics.get(REGIME_SIDEWAYS) is not None else "N/A"
            L.append(f"| {rfi.factor_name} | {b_ic} | {be_ic} | {s_ic} |")
        L.append("")

    # 강건성 판정
    if result.regime_robustness_score >= 0.55:
        verdict = "✅ 국면 강건성 양호 — 복수 시장 국면에서 전략이 수익을 창출함."
    elif result.regime_robustness_score >= 0.33:
        verdict = "⚠️ 국면 강건성 보통 — 일부 국면에서만 수익. 국면 필터 도입 검토 필요."
    else:
        verdict = "❌ 국면 강건성 부족 — 특정 국면 의존도 높음. 실전 적용 전 추가 검증 필수."
    L += [f"> {verdict}", "", f"> ⚠️ {result.usage_note}", ""]

    return "\n".join(L)
