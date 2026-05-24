"""
멀티팩터 합성 점수(Composite Score) 계산.

여러 개의 개별 팩터를 하나의 종합 점수로 합산해
종목 선정 근거를 단일 지표로 표준화한다.

지원 결합 방법:
  - equal_weight:  모든 팩터 동등 가중
  - ic_weight:     팩터별 정보계수(IC) 비례 가중
  - custom_weight: 사용자 지정 가중치

설계 원칙:
  - 자동매수 실행 로직과 무관. 스크리닝/검증 분석 전용.
  - 입력 팩터는 반드시 Z-score 정규화 또는 순위 정규화 후 주입할 것.
  - Winsorization으로 극단 팩터값의 영향을 제한한다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class CompositeScore:
    """단일 거래/종목의 합성 팩터 점수."""
    ticker: str | None
    score: float                    # 합성 점수 (정규화 기준에 따라 다름)
    factor_contributions: dict[str, float]  # 팩터별 기여 점수
    missing_factors: list[str]      # 결측 팩터 이름
    confidence: str                 # "HIGH" | "MEDIUM" | "LOW" (결측 비율 기반)


@dataclass
class CompositeScoreResult:
    """합성 점수 계산 전체 결과."""
    method: str                          # "equal_weight" | "ic_weight" | "custom_weight"
    factor_weights: dict[str, float]     # 실제 적용된 팩터 가중치
    scores: list[CompositeScore]         # 거래별 합성 점수
    top_factor: str | None               # 가중치 최대 팩터
    winsorize_pct: float                 # Winsorization 비율
    usage_note: str = (
        "합성 팩터 점수는 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "스크리닝 및 전략 개선 참고용으로만 사용하세요."
    )


# ── 내부 유틸 ─────────────────────────────────────────────────────────────────

def _winsorize(values: list[float], pct: float = 0.05) -> list[float]:
    """
    Winsorization: 상하위 pct% 값을 경계값으로 클리핑.

    Args:
        values: 입력 값 목록.
        pct:    상하위 클리핑 비율 (기본 5% = 0.05).

    Returns:
        Winsorized 값 목록.
    """
    if not values or pct <= 0:
        return list(values)
    n = len(values)
    k = max(0, int(n * pct))
    if k == 0:
        return list(values)
    sorted_v = sorted(values)
    lo, hi = sorted_v[k], sorted_v[n - 1 - k]
    return [max(lo, min(hi, v)) for v in values]


def _normalize_weights(weights: dict[str, float]) -> dict[str, float]:
    """가중치를 합계 1로 정규화."""
    total = sum(abs(w) for w in weights.values())
    if total < 1e-12:
        n = len(weights)
        return {k: 1.0 / n for k in weights}
    return {k: v / total for k, v in weights.items()}


def _confidence_from_missing(n_factors: int, n_missing: int) -> str:
    if n_factors == 0:
        return "LOW"
    missing_rate = n_missing / n_factors
    if missing_rate == 0:
        return "HIGH"
    if missing_rate <= 0.33:
        return "MEDIUM"
    return "LOW"


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_composite_scores(
    trade_factors: list[dict[str, Any]],
    *,
    factor_columns: list[str] | None = None,
    method: str = "equal_weight",
    ic_weights: dict[str, float] | None = None,
    custom_weights: dict[str, float] | None = None,
    winsorize_pct: float = 0.05,
    tickers: list[str] | None = None,
) -> CompositeScoreResult:
    """
    거래별 합성 팩터 점수를 계산한다.

    Args:
        trade_factors:  거래별 팩터 dict 목록 (Z-score 정규화 권장).
        factor_columns: 사용할 팩터 이름. None → 자동 탐지.
        method:         결합 방법:
                        "equal_weight" — 모든 팩터 동등 가중.
                        "ic_weight"    — ic_weights 비례 가중.
                        "custom_weight" — custom_weights 사용.
        ic_weights:     팩터별 IC 값. method="ic_weight" 시 사용.
        custom_weights: 팩터별 사용자 지정 가중치. method="custom_weight" 시 사용.
        winsorize_pct:  Winsorization 비율 (기본 5%).
        tickers:        종목 코드 목록. None → None으로 채움.

    Returns:
        CompositeScoreResult — 거래별 합성 팩터 점수.
        자동매수 실행에 연결하지 말 것.

    Raises:
        ValueError: 알 수 없는 method, 또는 ic_weights/custom_weights 누락.
    """
    if method not in ("equal_weight", "ic_weight", "custom_weight"):
        raise ValueError(f"알 수 없는 method: {method}")
    if method == "ic_weight" and not ic_weights:
        raise ValueError("method='ic_weight' 시 ic_weights 필수")
    if method == "custom_weight" and not custom_weights:
        raise ValueError("method='custom_weight' 시 custom_weights 필수")

    # 팩터 컬럼 탐지
    if factor_columns is None:
        seen: dict[str, None] = {}
        for fd in trade_factors:
            for k in fd:
                seen[k] = None
        factor_columns = list(seen)

    if not factor_columns:
        return CompositeScoreResult(
            method=method,
            factor_weights={},
            scores=[],
            top_factor=None,
            winsorize_pct=winsorize_pct,
        )

    # 가중치 결정
    if method == "equal_weight":
        raw_weights = {f: 1.0 for f in factor_columns}
    elif method == "ic_weight":
        raw_weights = {f: ic_weights.get(f, 0.0) for f in factor_columns}  # type: ignore[union-attr]
    else:  # custom_weight
        raw_weights = {f: custom_weights.get(f, 0.0) for f in factor_columns}  # type: ignore[union-attr]

    # 가중치 정규화 (절대값 기준)
    factor_weights = _normalize_weights(raw_weights)

    # 팩터별 Winsorization
    factor_data: dict[str, list[float | None]] = {}
    for fcol in factor_columns:
        vals_raw: list[float | None] = []
        for fd in trade_factors:
            v = fd.get(fcol)
            if v is not None and isinstance(v, (int, float)):
                vals_raw.append(float(v))
            else:
                vals_raw.append(None)

        valid_idx = [i for i, v in enumerate(vals_raw) if v is not None]
        valid_vals = [vals_raw[i] for i in valid_idx]  # type: ignore[index]
        winsorized = _winsorize(valid_vals, winsorize_pct)  # type: ignore[arg-type]

        result_col: list[float | None] = list(vals_raw)
        for i, wi in enumerate(valid_idx):
            result_col[wi] = winsorized[i]
        factor_data[fcol] = result_col

    # 합성 점수 계산
    n = len(trade_factors)
    scores: list[CompositeScore] = []

    for i in range(n):
        ticker = tickers[i] if (tickers and i < len(tickers)) else None
        contrib: dict[str, float] = {}
        missing: list[str] = []

        total_w = 0.0
        composite = 0.0

        for fcol in factor_columns:
            w = factor_weights.get(fcol, 0.0)
            v = factor_data[fcol][i]
            if v is None:
                missing.append(fcol)
                continue
            contrib[fcol] = round(w * v, 6)
            composite += w * v
            total_w += w

        # 결측 팩터의 가중치 재분배 (유효 팩터만으로 정규화)
        if total_w > 1e-12 and total_w < 1.0 - 1e-12:
            composite = composite / total_w

        scores.append(CompositeScore(
            ticker=ticker,
            score=round(composite, 6),
            factor_contributions=contrib,
            missing_factors=missing,
            confidence=_confidence_from_missing(len(factor_columns), len(missing)),
        ))

    top_factor = max(factor_weights, key=lambda k: factor_weights[k]) if factor_weights else None

    return CompositeScoreResult(
        method=method,
        factor_weights=factor_weights,
        scores=scores,
        top_factor=top_factor,
        winsorize_pct=winsorize_pct,
    )


def rank_by_composite_score(
    result: CompositeScoreResult,
    *,
    descending: bool = True,
) -> list[tuple[int, CompositeScore]]:
    """
    합성 점수 기준으로 거래를 순위화한다.

    Returns:
        [(original_index, CompositeScore), ...] — 점수 내림차순(기본).
    """
    indexed = list(enumerate(result.scores))
    indexed.sort(key=lambda x: x[1].score, reverse=descending)
    return indexed


def generate_composite_report(result: CompositeScoreResult, top_n: int = 10) -> str:
    """CompositeScoreResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    L += [
        "## 멀티팩터 합성 점수 리포트",
        "",
        f"- **결합 방법**: `{result.method}`",
        f"- **Winsorization**: {result.winsorize_pct:.0%}",
        f"- **최고 가중 팩터**: {result.top_factor or 'N/A'}",
        "",
        "### 팩터 가중치",
        "",
        "| 팩터 | 가중치 |",
        "|------|--------|",
    ]
    for fname, w in sorted(result.factor_weights.items(), key=lambda x: -x[1]):
        L.append(f"| {fname} | {w:.4f} |")
    L.append("")

    ranked = rank_by_composite_score(result)

    L += [
        f"### 합성 점수 상위 {min(top_n, len(ranked))}개",
        "",
        "| 순위 | 종목 | 합성 점수 | 신뢰도 | 결측 팩터 |",
        "|------|------|----------|--------|----------|",
    ]
    conf_icon = {"HIGH": "🟢", "MEDIUM": "🟡", "LOW": "🔴"}
    for rank, (orig_i, cs) in enumerate(ranked[:top_n], 1):
        ticker_s = cs.ticker or f"#{orig_i}"
        missing_s = ", ".join(cs.missing_factors) if cs.missing_factors else "없음"
        ci = conf_icon.get(cs.confidence, "⚪")
        L.append(
            f"| {rank} | {ticker_s} | {cs.score:+.4f} | {ci} {cs.confidence} | {missing_s} |"
        )
    L.append("")

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
