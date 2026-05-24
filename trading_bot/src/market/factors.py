"""Local factor scoring for Korean stock candidates.

This module is intentionally data-local: it does not call network APIs and it
does not submit or block orders by itself.  It converts already-fetched OHLCV
bars plus optional candidate metadata into a structured factor score that can
be used for ranking, diagnostics, and later portfolio construction.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class FactorScore:
    total_score: int
    grade: str
    value_score: int
    quality_score: int
    momentum_score: int
    liquidity_score: int
    risk_penalty: int
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict[str, float | None] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_score": self.total_score,
            "grade": self.grade,
            "value_score": self.value_score,
            "quality_score": self.quality_score,
            "momentum_score": self.momentum_score,
            "liquidity_score": self.liquidity_score,
            "risk_penalty": self.risk_penalty,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "metrics": dict(self.metrics),
        }


def score_candidate_factors(candidate: dict[str, Any], bars: pd.DataFrame | None) -> FactorScore:
    """Score a candidate using local factor proxies.

    Component scores are 0-100.  The final score is weighted:
      value 25%, quality 25%, momentum 25%, liquidity 25%, minus risk penalty.

    Optional fundamental fields are used when present:
      per, pbr, roe, debt_ratio, dividend_yield.
    Without fundamentals, value is estimated from 52-week position and mean
    reversion context.  This keeps the scorer useful for a local-only setup.
    """
    frame = _normalize_bars(bars)
    metrics = _compute_metrics(candidate, frame)

    reasons: list[str] = []
    warnings: list[str] = []

    value_score = _score_value(candidate, metrics, reasons, warnings)
    quality_score = _score_quality(metrics, reasons, warnings)
    momentum_score = _score_momentum(metrics, reasons, warnings)
    liquidity_score = _score_liquidity(candidate, metrics, reasons, warnings)
    risk_penalty = _risk_penalty(metrics, warnings)

    raw = (
        value_score * 0.25
        + quality_score * 0.25
        + momentum_score * 0.25
        + liquidity_score * 0.25
        - risk_penalty
    )
    total = int(round(_clamp(raw, 0, 100)))

    if not reasons:
        reasons.append("팩터 근거 부족 - 가격/거래량 데이터 보강 필요")
    return FactorScore(
        total_score=total,
        grade=_grade(total),
        value_score=value_score,
        quality_score=quality_score,
        momentum_score=momentum_score,
        liquidity_score=liquidity_score,
        risk_penalty=risk_penalty,
        reasons=reasons[:8],
        warnings=warnings[:8],
        metrics=metrics,
    )


def rank_with_factor_scores(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return candidates sorted by factor_score, preserving input dicts by copy."""
    ranked = []
    for c in candidates:
        row = dict(c)
        factor = row.get("factor")
        if isinstance(factor, FactorScore):
            row["factor"] = factor.as_dict()
            row["factor_score"] = factor.total_score
        ranked.append(row)
    return sorted(ranked, key=lambda x: x.get("factor_score", 0), reverse=True)


def _normalize_bars(bars: pd.DataFrame | None) -> pd.DataFrame:
    if bars is None or getattr(bars, "empty", True):
        return pd.DataFrame()
    frame = bars.copy()
    frame.columns = [str(c).lower() for c in frame.columns]
    for col in ("open", "high", "low", "close", "volume"):
        if col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame.dropna(subset=[c for c in ("close",) if c in frame.columns])


def _compute_metrics(candidate: dict[str, Any], bars: pd.DataFrame) -> dict[str, float | None]:
    close = bars["close"] if "close" in bars.columns else pd.Series(dtype=float)
    metrics: dict[str, float | None] = {
        "return_20d_pct": _return_pct(close, 20),
        "return_60d_pct": _return_pct(close, 60),
        "volatility_20d_pct": _volatility_pct(close, 20),
        "max_drawdown_60d_pct": _max_drawdown_pct(close, 60),
        "positive_day_ratio_60d": _positive_day_ratio(close, 60),
        "ma20_distance_pct": _ma_distance_pct(close, 20),
        "ma60_distance_pct": _ma_distance_pct(close, 60),
        "position_52w": _to_float(candidate.get("position_52w")),
        "volume_ratio": _to_float(candidate.get("volume_ratio")),
        "trading_value": _to_float(candidate.get("trading_value")),
        "per": _to_float(candidate.get("per")),
        "pbr": _to_float(candidate.get("pbr")),
        "roe": _to_float(candidate.get("roe")),
        "debt_ratio": _to_float(candidate.get("debt_ratio")),
        "dividend_yield": _to_float(candidate.get("dividend_yield")),
    }
    if metrics["position_52w"] is None and len(close) >= 30:
        window = close.tail(min(252, len(close)))
        hi = float(window.max())
        lo = float(window.min())
        cur = float(close.iloc[-1])
        metrics["position_52w"] = (cur - lo) / (hi - lo) if hi > lo else None
    if metrics["trading_value"] is None:
        price = _to_float(candidate.get("current")) or _to_float(candidate.get("open"))
        vol = _to_float(candidate.get("today_volume"))
        metrics["trading_value"] = price * vol if price and vol else None
    return metrics


