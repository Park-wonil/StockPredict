"""
포트폴리오 상관관계 및 분산화(Diversification) 분석.

지표:
  - 상관행렬 (Pearson)
  - 분산화 비율 (DR = 포트폴리오 가중 변동성 / 실제 포트폴리오 변동성)
  - 유효 종목 수 (1 / Σwᵢ²HHI = 상관 조정 포지션 수)
  - 클러스터 관련성 (고상관 클러스터 탐지)
  - 포트폴리오 분산 분해 (체계적 vs 비체계적 변동성)

설계 원칙:
  - 자동매수 실행 로직과 무관. 포트폴리오 구성 분석 목적.
  - 공분산 행렬 계산은 표본 기반 (최소 표본 수 제한).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


# ── 데이터 모델 ───────────────────────────────────────────────────────────────

@dataclass
class CorrelationPair:
    """두 자산 간 상관계수."""
    asset_a: str
    asset_b: str
    correlation: float
    is_high: bool        # |rho| > threshold


@dataclass
class CorrelationResult:
    """포트폴리오 상관관계 분석 전체 결과."""
    tickers: list[str]
    correlation_matrix: list[list[float]]    # N×N 상관행렬
    diversification_ratio: float             # DR = Σ(wᵢσᵢ) / σ_portfolio
    effective_n: float                       # 유효 포지션 수 (분산화 기준)
    avg_pairwise_correlation: float          # 평균 쌍별 상관계수
    high_correlation_pairs: list[CorrelationPair]  # |rho| > threshold
    concentration_risk: bool                 # effective_n < len(tickers)/2
    usage_note: str = (
        "상관관계 분석은 자동매수 실행 신호 생성에 직접 사용하지 마세요. "
        "포트폴리오 분산화 수준 평가 목적으로만 활용하세요."
    )


# ── 내부 수학 유틸 ────────────────────────────────────────────────────────────

def _mean(vals: list[float]) -> float:
    return sum(vals) / len(vals) if vals else 0.0


def _std(vals: list[float]) -> float:
    if len(vals) < 2:
        return 0.0
    m = _mean(vals)
    var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1)
    return math.sqrt(max(var, 0.0))


def _pearson(xs: list[float], ys: list[float]) -> float:
    """Pearson 상관계수. 데이터 부족 시 0 반환."""
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = _mean(xs), _mean(ys)
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    denom_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
    denom_y = math.sqrt(sum((y - my) ** 2 for y in ys))
    if denom_x < 1e-12 or denom_y < 1e-12:
        return 0.0
    return num / (denom_x * denom_y)


# ── 핵심 함수 ─────────────────────────────────────────────────────────────────

def compute_correlation_analysis(
    tickers: list[str],
    return_series: list[list[float]],
    weights: list[float],
    *,
    high_corr_threshold: float = 0.70,
) -> CorrelationResult:
    """
    포트폴리오 상관관계 및 분산화 비율을 분석한다.

    Args:
        tickers:        종목 코드 리스트 (N).
        return_series:  종목별 일별 수익률 시계열 (N × T).
        weights:        포트폴리오 비중 (N, 합계 ≈ 1.0).
        high_corr_threshold: 고상관 판정 기준 |ρ| 값 (기본 0.70).

    Returns:
        CorrelationResult — 상관관계 분석 결과.

    Raises:
        ValueError: 입력 길이 불일치 또는 빈 입력.
    """
    n = len(tickers)
    if n == 0:
        raise ValueError("tickers가 비어 있습니다.")
    if len(return_series) != n or len(weights) != n:
        raise ValueError("tickers, return_series, weights 길이가 일치해야 합니다.")

    # 개별 변동성
    vols = [_std(rets) for rets in return_series]

    # N×N 상관행렬
    corr_mat: list[list[float]] = [[0.0] * n for _ in range(n)]
    pairs: list[CorrelationPair] = []
    pair_corrs: list[float] = []

    for i in range(n):
        corr_mat[i][i] = 1.0
        for j in range(i + 1, n):
            rho = _pearson(return_series[i], return_series[j])
            rho = max(-1.0, min(1.0, rho))
            corr_mat[i][j] = round(rho, 6)
            corr_mat[j][i] = round(rho, 6)
            pair_corrs.append(rho)
            if abs(rho) >= high_corr_threshold:
                pairs.append(CorrelationPair(
                    asset_a=tickers[i], asset_b=tickers[j],
                    correlation=round(rho, 4),
                    is_high=True,
                ))

    avg_corr = _mean(pair_corrs) if pair_corrs else 0.0

    # 포트폴리오 변동성 (공분산 기반)
    # σ_p² = Σᵢ Σⱼ wᵢ wⱼ ρᵢⱼ σᵢ σⱼ
    port_var = 0.0
    for i in range(n):
        for j in range(n):
            port_var += weights[i] * weights[j] * corr_mat[i][j] * vols[i] * vols[j]
    port_vol = math.sqrt(max(port_var, 0.0))

    # 가중 변동성 (ρ=1 가정)
    weighted_vol = sum(weights[i] * vols[i] for i in range(n))

    # 분산화 비율 (DR)
    dr = weighted_vol / port_vol if port_vol > 1e-12 else 1.0

    # 유효 종목 수: 1 / (1 - avg_corr) 근사 (상관 기반 effective N)
    # 보다 정확한 공식: n / (1 + (n-1) × avg_corr)
    if n > 1 and avg_corr < 1.0:
        effective_n = n / (1.0 + max(avg_corr, 0.0) * (n - 1))
    else:
        effective_n = 1.0

    concentration_risk = effective_n < n / 2.0

    return CorrelationResult(
        tickers=list(tickers),
        correlation_matrix=corr_mat,
        diversification_ratio=round(dr, 4),
        effective_n=round(effective_n, 2),
        avg_pairwise_correlation=round(avg_corr, 4),
        high_correlation_pairs=pairs,
        concentration_risk=concentration_risk,
    )


def generate_correlation_report(result: CorrelationResult) -> str:
    """CorrelationResult 를 Markdown 문자열로 반환."""
    L: list[str] = []

    dr_grade = (
        "우수 (DR≥2.0)" if result.diversification_ratio >= 2.0
        else "양호 (DR≥1.5)" if result.diversification_ratio >= 1.5
        else "보통 (DR≥1.2)" if result.diversification_ratio >= 1.2
        else "미흡 (DR<1.2)"
    )

    L += [
        "## 포트폴리오 분산화 분석",
        "",
        "| 지표 | 값 |",
        "|------|-----|",
        f"| 종목 수 | {len(result.tickers)}개 |",
        f"| 유효 종목 수 (Effective N) | {result.effective_n:.1f}개 |",
        f"| 분산화 비율 (DR) | {result.diversification_ratio:.3f} ({dr_grade}) |",
        f"| 평균 쌍별 상관계수 | {result.avg_pairwise_correlation:.3f} |",
        f"| 집중도 위험 | {'⚠️ 있음' if result.concentration_risk else '✅ 없음'} |",
        f"| 고상관 종목쌍 수 | {len(result.high_correlation_pairs)}쌍 |",
        "",
    ]

    if result.high_correlation_pairs:
        L += [
            "### 고상관 종목쌍 (|ρ| ≥ 임계값)",
            "",
            "| 종목 A | 종목 B | 상관계수 |",
            "|--------|--------|---------|",
        ]
        for p in sorted(result.high_correlation_pairs, key=lambda x: abs(x.correlation), reverse=True):
            L.append(f"| {p.asset_a} | {p.asset_b} | {p.correlation:+.3f} |")
        L.append("")

    L.append(f"> ⚠️ {result.usage_note}")
    L.append("")

    return "\n".join(L)
