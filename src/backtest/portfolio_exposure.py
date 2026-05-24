"""
포트폴리오 수준 팩터 노출도(Factor Exposure) 분석.

현재 보유 포지션의 팩터 편향(tilt)을 정량화한다.
예: 포트폴리오가 모멘텀 팩터 상위 20%에 집중되어 있다면,
모멘텀 반전 시 집중 손실 위험이 있음을 사전 경고할 수 있다.

설계 원칙:
  - 자동매수 실행 로직과 무관. 리스크 모니터링 및 검증 목적.
  - 포트폴리오 팩터 노출도는 종목별 포지션 가중치 × 팩터 Z-score 합계.
  - 집중도: Herfindahl-Hirschman Index (HHI) 기반.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class FactorExposure:
    """단일 팩터의 포트폴리오 노출도."""
    factor_name: str
    weighted_exposure: float    # 가중평균 팩터 Z-score (양수 = 해당 팩터 상위 편향)
    top_contributor: str | None # 가장 큰 팩터 기여 종목
    bottom_contributor: str | None  # 가장 작은 팩터 기여 종목
    dispersion: float           # 종목간 팩터 값 표준편차 (집중도 측정)


@dataclass
class PortfolioExposureResult:
    """포트폴리오 팩터 노출도 전체 결과."""
    tickers: list[str]
    weights: list[float]              # 각 종목 비중 (합계 1.0)
    factor_exposures: list[FactorExposure]
    hhi: float                        # Herfindahl-Hirschman Index (종목 집중도)
    effective_n: float                # 실효 분산 종목수 = 1 / HHI
    concentration_warning: str | None # HHI > 0.25이면 경고
    usage_note: str = (
        "팩터 노출도 분석은 자동매수 실행 로직과 직접 연결되지 않습니다. "
        "포트폴리오 리스크 모니터링 참고용으로만 사용하세요."
    )


# ── 내부 유틸 ─────────────────────────────────────────────────────────────────

def _zscore_series(values: list[float]) -> list[float]:
    """값 목록을 Z-score로 정규화."""
    n = len(values)
    if n < 2:
        return [0.0] * n
    mean = sum(values) / n
    std = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))
    if std < 1e-12:
        return [0.0] * n
    return [(v - mean) / std for v in values]


def _hhi(weights: list[float]) -> float:
    """Herfindahl-Hirschman Index = Σ(wᵢ²). 완전 분산=1/N, 집중=1."""
    return sum(w ** 2 for w in weights)


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_portfolio_exposure(
    tickers: list[str],
    position_values_krw: list[float],
    ticker_factors: list[dict[str, Any]],
    *,
    factor_columns: list[str] | None = None,
) -> PortfolioExposureResult:
    """
    포트폴리오 종목별 팩터 노출도를 계산한다.

    Args:
        tickers:              보유 종목 목록 (길이 N).
        position_values_krw:  종목별 평가금액 (원, 길이 N).
        ticker_factors:       종목별 팩터 dict (길이 N).
                              keys: 팩터 이름, values: 수치형.
        factor_columns:       분석할 팩터. None → 자동 탐지.

    Returns:
        PortfolioExposureResult — 팩터 노출도 및 집중도 분석.
        자동매수 실행에 연결하지 말 것.

    Raises:
        ValueError: 길이 불일치 또는 position_values 모두 0.
    """
    n = len(tickers)
    if n != len(position_values_krw) or n != len(ticker_factors):
        raise ValueError("tickers, position_values_krw, ticker_factors 길이가 모두 같아야 함")

    total_val = sum(max(v, 0.0) for v in position_values_krw)
    if total_val <= 0:
        raise ValueError("position_values_krw 합계가 0 이하 — 포지션 없음")

    weights = [max(v, 0.0) / total_val for v in position_values_krw]

    # 팩터 컬럼 자동 탐지
    if factor_columns is None:
        seen: dict[str, None] = {}
        for fd in ticker_factors:
            for k in fd:
                seen[k] = None
        factor_columns = list(seen)

    factor_exposures: list[FactorExposure] = []

    for fcol in factor_columns:
        raw: list[float | None] = []
        for fd in ticker_factors:
            v = fd.get(fcol)
            if v is not None and isinstance(v, (int, float)):
                raw.append(float(v))
            else:
                raw.append(None)

        valid_pairs = [(w, v) for w, v in zip(weights, raw) if v is not None]
        if len(valid_pairs) < 2:
            continue

        valid_weights = [w for w, _ in valid_pairs]
        valid_vals = [v for _, v in valid_pairs]
        z_scores = _zscore_series(valid_vals)

        # 가중 노출도
        weight_sum = sum(valid_weights)
        if weight_sum < 1e-12:
            continue
        norm_weights = [w / weight_sum for w in valid_weights]
        weighted_exp = sum(w * z for w, z in zip(norm_weights, z_scores))

        # 분산도
        z_mean = sum(z_scores) / len(z_scores)
        dispersion = math.sqrt(
            sum((z - z_mean) ** 2 for z in z_scores) / max(len(z_scores) - 1, 1)
        )

        # 기여 상하위 종목 (원래 인덱스 기반)
        z_by_idx: list[tuple[int, float, float]] = []
        j = 0
        for i, (w, v) in enumerate(zip(weights, raw)):
            if v is not None:
                z_by_idx.append((i, norm_weights[j], z_scores[j]))
                j += 1

        contribs = sorted(z_by_idx, key=lambda x: x[1] * x[2], reverse=True)
        top_t = tickers[contribs[0][0]] if contribs else None
        bot_t = tickers[contribs[-1][0]] if contribs else None

        factor_exposures.append(FactorExposure(
            factor_name=fcol,
            weighted_exposure=round(weighted_exp, 4),
            top_contributor=top_t,
            bottom_contributor=bot_t,
            dispersion=round(dispersion, 4),
        ))

    hhi = _hhi(weights)
    effective_n = round(1.0 / hhi, 2) if hhi > 0 else float("inf")

    # HHI > 0.25 = 실효 종목 수 < 4 → 집중도 경고
    concentration_warn: str | None = None
    if hhi > 0.25:
        concentration_warn = (
            f"포트폴리오 HHI={hhi:.3f} (실효 종목수 {effective_n:.1f}개) — "
            "특정 종목 집중으로 인한 팩터 편향 위험. 분산 투자 검토 필요."
        )

    return PortfolioExposureResult(
        tickers=list(tickers),
        weights=[round(w, 6) for w in weights],
        factor_exposures=factor_exposures,
        hhi=round(hhi, 6),
        effective_n=effective_n,
        concentration_warning=concentration_warn,
    )


def generate_exposure_report(result: PortfolioExposureResult) -> str:
    """PortfolioExposureResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    L += [
        "## 포트폴리오 팩터 노출도 분석",
        "",
        f"- **종목 수**: {len(result.tickers)}개",
        f"- **HHI (종목 집중도)**: {result.hhi:.4f}",
        f"- **실효 분산 종목수**: {result.effective_n:.1f}개",
        "",
    ]

    if result.concentration_warning:
        L += [f"> ⚠️ {result.concentration_warning}", ""]

    if result.factor_exposures:
        L += [
            "### 팩터별 가중 노출도",
            "",
            "| 팩터 | 가중노출도(Z) | 최대 기여 종목 | 최소 기여 종목 | 분산도 |",
            "|------|-------------|--------------|--------------|--------|",
        ]
        for fe in sorted(result.factor_exposures, key=lambda x: abs(x.weighted_exposure), reverse=True):
            sign = "↑ 상위 편향" if fe.weighted_exposure > 0.3 else "↓ 하위 편향" if fe.weighted_exposure < -0.3 else "중립"
            L.append(
                f"| {fe.factor_name} | {fe.weighted_exposure:+.3f} ({sign}) "
                f"| {fe.top_contributor or 'N/A'} | {fe.bottom_contributor or 'N/A'} "
                f"| {fe.dispersion:.3f} |"
            )
        L.append("")

    # 팩터 편향 경고
    high_tilt = [
        fe for fe in result.factor_exposures if abs(fe.weighted_exposure) > 1.0
    ]
    if high_tilt:
        names = ", ".join(f"{fe.factor_name}({fe.weighted_exposure:+.2f})" for fe in high_tilt)
        L += [
            f"> ⚠️ 강한 팩터 편향 감지: {names}",
            "> Z-score > ±1.0 — 해당 팩터 반전 시 집중 손실 위험이 있습니다.",
            "",
        ]

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