def _score_value(
    candidate: dict[str, Any],
    metrics: dict[str, float | None],
    reasons: list[str],
    warnings: list[str],
) -> int:
    scores: list[float] = []
    per = metrics.get("per")
    pbr = metrics.get("pbr")
    roe = metrics.get("roe")
    dividend = metrics.get("dividend_yield")
    position = metrics.get("position_52w")

    if per is not None and per > 0:
        scores.append(_linear_score(per, good=6, bad=25, inverse=True))
        if per <= 10:
            reasons.append(f"PER {per:.1f}배 - 이익 대비 저평가 후보")
    if pbr is not None and pbr > 0:
        scores.append(_linear_score(pbr, good=0.6, bad=2.5, inverse=True))
        if pbr <= 1:
            reasons.append(f"PBR {pbr:.2f}배 - 장부가 대비 할인 구간")
    if roe is not None:
        scores.append(_linear_score(roe, good=18, bad=0, inverse=False))
        if roe >= 12:
            reasons.append(f"ROE {roe:.1f}% - 자본효율 양호")
    if dividend is not None and dividend > 0:
        scores.append(_linear_score(dividend, good=5, bad=0, inverse=False))

    if not scores:
        if position is None:
            warnings.append("밸류에이션/52주 위치 데이터 없음")
            return 45
        if position <= 0.20:
            reasons.append("52주 저점권 - 가치/리버전 후보")
            return 72
        if position <= 0.45:
            reasons.append("52주 중하단 - 가격 부담 제한")
            return 60
        if position >= 0.85:
            warnings.append("52주 고점권 - 가치 매력 제한")
            return 35
        return 50
    return int(round(sum(scores) / len(scores)))


def _score_quality(
    metrics: dict[str, float | None],
    reasons: list[str],
    warnings: list[str],
) -> int:
    scores: list[float] = []
    vol = metrics.get("volatility_20d_pct")
    dd = metrics.get("max_drawdown_60d_pct")
    pos_ratio = metrics.get("positive_day_ratio_60d")
    debt = metrics.get("debt_ratio")

    if vol is not None:
        scores.append(_linear_score(vol, good=1.5, bad=6.0, inverse=True))
        if vol >= 5:
            warnings.append(f"20일 변동성 {vol:.1f}% - 포지션 축소 필요")
    if dd is not None:
        scores.append(_linear_score(abs(dd), good=8, bad=35, inverse=True))
        if dd <= -25:
            warnings.append(f"60일 최대낙폭 {dd:.1f}% - 하락 추세 위험")
    if pos_ratio is not None:
        scores.append(_linear_score(pos_ratio, good=0.58, bad=0.38, inverse=False))
    if debt is not None:
        scores.append(_linear_score(debt, good=80, bad=250, inverse=True))

    if not scores:
        warnings.append("퀄리티 산출 데이터 부족")
        return 45
    score = int(round(sum(scores) / len(scores)))
    if score >= 65:
        reasons.append("변동성/낙폭 기준 퀄리티 양호")
    return score


def _score_momentum(
    metrics: dict[str, float | None],
    reasons: list[str],
    warnings: list[str],
) -> int:
    scores: list[float] = []
    r20 = metrics.get("return_20d_pct")
    r60 = metrics.get("return_60d_pct")
    ma20 = metrics.get("ma20_distance_pct")
    ma60 = metrics.get("ma60_distance_pct")

    if r20 is not None:
        scores.append(_linear_score(r20, good=10, bad=-15, inverse=False))
    if r60 is not None:
        scores.append(_linear_score(r60, good=18, bad=-25, inverse=False))
    if ma20 is not None:
        scores.append(_linear_score(ma20, good=5, bad=-12, inverse=False))
    if ma60 is not None:
        scores.append(_linear_score(ma60, good=8, bad=-18, inverse=False))

    if not scores:
        warnings.append("모멘텀 산출 데이터 부족")
        return 45
    score = int(round(sum(scores) / len(scores)))
    if score >= 65:
        reasons.append("중단기 모멘텀 양호")
    if score <= 35:
        warnings.append("중단기 모멘텀 약세")
    return score


def _score_liquidity(
    candidate: dict[str, Any],
    metrics: dict[str, float | None],
    reasons: list[str],
    warnings: list[str],
) -> int:
    volume_ratio = metrics.get("volume_ratio")
    trading_value = metrics.get("trading_value")
    scores: list[float] = []
    if volume_ratio is not None:
        scores.append(_linear_score(volume_ratio, good=3.0, bad=0.7, inverse=False))
        if volume_ratio >= 1.5:
            reasons.append(f"거래량 {volume_ratio:.1f}배 - 수급 관심 증가")
    if trading_value is not None and trading_value > 0:
        # 30억원 이상은 양호, 3억원 이하는 취약.
        scores.append(_linear_score(trading_value, good=3_000_000_000, bad=300_000_000, inverse=False))
        if trading_value < 500_000_000:
            warnings.append("거래대금 부족 - 체결/슬리피지 위험")

    if not scores:
        today_vol = _to_float(candidate.get("today_volume"))
        if today_vol is not None and today_vol > 0:
            return 50
        warnings.append("유동성 데이터 부족")
        return 40
    return int(round(sum(scores) / len(scores)))


def _risk_penalty(metrics: dict[str, float | None], warnings: list[str]) -> int:
    penalty = 0
    vol = metrics.get("volatility_20d_pct")
    dd = metrics.get("max_drawdown_60d_pct")
    r60 = metrics.get("return_60d_pct")
    liquidity = metrics.get("trading_value")
    debt = metrics.get("debt_ratio")

    if vol is not None and vol >= 7:
        penalty += 12
    elif vol is not None and vol >= 5:
        penalty += 6
    if dd is not None and dd <= -35:
        penalty += 12
    elif dd is not None and dd <= -25:
        penalty += 6
    if r60 is not None and r60 <= -30:
        penalty += 8
    if liquidity is not None and liquidity < 300_000_000:
        penalty += 8
    if debt is not None and debt >= 300:
        penalty += 8
    if penalty >= 15:
        warnings.append(f"복합 위험 페널티 {penalty}점")
    return min(penalty, 35)


def _return_pct(series: pd.Series, days: int) -> float | None:
    if len(series) <= days:
        return None
    start = float(series.iloc[-days - 1])
    end = float(series.iloc[-1])
    if start <= 0:
        return None
    return (end - start) / start * 100


def _volatility_pct(series: pd.Series, days: int) -> float | None:
    if len(series) <= days:
        return None
    returns = series.pct_change().dropna().tail(days)
    if returns.empty:
        return None
    return float(returns.std() * 100)


def _max_drawdown_pct(series: pd.Series, days: int) -> float | None:
    if len(series) < 2:
        return None
    window = series.tail(min(days, len(series))).astype(float)
    running_max = window.cummax()
    dd = (window / running_max - 1) * 100
    return float(dd.min())


def _positive_day_ratio(series: pd.Series, days: int) -> float | None:
    if len(series) <= 2:
        return None
    returns = series.pct_change().dropna().tail(days)
    if returns.empty:
        return None
    return float((returns > 0).mean())


def _ma_distance_pct(series: pd.Series, days: int) -> float | None:
    if len(series) < days:
        return None
    current = float(series.iloc[-1])
    ma = float(series.tail(days).mean())
    if ma <= 0:
        return None
    return (current - ma) / ma * 100


def _linear_score(value: float, *, good: float, bad: float, inverse: bool) -> float:
    if good == bad:
        return 50
    if inverse:
        ratio = (bad - value) / (bad - good)
    else:
        ratio = (value - bad) / (good - bad)
    return _clamp(ratio * 100, 0, 100)


def _grade(score: int) -> str:
    if score >= 80:
        return "A"
    if score >= 65:
        return "B"
    if score >= 50:
        return "C"
    if score >= 35:
        return "D"
    return "F"


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _to_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
